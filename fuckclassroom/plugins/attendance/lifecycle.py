from __future__ import annotations

import asyncio

from ...core.plugins import PluginContext
from .accounts import verify_session


async def startup(context: PluginContext) -> None:
    async def check_session() -> None:
        try:
            result = await asyncio.to_thread(verify_session, context.services)
        except Exception as exc:  # noqa: BLE001 - optional attendance check must not stop app.
            context.logger.warning("启动时课堂派会话检测失败：%s", exc)
            return
        context.logger.info("启动时课堂派会话状态：%s", result.message)

    context.create_task(check_session())


__all__ = ["startup"]
