from __future__ import annotations

from urllib.parse import parse_qs, quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from ...auth.credentials import CredentialStoreError
from .accounts import KetangpaiSmsFlow, SmsSessionExpired, verify_session
from .desktop import API_PREFIX, build_desktop_router
from .ketangpai import KetangpaiError
from .qr import QrSignInCache, register_qr_assistant_routes


def build_router(context) -> APIRouter:
    services = context.services
    router = APIRouter()
    ketangpai_client = services.get("ketangpai_client")
    classroom_client = services.get("classroom_client")
    sms = KetangpaiSmsFlow(services)
    qr_scanner = services.get("qr_scanner")
    sign_in_cache = QrSignInCache()

    @router.post("/accounts/ketangpai/login")
    async def ketangpai_password_login(request: Request) -> RedirectResponse:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        try:
            status = ketangpai_client.login_password(
                (parsed.get("account") or [""])[-1],
                (parsed.get("password") or [""])[-1],
            )
        except (KetangpaiError, CredentialStoreError) as exc:
            return RedirectResponse(
                f"/accounts?ketangpai_error={quote(str(exc))}#ketangpai-session",
                status_code=303,
            )
        sign_in_cache.invalidate("ketangpai")
        return RedirectResponse(
            f"/accounts?ketangpai_notice={quote(status.message)}#ketangpai-session",
            status_code=303,
        )

    @router.post("/accounts/ketangpai/verify")
    def verify_ketangpai_login() -> RedirectResponse:
        try:
            status = verify_session(services)
        except (KetangpaiError, CredentialStoreError) as exc:
            return RedirectResponse(
                f"/accounts?ketangpai_error={quote(str(exc))}#ketangpai-session",
                status_code=303,
            )
        key = "ketangpai_notice" if status.is_valid else "ketangpai_error"
        return RedirectResponse(
            f"/accounts?{key}={quote(status.message)}#ketangpai-session",
            status_code=303,
        )

    @router.post("/accounts/ketangpai/logout")
    def clear_ketangpai_login() -> RedirectResponse:
        try:
            ketangpai_client.clear_session()
        except CredentialStoreError as exc:
            return RedirectResponse(
                f"/accounts?ketangpai_error={quote(str(exc))}#ketangpai-session",
                status_code=303,
            )
        sign_in_cache.invalidate("ketangpai")
        return RedirectResponse(
            "/accounts?ketangpai_notice=课堂派会话已清除#ketangpai-session",
            status_code=303,
        )

    @router.post("/accounts/ketangpai/sms/start")
    async def start_ketangpai_sms(request: Request) -> RedirectResponse:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        try:
            session_id = sms.start((parsed.get("mobile") or [""])[-1])
        except KetangpaiError:
            return RedirectResponse(
                "/accounts?ketangpai_error=请输入%2011%20位课堂派登录手机号#ketangpai-session",
                status_code=303,
            )
        return RedirectResponse(
            f"/accounts?ketangpai_sms_session={quote(session_id)}#ketangpai-session",
            status_code=303,
        )

    @router.get("/accounts/ketangpai/sms/captcha")
    def ketangpai_sms_captcha(session_id: str) -> Response:
        try:
            content, content_type = sms.captcha(session_id)
        except SmsSessionExpired as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except KetangpaiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return Response(
            content=content,
            media_type=content_type,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/accounts/ketangpai/sms/send")
    async def send_ketangpai_sms(request: Request) -> RedirectResponse:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        session_id = (parsed.get("session_id") or [""])[-1]
        captcha = (parsed.get("captcha") or [""])[-1]
        try:
            notice = sms.send(session_id, captcha)
        except KetangpaiError as exc:
            return RedirectResponse(
                f"/accounts?ketangpai_sms_session={quote(session_id)}&ketangpai_error={quote(str(exc))}#ketangpai-session",
                status_code=303,
            )
        return RedirectResponse(
            f"/accounts?ketangpai_sms_session={quote(session_id)}&ketangpai_sms_sent=1&ketangpai_notice={quote(notice)}#ketangpai-session",
            status_code=303,
        )

    @router.post("/accounts/ketangpai/sms/login")
    async def login_ketangpai_sms(request: Request) -> RedirectResponse:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        session_id = (parsed.get("session_id") or [""])[-1]
        code = (parsed.get("code") or [""])[-1]
        try:
            status = sms.verify(session_id, code)
        except (KetangpaiError, CredentialStoreError) as exc:
            return RedirectResponse(
                f"/accounts?ketangpai_sms_session={quote(session_id)}&ketangpai_error={quote(str(exc))}#ketangpai-session",
                status_code=303,
            )
        sign_in_cache.invalidate("ketangpai")
        return RedirectResponse(
            f"/accounts?ketangpai_notice={quote(status.message)}#ketangpai-session",
            status_code=303,
        )

    router.include_router(build_desktop_router(services, sms, sign_in_cache=sign_in_cache))
    register_qr_assistant_routes(
        router,
        context.config,
        classroom_client=classroom_client,
        ketangpai_client=ketangpai_client,
        scanner=qr_scanner,
        desktop_prefix=API_PREFIX,
        rpc=services.maybe("plugin_rpc"),
        sign_in_cache=sign_in_cache,
    )
    return router


__all__ = ["build_router"]
