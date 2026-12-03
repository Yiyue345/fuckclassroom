from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from ...auth.credentials import CredentialStoreError
from ..rpc import PluginRpcError
from .accounts import SmsSessionExpired, get_session_status, verify_session
from .ketangpai import KetangpaiError

API_PREFIX = "/api/v1/plugins/attendance"


def public_session(status):
    account = status.account
    masked = account[:2] + "***" + account[-2:] if len(account) > 4 else "***" if account else ""
    return {
        "account": masked,
        "is_saved": status.is_saved,
        "is_valid": status.is_valid,
        "login_method": status.login_method if status.login_method in {"password", "sms"} else "",
        "checked_at": status.checked_at,
        "message": status.message,
    }


def attendance_status(services):
    return {
        "ketangpai": public_session(get_session_status(services)),
        "qr": services.get("qr_scanner").get_status(),
    }


class AttendanceRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Validation details can include the submitted password or SMS code.
                raise HTTPException(422, "课堂派请求参数无效") from exc
            except SmsSessionExpired as exc:
                raise HTTPException(404, "课堂派短信登录会话已过期") from exc
            except KetangpaiError as exc:
                raise HTTPException(400, "课堂派请求失败，请检查登录信息或验证码后重试") from exc
            except CredentialStoreError as exc:
                raise HTTPException(409, "无法更新课堂派本地会话") from exc

        return handle


class PasswordLogin(BaseModel):
    account: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=1024)


class SmsStart(BaseModel):
    mobile: str = Field(pattern=r"^\s*1\d{10}\s*$", max_length=30)


class SmsSend(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    captcha: str = Field(min_length=1, max_length=100)


class SmsVerify(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    code: str = Field(min_length=1, max_length=100)


def build_desktop_router(services, sms, *, sign_in_cache=None):
    router = APIRouter(prefix=API_PREFIX, route_class=AttendanceRoute)
    client = services.get("ketangpai_client")

    def invalidate_sign_ins():
        if sign_in_cache is not None:
            sign_in_cache.invalidate("ketangpai")

    @router.get("/status")
    def status():
        return attendance_status(services)

    @router.get("/qr/status")
    def qr_status():
        return services.get("qr_scanner").get_status()

    @router.post("/ketangpai/login")
    def login(body: PasswordLogin):
        status = client.login_password(body.account, body.password)
        invalidate_sign_ins()
        return {"ok": True, "status": public_session(status)}

    @router.post("/ketangpai/verify")
    def verify():
        return {"ok": True, "status": public_session(verify_session(services))}

    @router.post("/ketangpai/logout")
    def logout():
        client.clear_session()
        invalidate_sign_ins()
        return {"ok": True, "status": public_session(get_session_status(services))}

    @router.post("/ketangpai/sms/start")
    def start_sms(body: SmsStart):
        session_id = sms.start(body.mobile)
        return {
            "ok": True,
            "session_id": session_id,
            "captcha_url": f"{API_PREFIX}/ketangpai/sms/captcha?session_id={session_id}",
        }

    @router.get("/ketangpai/sms/captcha")
    def captcha(session_id: str):
        content, content_type = sms.captcha(session_id)
        return Response(content, media_type=content_type, headers={"Cache-Control": "no-store"})

    @router.post("/ketangpai/sms/send")
    def send_sms(body: SmsSend):
        sms.send(body.session_id, body.captcha)
        return {"ok": True, "message": "短信验证码已发送"}

    @router.post("/ketangpai/sms/verify")
    def verify_sms(body: SmsVerify):
        status = sms.verify(body.session_id, body.code)
        invalidate_sign_ins()
        return {"ok": True, "status": public_session(status)}

    return router


def register_rpc(services):
    registry = services.maybe("plugin_rpc")
    if registry is None:
        return

    def status(_call, _params):
        return attendance_status(services)

    def verify(_call, _params):
        try:
            return {"ok": True, "status": public_session(verify_session(services))}
        except (CredentialStoreError, KetangpaiError) as exc:
            raise PluginRpcError("无法验证课堂派会话") from exc

    registry.register("attendance.status", status)
    registry.register("attendance.verify_ketangpai", verify)
