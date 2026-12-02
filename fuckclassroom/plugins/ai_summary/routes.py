from __future__ import annotations

from functools import partial

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ...web.responses import task_started_response
from ..processing.desktop import LESSON_PATH, LessonIdentifier, LessonParams, PipelineConflict, PipelineRoute, register_pipeline_rpc
from ..processing.services import lesson_outputs_url, task_payload
from .services import ai_status, start_summary


def _summarize(context, course_id, lesson_id):
    if not ai_status(context.config)["configured"]:
        raise PipelineConflict("请先配置 AI 服务")
    context.services.get("extraction_service").summary_source(course_id, lesson_id, validate_path=True)
    return task_payload(context, start_summary(context, course_id, lesson_id, validate_path=True))


def register_rpc(context):
    register_pipeline_rpc(
        context, "ai_summary.summarize_lesson", LessonParams, partial(_summarize, context),
    )


def build_router(context) -> APIRouter:
    services = context.services
    router = APIRouter()
    extraction_service = services.get("extraction_service")

    @router.post("/courses/{course_id}/lessons/{lesson_id}/summarize")
    def summarize_lesson(request: Request, course_id: str, lesson_id: str) -> Response:
        task = start_summary(context, course_id, lesson_id)
        return task_started_response(request, task, lesson_outputs_url(course_id, lesson_id))

    desktop = APIRouter(prefix="/api/v1/plugins/ai_summary", route_class=PipelineRoute)

    @desktop.get("/status")
    def status():
        return ai_status(context.config)

    @desktop.post(LESSON_PATH + "/summarize")
    def summarize(course_id: LessonIdentifier, lesson_id: LessonIdentifier):
        return _summarize(context, course_id, lesson_id)

    @desktop.get(LESSON_PATH + "/summary")
    def summary(course_id: LessonIdentifier, lesson_id: LessonIdentifier):
        data = extraction_service.get_output_records(course_id, lesson_id, names=("summary.md",))
        existing = data.pop("outputs").get("summary.md")
        if existing is None:
            raise HTTPException(404, "课次尚未生成 AI 总结")
        return {**data, **existing}

    router.include_router(desktop)
    return router


__all__ = ["build_router"]
