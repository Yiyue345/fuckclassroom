from __future__ import annotations

import base64
from pathlib import Path

from ..processing.services import lesson_outputs_url
from .errors import AIClientError
from ...core.plugins import PluginContext
from ..process_runtime import ProcessPluginError, ProcessPluginHost
from ..rpc import PLUGIN_RPC_API_VERSION


class AiSummaryProcessProxy:
    def __init__(self, host: ProcessPluginHost) -> None:
        self.host = host

    def summarize_course_text(self, text: str) -> str:
        try:
            result = self.host.call_sync(
                "ai_summary.summarize",
                {"text": text},
                timeout=30 * 60,
            )
        except ProcessPluginError as exc:
            raise AIClientError(str(exc)) from exc
        return str(result or "")

    def ocr_image(self, image_bytes: bytes, media_type: str) -> str:
        try:
            result = self.host.call_sync(
                "ai_summary.ocr",
                {
                    "image_b64": base64.b64encode(image_bytes).decode("ascii"),
                    "media_type": media_type,
                },
                timeout=10 * 60,
            )
        except ProcessPluginError as exc:
            raise AIClientError(str(exc)) from exc
        return str(result or "")


def setup_services(context: PluginContext) -> None:
    host = ProcessPluginHost(
        plugin_id="ai_summary",
        root=Path(__file__).resolve().parent,
        entry="worker.py",
        data_dir=Path(context.config.data_dir),
        rpc_registry=context.services.get("plugin_rpc"),
        rpc_api_version=PLUGIN_RPC_API_VERSION,
        rpc_permissions=(),
    )
    proxy = AiSummaryProcessProxy(host)
    context.services.add("ai_summary_process_host", host)
    context.services.add("ai_summary_service", proxy)
    from .routes import register_rpc

    register_rpc(context)


def ai_status(config):
    status = {
        "endpoint_configured": bool(config.ai_base_url.strip()),
        "model_configured": bool(config.ai_model.strip()),
        "api_key_configured": bool(config.ai_api_key.strip()),
    }
    return {**status, "configured": all(status.values())}


def start_summary(context, course_id, lesson_id, *, validate_path=False):
    services = context.services
    extraction = services.get("extraction_service")
    options = {"validate_path": True} if validate_path else {}

    def worker(progress):
        extraction.summarize_lesson(course_id, lesson_id, progress=progress, **options)
        return lesson_outputs_url(course_id, lesson_id)

    return services.get("task_manager").start("生成 AI 总结", worker)


async def startup(context: PluginContext) -> None:
    await context.services.get("ai_summary_process_host").start()


async def shutdown(context: PluginContext) -> None:
    await context.services.get("ai_summary_process_host").stop()


__all__ = [
    "AiSummaryProcessProxy",
    "setup_services",
    "shutdown",
    "startup",
]
