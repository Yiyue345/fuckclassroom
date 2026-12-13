import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from fuckclassroom.classroom import ClassroomClientError
from fuckclassroom.classroom.client import (
    _AssetRedirectHandler, _is_allowed_classroom_asset, _request_headers, _safe_filename,
)


def allowed_recording_url(url: str) -> bool:
    return any(_is_allowed_classroom_asset(url, prefix) for prefix in ("/play/", "/pgc/"))


def recording_key(course_id, lesson_id, resource_index):
    identity = json.dumps((course_id, lesson_id, resource_index), separators=(",", ":")).encode("utf-8")
    return hashlib.blake2s(identity, digest_size=12).hexdigest()


def save_recording(client, course_id: str, lesson_id: str, resource_index: int, progress) -> Path:
    detail = client.get_course_detail(course_id)
    lesson = next((lesson for lesson in detail.lessons if lesson.id == lesson_id), None)
    if lesson is None or not 0 <= resource_index < len(lesson.resources):
        raise ClassroomClientError("未找到指定录像")
    resource = lesson.resources[resource_index]
    if resource.kind != "video" or not resource.url or not allowed_recording_url(resource.url):
        raise ClassroomClientError("不允许下载该录像地址")

    root = client.config.downloads_dir.resolve()
    course_name = _safe_filename(detail.course.title).rstrip(". ") or "未命名"
    lesson_name = _safe_filename(lesson.title).rstrip(". ") or "未命名"
    number = sum(item.kind == "video" for item in lesson.resources[:resource_index + 1])
    suffix = recording_key(course_id, lesson_id, resource_index)
    target = root / course_name / lesson_name / f"录像_{number}_{suffix}.mp4"
    if target.resolve() != target:
        raise ClassroomClientError("录像保存路径非法")
    if target.is_file() and target.stat().st_size > 0:
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    request = Request(resource.url, headers=_request_headers("video/mp4, application/octet-stream"))
    opener = build_opener(
        _AssetRedirectHandler(allowed_recording_url, "不允许跳转到该录像地址"),
        HTTPCookieProcessor(client._cookie_jar()),
    )
    temporary = None
    try:
        with opener.open(request, timeout=60) as response:
            content_type = response.headers.get_content_type()
            if content_type not in {"video/mp4", "application/octet-stream"}:
                raise ClassroomClientError("平台未返回 MP4 录像")
            length = response.headers.get("Content-Length")
            total = int(length) if length and length.isdecimal() else 0
            with NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as output:
                temporary = Path(output.name)
                received = 0
                previous_percent = -1
                while True:
                    if progress is not None:
                        progress.raise_if_cancelled()
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                    received += len(chunk)
                    percent = min(99, received * 100 // total) if total else 0
                    if progress is not None and percent != previous_percent:
                        progress.detail(percent, "正在下载课堂录像")
                        previous_percent = percent
                if not received or (total and received != total):
                    raise ClassroomClientError("录像下载不完整")
        if progress is not None:
            progress.raise_if_cancelled()
        temporary.replace(target)
    except URLError as exc:
        raise ClassroomClientError("课堂录像下载失败") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
