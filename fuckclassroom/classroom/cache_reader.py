from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from ..core.cache import JsonCache
from ..core.config import AppConfig
from .client import ClassroomClient, ClassroomClientError, Course, CourseDetail, Term, _export_kind_info, _safe_filename


def _read_cache_entry(cache: JsonCache, name: str) -> tuple[dict[str, Any] | None, str | None]:
    path = cache._path(name)
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(envelope, dict) or not isinstance(envelope.get("data"), dict):
        return None, None
    updated_at = envelope.get("updated_at")
    return envelope["data"], str(updated_at) if isinstance(updated_at, str) and updated_at.strip() else None


def _strip_offline_live_flags(detail: CourseDetail) -> CourseDetail:
    lessons = []
    for lesson in detail.lessons:
        if not lesson.is_live:
            lessons.append(lesson)
            continue
        has_recording = any(
            resource.kind == "video" and resource.is_downloadable
            for resource in lesson.resources
        )
        status_label = lesson.status_label
        if status_label == "直播中":
            status_label = "录播已生成" if has_recording else ""
        lessons.append(replace(lesson, is_live=False, status_label=status_label))
    return replace(detail, lessons=lessons, needs_refresh=False)


def load_cached_courses(
    config: AppConfig,
    *,
    page: int = 1,
    page_size: int = 100,
    term: Term | None = None,
) -> tuple[list[Course], bool, str | None]:
    """Read cached classroom courses directly from disk without network calls."""
    cache = JsonCache(Path(config.cache_dir) / "classroom")
    client = ClassroomClient(config)

    candidate_names = [f"courses_page_{page}_size_{page_size}"]
    if page == 1:
        for fallback_size in (100, 50):
            name = f"courses_page_1_size_{fallback_size}"
            if name not in candidate_names:
                candidate_names.append(name)

    payload: dict[str, Any] | None = None
    updated_at: str | None = None
    for name in candidate_names:
        payload, updated_at = _read_cache_entry(cache, name)
        if payload is not None:
            break

    if payload is not None:
        try:
            result = client._result(payload)
        except ClassroomClientError:
            return [], False, None
        rows = result.get("data", [])
        if not isinstance(rows, list):
            return [], False, None
        if term is not None:
            rows = [row for row in rows if isinstance(row, dict) and client._course_matches_term(row, term)]
        else:
            rows = [row for row in rows if isinstance(row, dict)]
        return [client._course_from_row(row) for row in rows], True, updated_at

    # Fallback: if no list cache exists yet, reconstruct courses from cached course_detail_*.json.
    if page != 1 or not cache.root.is_dir():
        return [], False, None

    fallback_courses: list[Course] = []
    latest_updated: str | None = None
    for path in sorted(cache.root.glob("course_detail_*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        data, entry_updated = _read_cache_entry(cache, path.stem)
        if data is None:
            continue
        try:
            detail = client._course_detail_from_payload(data)
        except ClassroomClientError:
            continue
        if not detail.course.id:
            continue
        if term is not None and not client._course_matches_term(detail.course.raw, term):
            continue
        fallback_courses.append(detail.course)
        if entry_updated and (latest_updated is None or entry_updated > latest_updated):
            latest_updated = entry_updated

    return fallback_courses, bool(fallback_courses), latest_updated


def load_cached_course_detail(
    config: AppConfig,
    course_id: str,
) -> tuple[CourseDetail | None, str | None]:
    """Read a cached CourseDetail from disk without network calls."""
    cache = JsonCache(Path(config.cache_dir) / "classroom")
    payload, updated_at = _read_cache_entry(cache, f"course_detail_{course_id}")
    if payload is None:
        return None, None
    client = ClassroomClient(config)
    try:
        detail = client._course_detail_from_payload(payload)
    except ClassroomClientError:
        return None, None
    if detail.course.id != course_id:
        return None, None
    return _strip_offline_live_flags(detail), updated_at


def _safe_download_file(path: Path, downloads_root: Path) -> Path | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        resolved = path.resolve()
        if not resolved.is_relative_to(downloads_root):
            return None
        return resolved
    except OSError:
        return None


def find_cached_ppt_path(
    config: AppConfig,
    course_id: str,
    lesson_id: str,
) -> Path | None:
    """Locate a locally downloaded PPT file for offline preview without network calls."""
    downloads_dir = Path(config.downloads_dir)
    if not downloads_dir.is_dir():
        return None
    downloads_root = downloads_dir.resolve()

    detail, _ = load_cached_course_detail(config, course_id)
    if detail is not None:
        lesson = next((item for item in detail.lessons if item.id == lesson_id), None)
        if lesson is not None:
            label, extension, _ = _export_kind_info("ppt")
            course_dir = _safe_filename(detail.course.title)
            lesson_dir = _safe_filename(lesson.title)
            filename = f"{course_dir}_{lesson_dir}_{label}{extension}"
            candidate = downloads_dir / course_dir / lesson_dir / filename
            safe = _safe_download_file(candidate, downloads_root)
            if safe is not None:
                return safe

    for meta_path in downloads_dir.rglob("*.pptx.meta.json"):
        if meta_path.is_symlink() or not meta_path.is_file():
            continue
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if str(payload.get("course_id") or "") == course_id and str(payload.get("lesson_id") or "") == lesson_id:
            ppt_path = meta_path.with_name(meta_path.name.removesuffix(".meta.json"))
            safe = _safe_download_file(ppt_path, downloads_root)
            if safe is not None:
                return safe
    return None
