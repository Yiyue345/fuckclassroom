from dataclasses import asdict, fields
from datetime import datetime, timezone
from functools import partial
import json
from pathlib import Path, PurePosixPath
import re
from threading import Lock
from typing import Annotated, Literal
from unicodedata import category

from fastapi import APIRouter, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from ...classroom import ClassroomClientError
from ...classroom.cache_reader import (
    find_cached_ppt_path,
    load_cached_course_detail,
    load_cached_courses,
)
from ...classroom.client import (
    _is_allowed_classroom_asset, _safe_filename, format_term_name,
    is_allowed_live_media_url, is_allowed_live_ppt_image_url,
)
from ..rpc import PluginRpcError, PluginRpcInvalidParams
from .queries import (
    AUTH_TASK_TITLES, LIVE_QUALITIES, ClassroomQueries, live_info_payload, live_media, live_playlist, live_ppt_payload,
)
from .recording import allowed_recording_url, recording_key

PREFIX = "/api/v1/plugins/classroom"
LESSON = "/courses/{course_id}/lessons/{lesson_id}"
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
TermIdentifier = Identifier | Literal["", "__all__"] | None
DOWNLOAD_KINDS = {"video", "ppt", "transcript"}
_RECORDING_KEY_RE = re.compile(r"^录像_\d+_([0-9a-f]{24})\.mp4$", re.IGNORECASE)


def _cached_course_result(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if "updated_at" in payload and isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return None
    params = data.get("params")
    if isinstance(params, dict):
        result = params.get("result")
        if isinstance(result, dict):
            return result
        nested = params.get("data")
        if isinstance(nested, dict):
            return nested
    inner = data.get("data")
    if isinstance(inner, dict):
        nested = inner.get("data")
        if isinstance(nested, dict):
            return nested
        return inner
    return data if "subject" in data else None


def _load_download_lesson_index(cache_dir: Path) -> tuple[dict[str, tuple[str, str]], dict[tuple[str, str], tuple[str, str]]]:
    by_recording_key: dict[str, tuple[str, str]] = {}
    by_titles: dict[tuple[str, str], tuple[str, str]] = {}
    classroom_cache = cache_dir / "classroom"
    if not classroom_cache.is_dir():
        return by_recording_key, by_titles
    for path in classroom_cache.glob("course_detail_*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        row = _cached_course_result(payload)
        if not isinstance(row, dict):
            continue
        course_id = str(row.get("Id") or row.get("id") or "").strip()
        course_title = str(row.get("Title") or row.get("title") or "").strip()
        if not course_id:
            continue
        safe_course = _safe_filename(course_title or "未命名课程")
        safe_course_trimmed = safe_course.rstrip(". ") or "未命名"
        subjects = row.get("subject")
        if not isinstance(subjects, list):
            continue
        for subject in subjects:
            if not isinstance(subject, dict):
                continue
            lesson_id = str(subject.get("id") or "").strip()
            lesson_title = str(subject.get("title") or "未命名课次").strip()
            if not lesson_id:
                continue
            pair = (course_id, lesson_id)
            safe_lesson = _safe_filename(lesson_title)
            safe_lesson_trimmed = safe_lesson.rstrip(". ") or "未命名"
            by_titles.setdefault((safe_course, safe_lesson), pair)
            by_titles.setdefault((safe_course_trimmed, safe_lesson_trimmed), pair)
            content = subject.get("content") if isinstance(subject.get("content"), dict) else {}
            file_list = content.get("file_list") if isinstance(content.get("file_list"), list) else []
            for resource_index in range(len(file_list)):
                by_recording_key[recording_key(course_id, lesson_id, resource_index)] = pair
    return by_recording_key, by_titles


def _ppt_meta_lesson_ids(resolved_path: Path) -> tuple[str | None, str | None]:
    meta_path = resolved_path.with_suffix(resolved_path.suffix + ".meta.json")
    if not meta_path.is_file():
        return None, None
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    course_id = str(payload.get("course_id") or "").strip() or None
    lesson_id = str(payload.get("lesson_id") or "").strip() or None
    return (course_id, lesson_id) if (course_id and lesson_id) else (None, None)


class ClassroomRequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class _ClassroomRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(400, "请求参数无效") from exc
            except ClassroomRequestError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            except ClassroomClientError as exc:
                raise HTTPException(_upstream_status(exc), str(exc)) from exc

        return handle


def _upstream_status(exc):
    # The classroom worker currently sends error messages across its process boundary.
    message = str(exc)
    if any(marker in message for marker in ("未找到指定", "信息不匹配", "HTTP 404")):
        return 404
    if any(marker in message for marker in ("请先登录", "请重新登录", "会话可能已失效", "当前不在直播中")):
        return 409
    return 502


def _is_lock_held(lock) -> bool:
    if lock is None:
        return False
    if hasattr(lock, "locked"):
        return bool(lock.locked())
    # Before Python 3.14, an RLock has no locked() and its owner can reacquire it.
    if hasattr(lock, "_is_owned") and lock._is_owned():
        return True
    if not lock.acquire(blocking=False):
        return True
    lock.release()
    return False


class _OverviewParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    term_id: TermIdentifier = None
    refresh: bool = False


class _DownloadOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    resource_kind: str | None = None
    resource_id: str | None = None
    download_all: bool = False


class _DownloadParams(_DownloadOptions):
    course_id: Identifier
    lesson_id: Identifier


class _BatchDelete(BaseModel):
    relative_paths: list[Annotated[str, Field(min_length=1, max_length=1024)]] = Field(min_length=1, max_length=500)


class _DeleteOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    relative_path: str = Field(min_length=1)


def _public_fields(record, *omitted):
    return {field.name: getattr(record, field.name) for field in fields(record) if field.name not in omitted}


def _task_summary(task):
    return {
        "id": task.id, "title": task.title, "status": task.status, "progress": task.progress,
        "created_at": task.created_at, "updated_at": task.updated_at,
    }


def _valid_relative_path(value):
    return all(
        part and part != "." and not part.endswith((".", " "))
        and not any(char in "\\:" or category(char) in {"Cc", "Cs"} for char in part)
        for part in value.split("/")
    )


def _resources(lesson):
    for index, resource in enumerate(lesson.resources):
        yield index, resource, bool(
            resource.is_downloadable and resource.kind in DOWNLOAD_KINDS
            and (resource.kind != "video" or allowed_recording_url(resource.url))
        )


class ClassroomDesktopService:
    def __init__(self, context):
        services = context.services
        self.config = context.config
        self.registry = context.registry
        self.services = services
        self._auth_lock = Lock()
        self._login_lock = services.get("login_lock")
        self.queries = ClassroomQueries(
            services.get("classroom_client"), services.get("semester_sync"),
            services.get("auth_service"), services.get("download_library"), services.get("task_manager"),
        )

    def require_session(self):
        if not self.queries.auth.get_session_status().is_logged_in:
            raise ClassroomRequestError(409, "请先登录课程录播")

    def _term_id(self, snapshot):
        return self.config.default_term_id or snapshot.current_term_id or None

    def _terms_payload(self, snapshot):
        return {
            "terms": [
                {
                    **_public_fields(term, "raw"),
                    "name": format_term_name(term.name, term.year, term.season),
                }
                for term in snapshot.terms
            ],
            "default_term_id": self._term_id(snapshot),
            "current_term_id": snapshot.current_term_id or None,
            "updated_at": snapshot.updated_at.isoformat(),
            "from_cache": snapshot.from_cache,
            "stale": snapshot.stale,
            "error": snapshot.error,
        }

    def _is_auth_busy(self) -> bool:
        return _is_lock_held(self._login_lock) or any(
            task.status in {"queued", "running"} and task.title in AUTH_TASK_TITLES.values()
            for task in self.queries.tasks.list_for_overview()
        )

    def _session_payload(self, session=None):
        if session is None:
            session = self.queries.auth.get_session_status()
        return {
            **_public_fields(session, "final_url"),
            "is_logging_in": self._is_auth_busy(),
        }

    def session(self):
        tasks = self.queries.tasks
        return {
            "session": self._session_payload(),
            "recent_tasks": [_task_summary(task) for task in tasks.list_recent(4)],
            "running_task_count": sum(tasks.count_by_status(status) for status in ("queued", "running")),
            "completed_task_count": tasks.count_by_status("succeeded"),
        }

    def _select_term(self, snapshot, term_id):
        if term_id == "__all__":
            return None
        selected = term_id or self._term_id(snapshot)
        term = next((term for term in snapshot.terms if term.id == selected), None)
        if term is None and term_id:
            raise ClassroomRequestError(404, "未找到指定学期")
        return term

    def _select_term_from_cached(self, snapshot, term_id):
        if snapshot is not None:
            return self._select_term(snapshot, term_id)
        if term_id and term_id != "__all__":
            raise ClassroomRequestError(404, "未找到指定学期")
        return None

    def _cached_overview_response(self, *, session, term_id):
        term_data = {"terms": [], "default_term_id": self.config.default_term_id or None}
        snapshot = self.queries.semesters.load_cached()
        if snapshot is not None:
            term_data = self._terms_payload(snapshot)
        term = self._select_term_from_cached(snapshot, term_id)
        cached_courses, has_cache, cache_updated_at = load_cached_courses(
            self.config, page=1, page_size=100, term=term,
        )
        files = self.queries.library.list_files()
        tasks = self.queries.tasks
        return {
            **term_data,
            "session": self._session_payload(session),
            "courses": [_public_fields(course, "raw") for course in cached_courses],
            "course_error": None,
            "live_lessons": [],
            "live_error": None,
            "recent_tasks": [_task_summary(task) for task in tasks.list_recent(4)],
            "running_task_count": tasks.count_by_status("running"),
            "completed_task_count": tasks.count_by_status("succeeded"),
            "file_summary": {"count": len(files), "size_bytes": sum(file.size_bytes for file in files)},
            "from_cache": bool(has_cache or snapshot is not None),
            "cache_updated_at": cache_updated_at or (snapshot.updated_at.isoformat() if snapshot is not None else None),
            "selected_term_id": term.id if term else None,
        }

    def overview(self, *, term_id=None, refresh=False):
        session = self.queries.auth.get_session_status()
        if not refresh and (not session.is_logged_in or self._is_auth_busy()):
            return self._cached_overview_response(session=session, term_id=term_id)
        if not session.is_logged_in:
            self.require_session()

        try:
            snapshot = self.queries.terms(refresh=refresh)
            term_data = self._terms_payload(snapshot)
            term = self._select_term(snapshot, term_id)
            data = self.queries.overview(term=term, refresh=refresh, session=session, allow_partial=False)
        except ClassroomClientError:
            if not refresh:
                try:
                    cached = self._cached_overview_response(session=session, term_id=term_id)
                except ClassroomRequestError:
                    cached = None
                if cached is not None and cached["from_cache"]:
                    return cached
            raise

        files = data.pop("files")
        return {
            **data, **term_data,
            "from_cache": False,
            "cache_updated_at": None,
            "session": self._session_payload(session),
            "selected_term_id": term.id if term else None,
            "courses": [_public_fields(course, "raw") for course in data["courses"]],
            "live_lessons": [asdict(lesson) for lesson in data["live_lessons"]],
            "recent_tasks": [_task_summary(task) for task in data["recent_tasks"]],
            "file_summary": {"count": len(files), "size_bytes": sum(file.size_bytes for file in files)},
        }

    def terms(self, refresh):
        if self.queries.auth.get_session_status().is_logged_in:
            return self._terms_payload(self.queries.terms(refresh=refresh))
        if refresh:
            self.require_session()
        snapshot = self.queries.semesters.load_cached()
        if snapshot is None:
            self.require_session()
        return self._terms_payload(snapshot)

    def courses(self, term_id, page, page_size, refresh):
        if self.queries.auth.get_session_status().is_logged_in:
            snapshot = self.queries.terms(refresh=refresh)
            term = self._select_term(snapshot, term_id)
            items = self.queries.courses(term=term, page=page, page_size=page_size, refresh=refresh)
            return {
                "courses": [_public_fields(course, "raw") for course in items],
                "term_id": term.id if term else None, "page": page, "page_size": page_size,
                "from_cache": False,
            }
        if refresh:
            self.require_session()
        snapshot = self.queries.semesters.load_cached()
        term = self._select_term_from_cached(snapshot, term_id)
        items, has_cache, cache_updated_at = load_cached_courses(
            self.config, page=page, page_size=page_size, term=term,
        )
        if not has_cache:
            self.require_session()
        return {
            "courses": [_public_fields(course, "raw") for course in items],
            "term_id": term.id if term else None,
            "page": page,
            "page_size": page_size,
            "from_cache": True,
            "cache_updated_at": cache_updated_at,
        }

    def _course_detail(self, course_id, *, refresh=False, reconcile=False):
        if self.queries.auth.get_session_status().is_logged_in:
            detail = self.queries.course_detail(course_id, refresh=refresh, reconcile=reconcile)
            if detail.course.id != course_id:
                raise ClassroomRequestError(404, "未找到指定课程")
            return detail
        if refresh:
            self.require_session()
        detail, _ = load_cached_course_detail(self.config, course_id)
        if detail is None:
            self.require_session()
        return detail

    def course(self, course_id, refresh):
        logged_in = self.queries.auth.get_session_status().is_logged_in
        from_cache = False
        cache_updated_at = None
        detail = None
        if not refresh and (not logged_in or self._is_auth_busy()):
            detail, cache_updated_at = load_cached_course_detail(self.config, course_id)
            if detail is not None:
                from_cache = True
            elif not logged_in:
                self.require_session()
        elif not logged_in:
            self.require_session()

        if detail is None:
            try:
                detail = self._course_detail(course_id, refresh=refresh, reconcile=True)
            except ClassroomClientError:
                if not refresh:
                    detail, cache_updated_at = load_cached_course_detail(self.config, course_id)
                    if detail is not None:
                        from_cache = True
                if detail is None:
                    raise
        lessons = []
        for lesson in detail.lessons:
            resources = [
                {
                    **_public_fields(resource, "token", "url"),
                    "id": str(index), "is_downloadable": downloadable,
                    "recording_key": recording_key(course_id, lesson.id, index) if resource.kind == "video" else None,
                    "url": resource.url if resource.url and (
                        (resource.kind == "video" and downloadable)
                        or (resource.kind == "cover" and _is_allowed_classroom_asset(resource.url, "/play/"))
                    ) else None,
                }
                for index, resource, downloadable in _resources(lesson)
            ]
            actions = []
            if self.registry.is_enabled("attendance") and lesson.is_live:
                actions.append({"id": "scan", "label": "识别签到码", "rpc_method": "classroom.scan_slide"})
            if any(resource["is_downloadable"] for resource in resources):
                actions.append({"id": "download", "label": "下载", "rpc_method": "classroom.download_lesson"})
            if self.registry.is_enabled("processing"):
                actions.append({"id": "extract", "label": "提取文字", "rpc_method": "classroom.extract_lesson"})
            extraction = self.services.maybe("extraction_service")
            transcribed = False
            if extraction is not None and hasattr(extraction, "has_real_transcript"):
                directory = extraction._lesson_dir(self.config.outputs_dir, detail, lesson)
                transcribed = extraction.has_real_transcript(directory / "transcript.md")
            lessons.append({**_public_fields(lesson, "raw", "resources"), "resources": resources,
                            "actions": actions, "transcribed": transcribed})
        return {"course": _public_fields(detail.course, "raw"), "lessons": lessons,
                "needs_refresh": False if from_cache else (detail.needs_refresh and not refresh),
                "from_cache": from_cache,
                "cache_updated_at": cache_updated_at,
                "ai_summary_enabled": self.registry.is_enabled("ai_summary")}

    def live(self, course_id, lesson_id, after_id):
        self.require_session()
        client = self.queries.client
        info = client.get_live_lesson_info(course_id, lesson_id)
        return {
            **live_info_payload(info, course_id, lesson_id, PREFIX),
            **live_ppt_payload(client, course_id, lesson_id, after_id, PREFIX),
        }

    def download(self, course_id, lesson_id, options):
        kind, resource_id = options.resource_kind, options.resource_id
        if kind is not None and kind not in DOWNLOAD_KINDS:
            raise ClassroomRequestError(400, "不支持该下载类型")
        if resource_id is not None and (not resource_id.isascii() or not resource_id.isdecimal()):
            raise ClassroomRequestError(400, "资源 ID 无效")
        if options.download_all and (kind is not None or resource_id is not None):
            raise ClassroomRequestError(400, "下载全部时不能指定单个资源")

        self.require_session()
        detail = self._course_detail(course_id)
        lesson = next((lesson for lesson in detail.lessons if lesson.id == lesson_id), None)
        if lesson is None:
            raise ClassroomRequestError(404, "未找到指定课次")
        selected = [
            (index, resource.kind) for index, resource, downloadable in _resources(lesson)
            if downloadable and (kind is None or resource.kind == kind)
            and (resource_id is None or str(index) == resource_id)
        ]
        if not selected:
            raise ClassroomRequestError(404, "未找到可下载的资源")
        if not options.download_all:
            selected = selected[:1]

        def worker(progress):
            client = self.queries.client
            for completed, (index, resource_kind) in enumerate(selected, start=1):
                progress.raise_if_cancelled()
                if resource_kind == "video":
                    client.save_recording(course_id, lesson_id, index, progress)
                else:
                    client.save_lesson_export(course_id, lesson_id, resource_kind)
                progress(completed * 100 // len(selected), f"已下载 {completed}/{len(selected)} 个资源")
                progress.clear_detail()
            return "/downloads"

        task = self.queries.tasks.start(f"下载课次 · {lesson.title}", worker)
        return self._task_payload(task)

    def downloads(self):
        library = self.queries.library
        by_recording_key, by_titles = _load_download_lesson_index(self.config.cache_dir)
        files, grouped = [], {}
        for file in library.list_files():
            path = file.relative_path
            if not _valid_relative_path(path) or PurePosixPath(path).suffix == ".part":
                continue
            try:
                resolved = library.resolve(path)
                if resolved != library.root.resolve() / path:
                    continue
                modified_at = datetime.fromtimestamp(resolved.stat().st_mtime, timezone.utc).isoformat()
            except (ValueError, FileNotFoundError, RuntimeError):
                continue
            parts = PurePosixPath(path).parts
            course_title = parts[0] if len(parts) >= 2 else None
            lesson_title = parts[1] if len(parts) >= 3 else None
            course_id, lesson_id = _ppt_meta_lesson_ids(resolved)
            if not (course_id and lesson_id):
                rec_match = _RECORDING_KEY_RE.match(file.name)
                if rec_match:
                    resolved_pair = by_recording_key.get(rec_match.group(1).lower())
                    if resolved_pair:
                        course_id, lesson_id = resolved_pair
            if not (course_id and lesson_id) and course_title and lesson_title:
                resolved_pair = by_titles.get((course_title, lesson_title))
                if resolved_pair:
                    course_id, lesson_id = resolved_pair
            row = {
                **asdict(file), "root": "downloads", "modified_at": modified_at,
                "course_title": course_title, "lesson_title": lesson_title,
                "course_id": course_id, "lesson_id": lesson_id,
            }
            files.append(row)
            grouped.setdefault((course_title, lesson_title), []).append(row)
        return {
            "files": files,
            "groups": [
                {"course_title": course, "lesson_title": lesson, "files": group}
                for (course, lesson), group in grouped.items()
            ],
            "ai_summary_enabled": self.registry.is_enabled("ai_summary"),
        }

    def delete(self, path):
        if not _valid_relative_path(path) or PurePosixPath(path).suffix == ".part":
            raise ClassroomRequestError(400, "文件路径非法")
        try:
            library = self.queries.library
            if library.resolve(path) != library.root.resolve() / path:
                raise ValueError("文件路径非法")
            library.delete(path)
        except (ValueError, RuntimeError) as exc:
            raise ClassroomRequestError(400, "文件路径非法") from exc
        except FileNotFoundError as exc:
            raise ClassroomRequestError(404, "文件不存在") from exc
        except OSError as exc:
            raise ClassroomRequestError(409, "无法删除文件") from exc
        return {"ok": True}

    def auth_task(self, operation):
        with self._auth_lock:
            self._require_idle_auth()
            # Verification can recover a missing session from saved credentials.
            task = self.queries.start_auth_task(operation)
        return self._task_payload(task)

    def logout(self):
        try:
            with self._auth_lock:
                self._require_idle_auth()
                self.queries.auth.clear_session()
                session = self.queries.auth.get_session_status()
        except OSError as exc:
            raise ClassroomRequestError(409, "无法清除课程录播会话") from exc
        return {"ok": True, "session": self._session_payload(session)}

    def _require_idle_auth(self):
        if self._is_auth_busy():
            raise ClassroomRequestError(409, "登录正在进行")

    def _task_payload(self, task):
        snapshot = self.queries.tasks.as_dict(task.id) or asdict(task)
        return {"ok": True, "task": snapshot}


def build_desktop_router(context):
    router = APIRouter(prefix=PREFIX, route_class=_ClassroomRoute)
    service = ClassroomDesktopService(context)
    client = service.queries.client

    @router.get("/overview")
    def overview(term_id: TermIdentifier = None, refresh: bool = False):
        return service.overview(term_id=term_id, refresh=refresh)

    @router.get("/session")
    def session():
        return service.session()

    @router.get("/terms")
    def terms(refresh: bool = False):
        return service.terms(refresh)

    @router.get("/courses")
    def courses(
        term_id: TermIdentifier = None, page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 100, refresh: bool = False,
    ):
        return service.courses(term_id, page, page_size, refresh)

    @router.get("/courses/{course_id}")
    def course(course_id: Identifier, refresh: bool = False):
        return service.course(course_id, refresh)

    @router.get(LESSON + "/live")
    def live(course_id: Identifier, lesson_id: Identifier, after_id: Annotated[int, Query(ge=0)] = 0):
        return service.live(course_id, lesson_id, after_id)

    @router.get(LESSON + "/live/playlist")
    def playlist(course_id: Identifier, lesson_id: Identifier, quality: str = "original"):
        if quality not in dict(LIVE_QUALITIES):
            raise HTTPException(400, "不支持该清晰度")
        service.require_session()
        return Response(
            live_playlist(client, course_id, lesson_id, quality, PREFIX),
            media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"},
        )

    @router.get("/live/media")
    def media(url: str):
        if not is_allowed_live_media_url(url):
            raise HTTPException(400, "不允许代理该媒体地址")
        service.require_session()
        content, content_type = live_media(client, url, PREFIX)
        return Response(content, media_type=content_type.split(";", 1)[0], headers={"Cache-Control": "no-store"})

    @router.get("/live/ppt-image")
    def ppt_image(url: str):
        if not is_allowed_live_ppt_image_url(url):
            raise HTTPException(400, "不允许代理该课件图片地址")
        service.require_session()
        content, content_type = client.download_live_ppt_image(url)
        return Response(content, media_type=content_type.split(";", 1)[0], headers={"Cache-Control": "private, max-age=10"})

    @router.post(LESSON + "/download")
    def download(course_id: Identifier, lesson_id: Identifier, options: _DownloadOptions | None = None):
        return service.download(course_id, lesson_id, options or _DownloadOptions())

    @router.get(LESSON + "/ppt")
    def ppt(course_id: Identifier, lesson_id: Identifier):
        if not service.queries.auth.get_session_status().is_logged_in:
            cached_ppt = find_cached_ppt_path(service.config, course_id, lesson_id)
            if cached_ppt is None:
                service.require_session()
            try:
                content = cached_ppt.read_bytes()
            except OSError as exc:
                raise ClassroomRequestError(409, "本地课件不可用") from exc
            return Response(
                content,
                media_type="application/octet-stream",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        exported = client.download_lesson_export(course_id, lesson_id, "ppt")
        return Response(exported.content, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    def checked_file(path):
        library = service.queries.library
        if not _valid_relative_path(path) or PurePosixPath(path).suffix == ".part":
            raise HTTPException(400, "文件路径非法")
        if library.resolve(path) != library.root.resolve() / path:
            raise HTTPException(400, "文件路径非法")
        return path

    @router.post("/downloads/local/{action}")
    def open_download(action: Literal["open", "reveal"], body: _DeleteOptions):
        library = service.queries.library
        try:
            path = checked_file(body.relative_path)
            if action == "open":
                if PurePosixPath(path).suffix.lower() not in {
                    ".mp4", ".mp3", ".m4a", ".wav", ".webm", ".mov", ".ppt", ".pptx",
                    ".pdf", ".docx", ".srt", ".txt", ".md", ".png", ".jpg", ".jpeg", ".vtt",
                }:
                    raise HTTPException(400, "此类型请在文件夹中查看")
                library.open_file(path)
            else:
                library.reveal_file(path)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(409, "本地文件不可用") from exc
        return {"ok": True}

    @router.post("/downloads/delete-many")
    def delete_many(body: _BatchDelete):
        try:
            paths = [checked_file(path) for path in dict.fromkeys(body.relative_paths)]
            return {"deleted": service.queries.library.delete_many(paths)}
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(409, "删除失败，请刷新文件列表") from exc

    @router.get("/downloads")
    def downloads():
        return service.downloads()

    @router.post("/downloads/delete")
    def delete(options: _DeleteOptions):
        return service.delete(options.relative_path)

    @router.post("/auth/login")
    def login():
        return service.auth_task("login")

    @router.post("/auth/verify")
    def verify():
        return service.auth_task("verify")

    @router.post("/auth/logout")
    def logout():
        return service.logout()

    return router


def register_rpc(context):
    registry = context.services.maybe("plugin_rpc")
    if registry is None:
        return

    async def lesson_action(destination, _call, params):
        plugin_id = destination.split(".", 1)[0]
        if not context.registry.is_enabled(plugin_id):
            raise PluginRpcError("目标插件未启用")
        return await registry.call(plugin_id="classroom", permissions=(destination,),
                                   method=destination, params=dict(params))

    for local, destination in (
        ("classroom.extract_lesson", "processing.extract_lesson"),
        ("classroom.scan_slide", "attendance.scan_slide"),
    ):
        if local not in registry.methods:
            registry.register(local, partial(lesson_action, destination))

    def invoke(model, operation, _call, params):
        try:
            options = model.model_validate(dict(params))
            service = ClassroomDesktopService(context)
            if operation == "overview":
                return service.overview(**options.model_dump())
            return service.download(options.course_id, options.lesson_id, options)
        except ValidationError as exc:
            raise PluginRpcInvalidParams("请求参数无效") from exc
        except ClassroomRequestError as exc:
            error = PluginRpcInvalidParams if exc.status == 400 else PluginRpcError
            raise error(str(exc)) from exc
        except ClassroomClientError as exc:
            raise PluginRpcError(str(exc)) from exc

    for method, model, operation in (
        ("classroom.overview", _OverviewParams, "overview"),
        ("classroom.download_lesson", _DownloadParams, "download"),
    ):
        if method not in registry.methods:
            registry.register(method, partial(invoke, model, operation))
