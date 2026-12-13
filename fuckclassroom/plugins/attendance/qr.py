from __future__ import annotations

import hashlib
import threading
from urllib.parse import urljoin

from fastapi import APIRouter, HTTPException

from ...auth.credentials import CredentialStoreError
from ...classroom import ClassroomClient, ClassroomClientError
from .ketangpai import (
    KetangpaiAuthenticationError,
    KetangpaiClient,
    KetangpaiCredentialStore,
    KetangpaiError,
)
from .scanner import (
    QRScannerError,
    QRScannerUnavailable,
    WxScanService,
    analyze_qr_payload,
)
from ...core.config import AppConfig


GUET_CHANGKE_BASE_URL = "https://courses.guet.edu.cn/"

_SIGN_MESSAGES = {
    "rollcall_closed": "二维码签到已结束",
    "device_used": "该设备已用于签到，请联系老师确认",
    "QR_code_expired": "签到二维码已过期，正在等待课件中的新二维码",
    "unknown_student": "当前账号不是本课程学生",
    "failed": "签到失败，请稍后重试",
}


class QrSignInCache:
    def __init__(self) -> None:
        self._locks = {platform: threading.Lock() for platform in ("changke", "ketangpai")}
        self._sessions = {platform: "" for platform in self._locks}
        self._successes = {platform: {} for platform in self._locks}

    def invalidate(self, platform: str) -> None:
        with self._locks[platform]:
            self._sessions[platform] = ""
            self._successes[platform].clear()

    def sign(self, platform, read_identity, target, submit):
        with self._locks[platform]:
            identity = read_identity()
            cache = self._successes[platform]
            if identity != self._sessions[platform]:
                cache.clear()
                self._sessions[platform] = identity
            key = (platform, identity, target)
            if key in cache:
                return dict(cache[key])
            result = submit()
            if identity and target and result["success"] and identity == read_identity():
                cache[key] = dict(result)
            return result


def _ketangpai_identity(client: KetangpaiClient) -> str:
    try:
        credentials = client.store.load()
    except CredentialStoreError:
        return ""
    if credentials is None:
        return ""
    return _session_digest(f"{credentials.account}\0{credentials.token}")


def _session_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def submit_changke_qr(
    classroom_client: ClassroomClient,
    fields: dict[str, object],
) -> dict[str, object]:
    rollcall_id = str(fields.get("rollcallId") or "").strip()
    data = str(fields.get("data") or "").strip()
    if not rollcall_id or not data:
        return {
            "attempted": False,
            "success": False,
            "state": "official_required",
            "retryable": False,
            "message": "二维码未包含可直接签到的数据，请在官方页面继续操作",
        }
    try:
        response = classroom_client.answer_qr_rollcall(
            rollcall_id,
            data,
            classroom_client.get_qr_device_id(),
        )
    except ClassroomClientError as exc:
        return {
            "attempted": True,
            "success": False,
            "state": "error",
            "retryable": True,
            "message": str(exc),
        }

    status = str(response.get("status") or "")
    http_status = response.get("_http_status")
    success = http_status == 200 and status in {"on_call", "on_call_fine"}
    if success:
        return {
            "attempted": True,
            "success": True,
            "state": "success",
            "retryable": False,
            "message": "签到成功",
        }

    message_key = str(response.get("message") or "failed")
    state = {
        "rollcall_closed": "closed",
        "QR_code_expired": "expired",
        "device_used": "device_conflict",
        "unknown_student": "not_enrolled",
    }.get(message_key, "failed")
    return {
        "attempted": True,
        "success": False,
        "state": state,
        "retryable": state == "failed",
        "message": _SIGN_MESSAGES.get(message_key, message_key or _SIGN_MESSAGES["failed"]),
    }


def submit_ketangpai_qr(
    ketangpai_client: KetangpaiClient,
    raw_url: str,
) -> dict[str, object]:
    try:
        response = ketangpai_client.submit_scan(raw_url)
    except KetangpaiAuthenticationError as exc:
        return {
            "attempted": False,
            "success": False,
            "state": "login_required",
            "retryable": False,
            "message": str(exc),
            "account_url": "/accounts#ketangpai-session",
        }
    except KetangpaiError as exc:
        return {
            "attempted": True,
            "success": False,
            "state": "error",
            "retryable": True,
            "message": str(exc),
        }

    data = response.get("data") if isinstance(response.get("data"), dict) else {}
    success = int(data.get("state") or 0) == 8
    message = str(data.get("info") or response.get("message") or "")
    return {
        "attempted": True,
        "success": success,
        "state": "success" if success else "failed",
        "retryable": False,
        "message": message or ("签到成功" if success else "课堂派签到失败"),
    }


def register_qr_assistant_routes(
    app: APIRouter,
    config: AppConfig | None = None,
    *,
    classroom_client: ClassroomClient | None = None,
    ketangpai_client: KetangpaiClient | None = None,
    scanner: WxScanService | None = None,
    desktop_prefix: str = "",
    sign_in_cache: QrSignInCache | None = None,
    rpc=None,
) -> None:
    app_config = config or AppConfig()
    classroom_client = classroom_client or ClassroomClient(app_config)
    ketangpai_client = ketangpai_client or KetangpaiClient(
        KetangpaiCredentialStore(app_config.data_dir / "account" / "ketangpai.json")
    )
    scanner = scanner or WxScanService(app_config)
    sign_in_cache = sign_in_cache or QrSignInCache()
    # The classroom service may be an IPC proxy. Read the saved session locally.
    classroom_session = ClassroomClient(app_config)

    def changke_identity() -> str:
        return _session_digest(classroom_session._stored_changke_session())

    @app.post("/api/courses/{course_id}/lessons/{lesson_id}/live/ppt/{slide_id}/qr")
    def scan_live_ppt_qr(course_id: str, lesson_id: str, slide_id: int) -> dict[str, object]:
        if slide_id <= 0:
            raise HTTPException(status_code=400, detail="直播 PPT 页编号无效")
        try:
            slide = next(
                (
                    item
                    for item in classroom_client.list_live_ppt_slides(course_id, lesson_id)
                    if item.id == slide_id
                ),
                None,
            )
            if slide is None:
                raise HTTPException(status_code=404, detail="未找到这页直播 PPT")
            image_bytes, _ = classroom_client.download_live_ppt_image(slide.image_url)
            decoded = scanner.scan_image(image_bytes)
        except HTTPException:
            raise
        except ClassroomClientError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QRScannerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except QRScannerError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        unique_payloads = list(dict.fromkeys(decoded))
        matches: list[dict[str, object]] = []
        for raw in unique_payloads:
            match = analyze_qr_payload(raw).to_dict()
            if match["platform"] == "changke" and not match["action_url"] and raw.startswith("/"):
                match["action_url"] = urljoin(GUET_CHANGKE_BASE_URL, raw)
            if match["platform"] == "changke":
                fields = match["fields"] if isinstance(match["fields"], dict) else {}
                rollcall_id = str(fields.get("rollcallId") or "")
                match["sign"] = sign_in_cache.sign(
                    "changke", changke_identity, rollcall_id,
                    lambda: submit_changke_qr(classroom_client, fields),
                )
            elif match["platform"] == "ketangpai":
                match["sign"] = sign_in_cache.sign(
                    "ketangpai", lambda: _ketangpai_identity(ketangpai_client), _session_digest(raw),
                    lambda: submit_ketangpai_qr(ketangpai_client, raw),
                )
            matches.append(match)
        return {
            "slide_id": slide.id,
            "created_at": slide.created_at,
            "matches": matches,
            "count": len(matches),
        }

    if desktop_prefix:
        @app.post(desktop_prefix + "/live/{course_id}/{lesson_id}/ppt/{slide_id}/qr")
        def scan_desktop_ppt_qr(course_id: str, lesson_id: str, slide_id: int):
            try:
                result = scan_live_ppt_qr(course_id, lesson_id, slide_id)
            except HTTPException as exc:
                if exc.status_code in {404, 503}:
                    message = "未找到这页直播 PPT" if exc.status_code == 404 else "二维码识别后端不可用"
                else:
                    message = "无法识别这页直播 PPT 的二维码"
                raise HTTPException(exc.status_code, message) from exc
            matches = []
            for match in result["matches"]:
                public_match = {"platform": match["platform"]}
                if "sign" in match:
                    sign = match["sign"]
                    public_match["sign"] = {
                        "attempted": sign["attempted"],
                        "success": sign["success"],
                        "state": sign["state"],
                        "retryable": sign["retryable"],
                        "message": {
                            "success": "签到成功",
                            "login_required": "请先登录课堂派",
                            "expired": _SIGN_MESSAGES["QR_code_expired"],
                            "closed": _SIGN_MESSAGES["rollcall_closed"],
                            "device_conflict": _SIGN_MESSAGES["device_used"],
                            "not_enrolled": _SIGN_MESSAGES["unknown_student"],
                            "official_required": "请在官方页面继续操作",
                        }.get(sign["state"], _SIGN_MESSAGES["failed"]),
                    }
                matches.append(public_match)
            # QR payloads and URLs can contain sign-in tokens.
            return {**result, "matches": matches}

        if rpc is not None:
            from ..rpc import PluginRpcError, PluginRpcInvalidParams
            import re

            def scan_slide(call, params):
                ids = [params.get(key) for key in ("course_id", "lesson_id")]
                slide_id = params.get("slide_id")
                if not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", i) for i in ids):
                    raise PluginRpcInvalidParams("课次标识无效")
                if type(slide_id) is not int or slide_id < 1:
                    raise PluginRpcInvalidParams("课件页码无效")
                try:
                    return scan_desktop_ppt_qr(*ids, slide_id)
                except HTTPException as exc:
                    raise PluginRpcError(exc.detail) from exc

            rpc.register("attendance.scan_slide", scan_slide)
