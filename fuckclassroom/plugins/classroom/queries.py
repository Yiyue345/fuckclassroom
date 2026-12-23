from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from urllib.parse import quote

from ...auth import LoginSessionService
from ...classroom import ClassroomClient, ClassroomClientError, CourseDetail, rewrite_live_playlist
from ...classroom.downloads import DownloadLibrary
from ...classroom.semester_sync import SemesterSyncService
from ...core.tasks import TaskManager

if TYPE_CHECKING:
    from .services import ClassroomClientProcessProxy


AUTH_TASK_TITLES = {
    "login": "课程录播登录",
    "verify": "验证课程录播会话",
    "startup": "恢复课程录播登录",
}


def _reconcile_live_status(detail: CourseDetail, live_ids: set[str]) -> CourseDetail:
    lessons = []
    for lesson in detail.lessons:
        if lesson.id in live_ids:
            lessons.append(replace(lesson, is_live=True, status_label="直播中"))
            continue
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
    return replace(detail, lessons=lessons)


@dataclass
class ClassroomQueries:
    client: ClassroomClient | ClassroomClientProcessProxy
    semesters: SemesterSyncService
    auth: LoginSessionService
    library: DownloadLibrary
    tasks: TaskManager

    def terms(self, *, refresh=False):
        return self.semesters.sync(force=refresh)

    def courses(self, *, term=None, term_id=None, page=1, page_size=50, refresh=False):
        return self.client.list_courses(
            page=page, page_size=page_size, term=term, term_id=term_id, force_refresh=refresh,
        )

    def course_detail(self, course_id, *, refresh=False, reconcile=False):
        fetch = self.client.refresh_course_detail if refresh else self.client.get_course_detail
        detail = fetch(course_id)
        if not reconcile:
            return detail
        try:
            live_ids = {item.lesson_id for item in self.client.list_current_live_lessons([detail.course])}
        except ClassroomClientError:
            return detail
        return _reconcile_live_status(detail, live_ids)

    def overview(self, *, term=None, term_id=None, refresh=False, session=None, allow_partial=True):
        if session is None:
            session = self.auth.get_session_status()
        courses, live_lessons = [], []
        course_error = live_error = None
        if session.is_logged_in:
            try:
                courses = self.courses(term=term, term_id=term_id, page_size=100, refresh=refresh)
            except ClassroomClientError as exc:
                if not allow_partial:
                    raise
                course_error = str(exc)
            if courses:
                try:
                    live_lessons = self.client.list_current_live_lessons(courses)
                except ClassroomClientError as exc:
                    if not allow_partial:
                        raise
                    live_error = str(exc)
        return {
            "session": session,
            "courses": courses,
            "course_error": course_error,
            "live_lessons": live_lessons,
            "live_error": live_error,
            "files": self.library.list_files(),
            "recent_tasks": self.tasks.list_recent(4),
            "running_task_count": self.tasks.count_by_status("running"),
            "completed_task_count": self.tasks.count_by_status("succeeded"),
        }

    def start_auth_task(self, operation):
        title = AUTH_TASK_TITLES[operation]

        def worker(progress):
            action = self.auth.login_for_web if operation == "login" else self.auth.verify_for_web
            action(progress)
            return "/accounts#classroom-session"

        return self.tasks.start(title, worker)


LIVE_QUALITIES = (("original", "原画"), ("high", "高清"), ("standard", "流畅"))


def live_info_payload(info, course_id, lesson_id, prefix):
    playlist_endpoint = (
        f"{prefix}/courses/{quote(course_id, safe='')}/lessons/"
        f"{quote(lesson_id, safe='')}/live/playlist"
    )
    qualities = [
        {"id": quality, "label": label, "playlist_url": f"{playlist_endpoint}?quality={quality}"}
        for quality, label in LIVE_QUALITIES
        if quality in info.playlist_urls
    ]
    return {
        "course_id": info.course_id,
        "lesson_id": info.lesson_id,
        "course_title": info.course_title,
        "lesson_title": info.lesson_title,
        "lecturer": info.lecturer,
        "room_name": info.room_name,
        "start_at": info.start_at,
        "end_at": info.end_at,
        "is_live": info.is_live,
        "ppt_running": info.ppt_running,
        "official_url": info.official_url,
        "qualities": qualities,
        "playlist_url": qualities[0]["playlist_url"] if qualities else "",
    }


def live_ppt_payload(client, course_id, lesson_id, after_id, prefix):
    after_id = max(0, after_id)
    slides = client.list_live_ppt_slides(course_id, lesson_id, after_id=after_id)
    image_endpoint = f"{prefix}/live/ppt-image"
    return {
        "slides": [
            {
                "id": slide.id,
                "image_url": f"{image_endpoint}?url={quote(slide.image_url, safe='')}",
                "thumbnail_url": (
                    f"{image_endpoint}?url={quote(slide.thumbnail_url, safe='')}"
                    if slide.thumbnail_url else ""
                ),
                "created_at": slide.created_at,
                "offset_seconds": slide.offset_seconds,
            }
            for slide in slides
        ],
        "total": len(slides),
        "last_id": max((slide.id for slide in slides), default=after_id),
    }


def live_playlist(client, course_id, lesson_id, quality, prefix):
    source_url = client.get_live_playlist_url(course_id, lesson_id, quality)
    content, _ = client.download_live_media(source_url, max_bytes=2 * 1024 * 1024)
    return rewrite_live_playlist(content.decode("utf-8", errors="replace"), source_url, f"{prefix}/live/media")


def live_media(client, url, prefix):
    content, content_type = client.download_live_media(url)
    if "mpegurl" in content_type.lower() or url.split("?", 1)[0].lower().endswith(".m3u8"):
        content = rewrite_live_playlist(
            content.decode("utf-8", errors="replace"), url, f"{prefix}/live/media",
        ).encode("utf-8")
        content_type = "application/vnd.apple.mpegurl"
    return content, content_type
