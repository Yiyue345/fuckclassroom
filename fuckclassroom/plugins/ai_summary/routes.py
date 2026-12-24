from __future__ import annotations

from functools import partial

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from ...web.responses import task_started_response
from ..processing.desktop import (
    LESSON_PATH,
    LessonIdentifier,
    LessonParams,
    PipelineConflict,
    PipelineRoute,
    register_pipeline_rpc,
)
from ..processing.services import lesson_outputs_url, task_payload
from .services import (
    ai_status,
    is_summary_task,
    list_local_lessons,
    read_local_summary,
    sanitize_task_snapshot,
    start_local_summary,
    start_summary,
)


class _EmptyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _LocalSummarizeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    relative_dir: str = Field(min_length=3, max_length=260)


def _summary_payload(context, task):
    payload = task_payload(context, task)
    payload["task"] = sanitize_task_snapshot(context.config, payload["task"])
    return payload


def _summarize(context, course_id, lesson_id):
    if not ai_status(context.config)["configured"]:
        raise PipelineConflict("请先配置 AI 服务")
    context.services.get("extraction_service").summary_source(course_id, lesson_id, validate_path=True)
    return _summary_payload(context, start_summary(context, course_id, lesson_id, validate_path=True))


def _summarize_local(context, relative_dir: str):
    if not ai_status(context.config)["configured"]:
        raise PipelineConflict("请先配置 AI 服务")
    return _summary_payload(context, start_local_summary(context, relative_dir))


def _get_task(context, task_id: str):
    if not is_summary_task(context, task_id):
        raise HTTPException(404, "未找到指定总结任务")
    snapshot = context.services.get("task_manager").as_dict(task_id)
    if snapshot is None:
        raise HTTPException(404, "未找到指定总结任务")
    return {"ok": True, "task": sanitize_task_snapshot(context.config, snapshot)}


def register_rpc(context):
    register_pipeline_rpc(
        context, "ai_summary.summarize_lesson", LessonParams, partial(_summarize, context),
    )
    register_pipeline_rpc(
        context, "ai_summary.list_lessons", _EmptyParams, partial(list_local_lessons, context),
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

    @desktop.get("/lessons")
    def lessons():
        return list_local_lessons(context)

    @desktop.get("/tasks/{task_id}")
    def task_status(task_id: LessonIdentifier):
        return _get_task(context, task_id)

    @desktop.get("/local/summary")
    def local_summary(relative_dir: str = Query(..., min_length=3, max_length=260)):
        return read_local_summary(context, relative_dir)

    @desktop.post("/local/summarize")
    def local_summarize(body: _LocalSummarizeBody):
        return _summarize_local(context, body.relative_dir)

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


__all__ = ["build_router", "register_rpc"]
