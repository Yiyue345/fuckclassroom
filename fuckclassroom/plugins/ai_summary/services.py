from __future__ import annotations

import base64
import os
from datetime import datetime, timezone
from pathlib import Path

from ...auth.webvpn_storage import _locked_storage_file
from ...core.plugins import PluginContext
from ...core.tasks import PluginTaskTracker
from ..pipeline_errors import ExtractionError, LessonNotFound, SummarySourceMissing
from ..processing.extraction import (
    LessonExtractionService,
    _publish_summary,
    _read_summary_source,
    _safe_path,
)
from ..processing.services import lesson_outputs_url
from ..process_runtime import ProcessPluginError, ProcessPluginHost
from ..rpc import PLUGIN_RPC_API_VERSION
from .errors import AIClientError


class AiSummaryTaskTracker(PluginTaskTracker):
    """Bounded per-runtime registry of task IDs started by ai_summary."""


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
    context.services.add("ai_summary_task_tracker", AiSummaryTaskTracker())
    from .routes import register_rpc

    register_rpc(context)


def record_summary_task(context: PluginContext, task_id: str) -> None:
    tracker = context.services.maybe("ai_summary_task_tracker")
    if tracker is not None:
        tracker.record(task_id)


def is_summary_task(context: PluginContext, task_id: str) -> bool:
    tracker = context.services.maybe("ai_summary_task_tracker")
    return bool(tracker is not None and tracker.contains(task_id))


def ai_status(config):
    status = {
        "endpoint_configured": bool(config.ai_base_url.strip()),
        "model_configured": bool(config.ai_model.strip()),
        "api_key_configured": bool(config.ai_api_key.strip()),
    }
    return {**status, "configured": all(status.values())}


def _redact_secret(text: str | None, secret: str) -> str | None:
    if text is None or not secret:
        return text
    return text.replace(secret, "[已隐藏]")


def sanitize_task_snapshot(config, snapshot: dict[str, object]) -> dict[str, object]:
    secret = (config.ai_api_key or "").strip()
    if not secret:
        return snapshot

    def redact(value):
        if isinstance(value, str):
            return _redact_secret(value, secret)
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value

    return redact(snapshot)


def _cached_lesson_index(context: PluginContext) -> dict[tuple[str, str], dict[str, str]]:
    """Index cached classroom courses/lessons by sanitized (course_dir, lesson_dir) without network calls."""
    index: dict[tuple[str, str], dict[str, str]] = {}
    classroom = context.services.maybe("classroom_client")
    cache = getattr(classroom, "cache", None) if classroom is not None else None
    parse_detail = getattr(classroom, "_course_detail_from_payload", None) if classroom is not None else None

    if cache is None or not callable(parse_detail):
        try:
            from ...classroom.client import ClassroomClient
            from ...core.cache import JsonCache

            cache = JsonCache(Path(context.config.cache_dir) / "classroom")
            parse_detail = ClassroomClient(context.config)._course_detail_from_payload
        except Exception:  # noqa: BLE001 - degrade gracefully to filesystem-only discovery.
            return index

    cache_root = getattr(cache, "root", None)
    if not isinstance(cache_root, Path) or not cache_root.is_dir():
        return index

    try:
        entries = sorted(cache_root.glob("course_detail_*.json"))
    except OSError:
        return index

    for path in entries:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            payload = cache.get(path.stem)
            if not isinstance(payload, dict):
                continue
            detail = parse_detail(payload)
        except Exception:  # noqa: BLE001 - ignore unreadable or legacy cache entries.
            continue
        course_title = str(getattr(detail.course, "title", "") or "").strip()
        course_id = str(getattr(detail.course, "id", "") or "").strip()
        if not course_title or not course_id:
            continue
        course_folder = _safe_path(course_title)
        for lesson in getattr(detail, "lessons", ()):
            lesson_title = str(getattr(lesson, "title", "") or "").strip()
            lesson_id = str(getattr(lesson, "id", "") or "").strip()
            if not lesson_title or not lesson_id:
                continue
            lesson_folder = _safe_path(lesson_title)
            index.setdefault(
                (course_folder, lesson_folder),
                {
                    "course_id": course_id,
                    "lesson_id": lesson_id,
                    "course_title": course_title,
                    "lesson_title": lesson_title,
                },
            )
    return index


def _is_safe_file(path: Path, resolved_root: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        return path.resolve().is_relative_to(resolved_root)
    except OSError:
        return False


def list_local_lessons(context: PluginContext) -> dict[str, object]:
    outputs_dir = Path(context.config.outputs_dir)
    if not outputs_dir.is_dir():
        return {"lessons": [], "total": 0, "summarized_count": 0, "pending_count": 0}

    resolved_root = outputs_dir.resolve()
    extraction = context.services.maybe("extraction_service")
    has_real_transcript = (
        extraction.has_real_transcript
        if extraction is not None and hasattr(extraction, "has_real_transcript")
        else LessonExtractionService.has_real_transcript
    )
    cached_index = _cached_lesson_index(context)

    items: list[dict[str, object]] = []
    try:
        course_dirs = list(outputs_dir.iterdir())
    except OSError:
        return {"lessons": [], "total": 0, "summarized_count": 0, "pending_count": 0}

    for course_dir in course_dirs:
        if course_dir.name.startswith(".") or course_dir.is_symlink() or not course_dir.is_dir():
            continue
        try:
            if not course_dir.resolve().is_relative_to(resolved_root):
                continue
            lesson_dirs = list(course_dir.iterdir())
        except OSError:
            continue

        for lesson_dir in lesson_dirs:
            if lesson_dir.name.startswith(".") or lesson_dir.is_symlink() or not lesson_dir.is_dir():
                continue
            try:
                if not lesson_dir.resolve().is_relative_to(resolved_root):
                    continue
            except OSError:
                continue

            combined_path = lesson_dir / "combined.md"
            transcript_path = lesson_dir / "transcript.md"
            ppt_ocr_path = lesson_dir / "ppt_ocr.md"
            summary_path = lesson_dir / "summary.md"

            has_combined = _is_safe_file(combined_path, resolved_root)
            has_transcript = _is_safe_file(transcript_path, resolved_root) and bool(
                has_real_transcript(transcript_path)
            )
            has_ppt_ocr = _is_safe_file(ppt_ocr_path, resolved_root)
            has_summary = _is_safe_file(summary_path, resolved_root)

            if not (has_combined or has_transcript or has_ppt_ocr or has_summary):
                continue

            mtimes: list[float] = []
            for candidate, exists in (
                (summary_path, has_summary),
                (combined_path, has_combined),
                (transcript_path, has_transcript),
                (ppt_ocr_path, has_ppt_ocr),
            ):
                if exists:
                    try:
                        mtimes.append(candidate.stat().st_mtime)
                    except OSError:
                        pass
            latest_mtime = max(mtimes) if mtimes else 0.0
            modified_at = (
                datetime.fromtimestamp(latest_mtime, timezone.utc).isoformat()
                if latest_mtime > 0
                else ""
            )

            matched = cached_index.get((course_dir.name, lesson_dir.name))
            relative_dir = lesson_dir.relative_to(outputs_dir).as_posix()
            items.append(
                {
                    "course_id": matched["course_id"] if matched else None,
                    "lesson_id": matched["lesson_id"] if matched else None,
                    "course_title": matched["course_title"] if matched else course_dir.name,
                    "lesson_title": matched["lesson_title"] if matched else lesson_dir.name,
                    "has_transcript": has_transcript,
                    "has_combined": has_combined,
                    "has_ppt_ocr": has_ppt_ocr,
                    "has_summary": has_summary,
                    "can_summarize": has_combined or has_transcript,
                    "modified_at": modified_at,
                    "relative_dir": relative_dir,
                }
            )

    items.sort(
        key=lambda row: (
            str(row.get("modified_at") or ""),
            str(row.get("course_title") or ""),
            str(row.get("lesson_title") or ""),
        ),
        reverse=True,
    )
    summarized_count = sum(1 for row in items if row["has_summary"])
    pending_count = sum(1 for row in items if not row["has_summary"] and row["can_summarize"])
    return {
        "lessons": items,
        "total": len(items),
        "summarized_count": summarized_count,
        "pending_count": pending_count,
    }


def _resolve_local_lesson_dir(config, relative_dir: str) -> tuple[Path, str, str, str]:
    raw = str(relative_dir or "").strip()
    if not raw or "\\" in raw or "\x00" in raw or raw.startswith("/") or raw.endswith("/"):
        raise ExtractionError("本地课次路径无效")
    parts = raw.split("/")
    if len(parts) != 2 or any(not part or part in {".", ".."} or part.startswith(".") for part in parts):
        raise ExtractionError("本地课次路径无效")

    root = Path(config.outputs_dir)
    if not root.is_dir():
        raise LessonNotFound("未找到指定本地课次")
    resolved_root = root.resolve()
    course_dir = root / parts[0]
    lesson_dir = course_dir / parts[1]
    if course_dir.is_symlink() or lesson_dir.is_symlink() or not lesson_dir.is_dir():
        raise LessonNotFound("未找到指定本地课次")
    if not lesson_dir.resolve().is_relative_to(resolved_root):
        raise ExtractionError("课次输出路径非法")
    return lesson_dir, parts[0], parts[1], f"{parts[0]}/{parts[1]}"


def _local_summary_source(context: PluginContext, lesson_dir: Path) -> Path:
    resolved_root = Path(context.config.outputs_dir).resolve()
    combined_path = lesson_dir / "combined.md"
    if _is_safe_file(combined_path, resolved_root):
        return combined_path
    transcript_path = lesson_dir / "transcript.md"
    extraction = context.services.maybe("extraction_service")
    has_real_transcript = (
        extraction.has_real_transcript
        if extraction is not None and hasattr(extraction, "has_real_transcript")
        else LessonExtractionService.has_real_transcript
    )
    if _is_safe_file(transcript_path, resolved_root) and has_real_transcript(transcript_path):
        return transcript_path
    raise SummarySourceMissing("请先提取文字，再生成总结")


def read_local_summary(context: PluginContext, relative_dir: str) -> dict[str, object]:
    lesson_dir, course_folder, lesson_folder, normalized_dir = _resolve_local_lesson_dir(
        context.config, relative_dir
    )
    resolved_root = Path(context.config.outputs_dir).resolve()
    summary_path = lesson_dir / "summary.md"
    if not _is_safe_file(summary_path, resolved_root):
        raise LessonNotFound("课次尚未生成 AI 总结")

    with summary_path.open(encoding="utf-8") as stream:
        content = stream.read()
        stat = os.fstat(stream.fileno())
    secret = (context.config.ai_api_key or "").strip()
    if secret:
        content = content.replace(secret, "[已隐藏]")

    matched = _cached_lesson_index(context).get((course_folder, lesson_folder))
    return {
        "course_id": matched["course_id"] if matched else "",
        "course_title": matched["course_title"] if matched else course_folder,
        "lesson_id": matched["lesson_id"] if matched else "",
        "lesson_title": matched["lesson_title"] if matched else lesson_folder,
        "relative_dir": normalized_dir,
        "markdown": content,
        "relative_path": summary_path.relative_to(context.config.outputs_dir).as_posix(),
        "root": "outputs",
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    }


def start_local_summary(context: PluginContext, relative_dir: str):
    lesson_dir, course_folder, lesson_folder, _ = _resolve_local_lesson_dir(
        context.config, relative_dir
    )
    source_path = _local_summary_source(context, lesson_dir)
    matched = _cached_lesson_index(context).get((course_folder, lesson_folder))
    course_title = matched["course_title"] if matched else course_folder
    lesson_title = matched["lesson_title"] if matched else lesson_folder
    result_url = (
        lesson_outputs_url(matched["course_id"], matched["lesson_id"])
        if matched
        else None
    )

    def worker(progress):
        progress(15, "正在读取本地课次文本")
        with _locked_storage_file(source_path):
            source, source_version = _read_summary_source(source_path)
        source_text = source.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        ai_summary = context.services.maybe("ai_summary_service")
        if ai_summary is None:
            raise ExtractionError("AI 总结插件未启用")
        progress(50, "正在请求 AI 生成总结")
        summary = ai_summary.summarize_course_text(source_text)
        progress(90, "正在写入总结")
        _publish_summary(source_path, source_version, summary)
        progress(100, "AI 总结完成")
        return result_url

    task = context.services.get("task_manager").start(
        f"生成 AI 总结 · {course_title} · {lesson_title}", worker
    )
    record_summary_task(context, task.id)
    return task


def start_summary(context, course_id, lesson_id, *, validate_path=False):
    services = context.services
    extraction = services.get("extraction_service")
    options = {"validate_path": True} if validate_path else {}

    def worker(progress):
        extraction.summarize_lesson(course_id, lesson_id, progress=progress, **options)
        return lesson_outputs_url(course_id, lesson_id)

    task = services.get("task_manager").start("生成 AI 总结", worker)
    record_summary_task(context, task.id)
    return task


async def startup(context: PluginContext) -> None:
    await context.services.get("ai_summary_process_host").start()


async def shutdown(context: PluginContext) -> None:
    await context.services.get("ai_summary_process_host").stop()


__all__ = [
    "AiSummaryProcessProxy",
    "AiSummaryTaskTracker",
    "ai_status",
    "is_summary_task",
    "list_local_lessons",
    "read_local_summary",
    "record_summary_task",
    "sanitize_task_snapshot",
    "setup_services",
    "shutdown",
    "start_local_summary",
    "start_summary",
    "startup",
]
