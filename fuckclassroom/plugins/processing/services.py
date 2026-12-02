from __future__ import annotations

from dataclasses import asdict

from .extraction import LessonExtractionService
from ...core.plugins import PluginContext


def setup_services(context: PluginContext) -> None:
    services = context.services
    services.add(
        "extraction_service",
        LessonExtractionService(
            context.config,
            classroom=services.get("classroom_client"),
            service_lookup=services.maybe,
        ),
    )
    from .desktop import register_rpc

    register_rpc(context)


def task_payload(context, task):
    snapshot = context.services.get("task_manager").as_dict(task.id) or asdict(task)
    return {"ok": True, "task": snapshot}


def lesson_outputs_url(course_id, lesson_id):
    return f"/courses/{course_id}/lessons/{lesson_id}/outputs"


def start_extraction(context, course_id, lesson_id, *, run_ocr, auto_open_result, validate_paths=False):
    services = context.services
    extraction = services.get("extraction_service")
    result_url = lesson_outputs_url(course_id, lesson_id)
    options = {"validate_paths": True} if validate_paths else {}

    def worker(progress):
        extraction.extract_lesson(course_id, lesson_id, run_ocr=run_ocr, progress=progress, **options)
        return result_url

    return services.get("task_manager").start(
        "提取文字", worker, auto_open_result=auto_open_result,
    )


__all__ = ["setup_services"]
