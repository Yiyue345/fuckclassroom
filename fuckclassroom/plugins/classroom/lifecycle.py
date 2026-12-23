from __future__ import annotations

import asyncio

from ...core.plugins import PluginContext
from .queries import AUTH_TASK_TITLES


def _has_saved_session_or_credentials(context: PluginContext, auth_service) -> bool:
    storage_state = getattr(context.config, "storage_state_path", None)
    if storage_state is not None and storage_state.exists():
        return True
    credential_store = getattr(auth_service, "credential_store", None) or context.services.maybe("credential_store")
    if credential_store is not None:
        cred_path = getattr(credential_store, "path", None)
        if cred_path is not None and cred_path.exists():
            return True
    return False


async def startup(context: PluginContext) -> None:
    services = context.services
    semester_sync = services.get("semester_sync")
    auth_service = services.get("auth_service")
    task_manager = services.maybe("task_manager")

    async def sync_semesters() -> None:
        try:
            snapshot = await asyncio.to_thread(semester_sync.sync, force=True)
        except Exception as exc:  # noqa: BLE001 - startup work must not stop the app.
            context.logger.warning("启动时学期同步失败：%s", exc)
            return
        if snapshot.error:
            context.logger.warning("启动时学期同步失败，已使用缓存：%s", snapshot.error)
        else:
            context.logger.info("启动时已同步 %s 个学期", len(snapshot.terms))

    async def verify_session() -> None:
        try:
            result = await asyncio.to_thread(
                auth_service.verify_saved_session,
                auto_relogin=True,
            )
        except Exception as exc:  # noqa: BLE001
            context.logger.warning("启动时课程录播会话检测失败：%s", exc)
            return
        context.logger.info("启动时课程录播会话状态：%s", result.message)

    context.create_task(sync_semesters())

    if task_manager is not None and _has_saved_session_or_credentials(context, auth_service):
        already_running = any(
            task.status in {"queued", "running"} and task.title in AUTH_TASK_TITLES.values()
            for task in task_manager.list_for_overview()
        )
        if not already_running:
            def run_startup_verify(progress) -> str:
                progress(15, "正在恢复课程录播登录")
                result = auth_service.verify_saved_session(auto_relogin=True, progress=progress)
                context.logger.info("启动时课程录播会话状态：%s", result.message)
                if not result.is_logged_in:
                    raise RuntimeError(result.message or "恢复课程录播登录失败")
                progress(100, result.message)
                return "/accounts#classroom-session"

            task_manager.start(AUTH_TASK_TITLES["startup"], run_startup_verify)
    else:
        context.create_task(verify_session())


__all__ = ["startup"]
