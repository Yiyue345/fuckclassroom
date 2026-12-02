from __future__ import annotations

import secrets
import time
from typing import Any

from ...core.plugins import ServiceContainer
from .ketangpai import KetangpaiError


class SmsSessionExpired(KetangpaiError):
    pass


def get_session_status(services: ServiceContainer):
    return services.get("ketangpai_client").get_session_status()


def verify_session(services: ServiceContainer):
    return services.get("ketangpai_client").verify_session(auto_relogin=True)


class KetangpaiSmsFlow:
    def __init__(self, services: ServiceContainer):
        self.client = services.get("ketangpai_client")
        self.sessions = services.get("ketangpai_sms_sessions")
        self.lock = services.get("ketangpai_sms_lock")

    def start(self, mobile: str) -> str:
        mobile = mobile.strip()
        if not mobile.isdigit() or len(mobile) != 11:
            raise KetangpaiError("请输入 11 位课堂派登录手机号")
        session_id = secrets.token_urlsafe(24)
        with self.lock:
            self._prune()
            self.sessions[session_id] = {
                "mobile": mobile,
                "created_at": time.time(),
                "sent": False,
            }
        return session_id

    def _prune(self) -> None:
        now = time.time()
        for key, session in list(self.sessions.items()):
            if now - float(session.get("created_at") or 0) > 600:
                self.sessions.pop(key)

    def get(self, session_id: str) -> dict[str, object] | None:
        with self.lock:
            self._prune()
            session = self.sessions.get(session_id)
            return dict(session) if session is not None else None

    def _require(self, session_id: str) -> dict[str, object]:
        session = self.get(session_id)
        if session is None:
            raise SmsSessionExpired("课堂派短信登录会话已过期")
        return session

    def captcha(self, session_id: str) -> tuple[bytes, str]:
        self._require(session_id)
        return self.client.request_sms_captcha(session_id)

    def send(self, session_id: str, captcha: str) -> str:
        session = self._require(session_id)
        notice = self.client.send_sms_code(str(session["mobile"]), captcha, session_id)
        with self.lock:
            if session_id in self.sessions:
                self.sessions[session_id]["sent"] = True
        return notice

    def verify(self, session_id: str, code: str):
        session = self._require(session_id)
        status = self.client.login_sms(str(session["mobile"]), code)
        with self.lock:
            self.sessions.pop(session_id, None)
        return status


def build_account_context(
    services: ServiceContainer,
    request: Any,
) -> dict[str, object]:
    sms_session_id = request.query_params.get("ketangpai_sms_session", "")
    sms_session = KetangpaiSmsFlow(services).get(sms_session_id)

    notice = request.query_params.get("ketangpai_notice")
    error = request.query_params.get("ketangpai_error")
    notices = []
    if error:
        notices.append({"kind": "error", "icon": "circle-alert", "message": error})
    if notice:
        notices.append({"kind": "success", "icon": "shield-check", "message": notice})

    return {
        "session": get_session_status(services),
        "notices": tuple(notices),
        "sms_sent": request.query_params.get("ketangpai_sms_sent") == "1",
        "sms": (
            {"session_id": sms_session_id, **sms_session}
            if sms_session is not None
            else None
        ),
    }


__all__ = ["build_account_context"]
