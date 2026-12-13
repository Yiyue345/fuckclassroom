from functools import partial
from typing import Annotated

from fastapi import APIRouter, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from ...core.plugins import PluginServiceError
from ..pipeline_errors import PipelineConflict
from ..rpc import PluginRpcError, PluginRpcInvalidParams
from .extraction import ExtractionError, LessonNotFound, SummarySourceMissing
from .services import start_extraction, task_payload

LESSON_PATH = "/courses/{course_id}/lessons/{lesson_id}"
LessonIdentifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]


def _error_status(exc):
    if isinstance(exc, LessonNotFound):
        return 404
    if isinstance(exc, (PipelineConflict, SummarySourceMissing, OSError, UnicodeError)):
        return 409
    if isinstance(exc, ExtractionError):
        return 400
    message = str(exc)
    if any(marker in message for marker in ("未找到指定", "HTTP 404")):
        return 404
    if any(marker in message for marker in ("请先登录", "请重新登录", "会话可能已失效")):
        return 409
    return 502


class PipelineRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(400, "请求参数无效") from exc
            except (ExtractionError, PluginServiceError, OSError, UnicodeError) as exc:
                status = _error_status(exc)
                message = "无法访问课次文件" if isinstance(exc, (OSError, UnicodeError)) else str(exc)
                raise HTTPException(status, message) from exc

        return handle


class LessonParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    course_id: LessonIdentifier
    lesson_id: LessonIdentifier


class _ExtractOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_ocr: bool | None = None


class _ExtractParams(LessonParams, _ExtractOptions):
    pass


def register_pipeline_rpc(context, method, model, operation):
    registry = context.services.maybe("plugin_rpc")
    if registry is None or method in registry.methods:
        return

    def invoke(_call, params):
        try:
            return operation(**model.model_validate(dict(params)).model_dump())
        except ValidationError as exc:
            raise PluginRpcInvalidParams("请求参数无效") from exc
        except (ExtractionError, PluginServiceError, OSError, UnicodeError) as exc:
            error = PluginRpcInvalidParams if _error_status(exc) == 400 else PluginRpcError
            message = "无法访问课次文件" if isinstance(exc, (OSError, UnicodeError)) else str(exc)
            raise error(message) from exc

    registry.register(method, invoke)


def extract(context, course_id, lesson_id, run_ocr=None):
    ocr_enabled = context.registry.is_enabled("ocr")
    if run_ocr and not ocr_enabled:
        raise PipelineConflict("OCR 插件未启用")
    extraction = context.services.get("extraction_service")
    extraction.validate_extraction_paths(course_id, lesson_id)
    task = start_extraction(
        context, course_id, lesson_id,
        run_ocr=ocr_enabled if run_ocr is None else run_ocr,
        auto_open_result=context.config.auto_open_outputs_after_extract,
        validate_paths=True,
    )
    return task_payload(context, task)


def outputs(context, course_id, lesson_id):
    service = context.services.get("extraction_service")
    return service.get_output_records(course_id, lesson_id)


def build_desktop_router(context):
    router = APIRouter(prefix="/api/v1/plugins/processing", route_class=PipelineRoute)

    @router.post(LESSON_PATH + "/extract")
    def extract_lesson(course_id: LessonIdentifier, lesson_id: LessonIdentifier, options: _ExtractOptions | None = None):
        return extract(context, course_id, lesson_id, options.run_ocr if options is not None else None)

    @router.get(LESSON_PATH + "/outputs")
    def get_outputs(course_id: LessonIdentifier, lesson_id: LessonIdentifier):
        return outputs(context, course_id, lesson_id)

    return router


def register_rpc(context):
    register_pipeline_rpc(context, "processing.extract_lesson", _ExtractParams, partial(extract, context))
    register_pipeline_rpc(context, "processing.get_outputs", LessonParams, partial(outputs, context))
    registry = context.services.maybe("plugin_rpc")
    if registry is None or "processing.summarize_lesson" in registry.methods:
        return

    async def summarize(_call, params):
        if not context.registry.is_enabled("ai_summary"):
            raise PluginRpcError("请先启用 AI 总结插件")
        method = "ai_summary.summarize_lesson"
        return await registry.call(plugin_id="processing", permissions=(method,),
                                   method=method, params=dict(params))

    registry.register("processing.summarize_lesson", summarize)
