"""Signed, reusable media URLs for the loopback desktop sidecar."""

from __future__ import annotations

import base64
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal, get_args
from unicodedata import category
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, StrictInt
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from .core.config import AppConfig


MEDIA_SIGN_PATH = "/api/v1/media/sign"
MEDIA_STREAM_PREFIX = "/api/v1/media/stream/"
MediaRoot = Literal["downloads", "outputs", "cache"]
MediaPurpose = Literal["video", "audio", "image", "download", "hls"]
_VIDEO = frozenset({".mp4", ".m4v", ".webm", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".mpeg", ".mpg", ".ts"})
_AUDIO = frozenset({".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".weba"})
_IMAGE = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico", ".svg"})
_SUBTITLES = frozenset({".srt", ".vtt"})
_PLAYLISTS = frozenset({".m3u", ".m3u8"})
_HLS = _PLAYLISTS | _AUDIO | _SUBTITLES | {".ts", ".mp4", ".m4s", ".cmfv", ".cmfa"}
_SCOPED_SUFFIXES = {
    "video": _VIDEO | _SUBTITLES,
    "audio": _AUDIO | _SUBTITLES,
    "image": _IMAGE,
    "hls": _HLS,
    "download": _VIDEO | _AUDIO | _IMAGE | _HLS | {".pdf"},
}
_FORBIDDEN_MEDIA = "该插件未声明媒体访问权限"
_HLS_URI = re.compile(r'([:,]\s*URI=")([^"]*)"')
_HLS_URI_TAGS = frozenset({
    "#EXT-X-MAP", "#EXT-X-KEY", "#EXT-X-SESSION-KEY", "#EXT-X-MEDIA", "#EXT-X-I-FRAME-STREAM-INF",
    "#EXT-X-PART", "#EXT-X-PRELOAD-HINT", "#EXT-X-RENDITION-REPORT",
})
_MAX_PLAYLIST_BYTES = 8 * 1024 * 1024
_TOKEN = re.compile(r"([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]{43})")
_RANGE = re.compile(r"bytes=([0-9]*)-([0-9]*)", re.IGNORECASE)
_STREAM_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    # Media URLs share an origin with plugin pages. Also protect direct navigation
    # to a signed file with an active content type such as HTML or SVG.
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Referrer-Policy": "no-referrer",
}
_CHUNK_SIZE = 256 * 1024


class _SignRequest(BaseModel):
    root: MediaRoot
    path: str
    purpose: MediaPurpose
    ttl_seconds: StrictInt = 300


def _normalize_path(path: str) -> str:
    parts = path.split("/")
    # Colons and trailing dots/spaces can change how Windows opens a path.
    if (
        path.startswith("/")
        or any(c in "\\:" or category(c) in {"Cc", "Cs"} for c in path)
        or any(p == ".." or (p != "." and p.endswith((".", " "))) for p in parts)
    ):
        raise ValueError("Invalid media path")
    normalized = PurePosixPath(path).as_posix()
    if normalized == ".":
        raise ValueError("Invalid media path")
    return normalized


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass(frozen=True, slots=True)
class _MediaSession:
    root: MediaRoot
    path: str
    purpose: MediaPurpose
    exp: int
    plugin_id: str | None = None
    directory: str | None = None


class MediaSessionSigner:
    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)

    def sign(
        self, root: MediaRoot, path: str, purpose: MediaPurpose, *,
        ttl_seconds: int = 300, plugin_id: str | None = None,
    ) -> tuple[str, int]:
        if root not in get_args(MediaRoot) or purpose not in get_args(MediaPurpose):
            raise ValueError("Invalid media root or purpose")
        expires_at = int(time.time()) + max(15, min(3600, ttl_seconds))
        session = _MediaSession(root, _normalize_path(path), purpose, expires_at, plugin_id)
        return self._encode(session), expires_at

    def sign_hls_reference(self, session: _MediaSession, directory: PurePosixPath, path: str) -> str:
        return self._encode(replace(
            session, path=(directory / path).as_posix(), purpose="hls", directory=directory.as_posix(),
        ))

    def _encode(self, session: _MediaSession) -> str:
        payload = {"root": session.root, "path": session.path, "purpose": session.purpose, "exp": session.exp}
        if session.plugin_id is not None:
            payload["plugin_id"] = session.plugin_id
        if session.directory is not None:
            payload["directory"] = session.directory
        encoded = _base64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
        return f"{encoded}.{self._signature(encoded)}"

    def verify(self, token: str) -> _MediaSession:
        match = _TOKEN.fullmatch(token)
        if match is None or not hmac.compare_digest(self._signature(match[1]), match[2]):
            raise ValueError("Invalid media token")
        encoded = match[1]
        session = _MediaSession(**json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))))
        if session.exp <= time.time():
            raise ValueError("Expired media token")
        return session

    def _signature(self, encoded: str) -> str:
        return _base64url(hmac.digest(self._key, encoded.encode("ascii"), "sha256"))


def _open_checked(root: Path, target: Path) -> BinaryIO:
    """Open the resolved path without following a link swapped in after resolve()."""
    if os.name == "nt":
        # Windows has no dir_fd/O_NOFOLLOW. Check the path of the actual handle
        # before reading any bytes, including when a directory junction changed.
        import ctypes
        import msvcrt
        from ctypes import wintypes

        file = target.open("rb", buffering=0)
        try:
            final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
            final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
            final_path.restype = wintypes.DWORD
            buffer = ctypes.create_unicode_buffer(32768)
            length = final_path(msvcrt.get_osfhandle(file.fileno()), buffer, len(buffer), 0)
            if not 0 < length < len(buffer):
                raise PermissionError("Cannot verify media file path")
            opened = buffer.value
            if opened.startswith("\\\\?\\UNC\\"):
                opened = "\\\\" + opened[8:]
            elif opened.startswith("\\\\?\\"):
                opened = opened[4:]
            # Use canonical component spelling to also handle case-sensitive NTFS directories.
            if Path(opened).parts[:len(root.parts)] != root.parts:
                raise PermissionError("Media file escapes its directory")
        except BaseException:
            file.close()
            raise
        return file

    # Start at the filesystem anchor so the configured root's parents cannot
    # be swapped for links either. The final descriptor is the one we stream.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(target.anchor, directory_flags)
    try:
        for part in target.parts[1:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        return os.fdopen(fd, "rb", buffering=0)
    finally:
        os.close(directory)


def _open_media(root: Path, path: str) -> tuple[BinaryIO, int, Path]:
    try:
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise PermissionError("Media file escapes its directory")
        if not stat.S_ISREG(target.stat().st_mode):
            raise FileNotFoundError
        file = _open_checked(root, target)
        try:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise FileNotFoundError
            return file, info.st_size, target
        except BaseException:
            file.close()
            raise
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(404, "Media file not found", headers=_STREAM_HEADERS) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(403, "Cannot access media path", headers=_STREAM_HEADERS) from exc


def _content_type(path: Path, purpose: MediaPurpose) -> str:
    suffix = path.suffix.lower()
    if suffix in _PLAYLISTS:
        return "application/vnd.apple.mpegurl"
    if suffix == ".ts" and purpose == "hls":
        return "video/mp2t"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _rewrite_playlist(
    file: BinaryIO, session: _MediaSession, directory: PurePosixPath, signer: MediaSessionSigner,
) -> bytes:
    def signed_uri(uri: str, *, key: bool = False) -> str:
        parsed = urlsplit(uri)
        if parsed.scheme or parsed.netloc or uri.startswith("/"):
            raise ValueError("HLS references must be relative")
        path = _normalize_path(unquote(parsed.path, errors="strict"))
        if session.plugin_id is not None:
            allowed = {".key"} if key else _HLS
            if PurePosixPath(path).suffix.lower() not in allowed:
                raise ValueError(_FORBIDDEN_MEDIA)
        return MEDIA_STREAM_PREFIX + signer.sign_hls_reference(session, directory, path)

    content = file.read(_MAX_PLAYLIST_BYTES + 1)
    if len(content) > _MAX_PLAYLIST_BYTES:
        raise HTTPException(413, "HLS playlist is too large", headers=_STREAM_HEADERS)
    try:
        lines = []
        for line in content.decode("utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                line = signed_uri(line)
            elif (tag := line.partition(":")[0]) in _HLS_URI_TAGS:
                key = tag in {"#EXT-X-KEY", "#EXT-X-SESSION-KEY"}
                line = _HLS_URI.sub(lambda match: match[1] + signed_uri(match[2], key=key) + '"', line)
            lines.append(line)
        return ("\n".join(lines) + "\n").encode("utf-8")
    except ValueError as exc:
        raise HTTPException(403, str(exc), headers=_STREAM_HEADERS) from exc


def _byte_range(value: str, size: int) -> tuple[int, int] | None:
    match = _RANGE.fullmatch(value.strip())
    if not match or not any(match.groups()):
        return None

    def offset(digits: str) -> int:
        # Clamp before int() so even an oversized suffix or end is valid.
        significant = digits.lstrip("0")
        return min(size, int(significant or "0")) if len(significant) <= len(str(size)) else size

    left, right = match.groups()
    start = offset(left) if left else size - offset(right)
    end = min(size - 1, offset(right)) if left and right else size - 1
    return (start, end) if start <= end else None


class _MediaResponse(StreamingResponse):
    def __init__(self, file: BinaryIO, start: int, length: int, status: int, headers: dict[str, str]):
        self._file = file

        def chunks():
            file.seek(start)
            remaining = length
            while remaining:
                chunk = file.read(min(remaining, _CHUNK_SIZE))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

        super().__init__(chunks(), status_code=status, headers=headers)

    async def __call__(self, scope, receive, send):
        # Close even when a client disconnects before consuming the first chunk.
        with self._file:
            await super().__call__(scope, receive, send)


class DesktopMediaRouter:
    def __init__(self, config: AppConfig) -> None:
        self.signer = MediaSessionSigner()
        self._roots = {
            "downloads": config.downloads_dir.resolve(),
            "outputs": config.outputs_dir.resolve(),
            "cache": config.cache_dir.resolve(),
        }
        self.router = APIRouter()
        self.router.post(MEDIA_SIGN_PATH)(self.sign)
        # Public stream requests have no fallback to plugin-provided routes.
        self.stream_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
        self.stream_app.api_route(f"{MEDIA_STREAM_PREFIX}{{token}}", methods=["GET", "HEAD"])(self.stream)

    def sign(self, options: _SignRequest, request: Request):
        try:
            path = _normalize_path(options.path)
        except ValueError as exc:
            raise HTTPException(403, str(exc)) from exc
        plugin_id = getattr(request.state, "desktop_scoped_plugin_id", None)
        if plugin_id is not None:
            capabilities = getattr(request.state, "desktop_media_capabilities", frozenset())
            declared_roots = capabilities.intersection(get_args(MediaRoot))
            declared_purposes = capabilities.intersection(_SCOPED_SUFFIXES)
            suffix = PurePosixPath(path).suffix.lower()
            if (
                not (declared_roots or declared_purposes)
                or (declared_roots and options.root not in declared_roots)
                or (declared_purposes and declared_purposes.isdisjoint({options.purpose, "download"}))
                or suffix not in _SCOPED_SUFFIXES[options.purpose]
            ):
                raise HTTPException(403, _FORBIDDEN_MEDIA)
        file, size, target = _open_media(self._roots[options.root], path)
        with file:
            if plugin_id is not None and target.suffix.lower() != suffix:
                raise HTTPException(403, _FORBIDDEN_MEDIA)
        token, expires_at = self.signer.sign(
            options.root, path, options.purpose, ttl_seconds=options.ttl_seconds,
            plugin_id=plugin_id,
        )
        return {
            "url": f"{MEDIA_STREAM_PREFIX}{token}", "token": token, "expires_at": expires_at,
            "purpose": options.purpose, "content_type": _content_type(target, options.purpose), "size": size,
        }

    async def stream(self, token: str, request: Request) -> Response:
        try:
            session = self.signer.verify(token)
        except ValueError as exc:
            raise HTTPException(403, str(exc), headers=_STREAM_HEADERS) from exc
        root = self._roots[session.root]
        boundary = root / session.directory if session.directory is not None else root
        path = PurePosixPath(session.path)
        relative = path.relative_to(session.directory) if session.directory is not None else path
        file, size, target = await run_in_threadpool(_open_media, boundary, relative.as_posix())
        try:
            if session.plugin_id is not None and target.suffix.lower() != path.suffix.lower():
                raise HTTPException(403, _FORBIDDEN_MEDIA, headers=_STREAM_HEADERS)
            if target.suffix.lower() in _PLAYLISTS:
                directory = PurePosixPath(target.parent.relative_to(root).as_posix())
                with file:
                    playlist = await run_in_threadpool(_rewrite_playlist, file, session, directory, self.signer)
                file, size = io.BytesIO(playlist), len(playlist)
            headers = {
                **_STREAM_HEADERS, "Accept-Ranges": "bytes", "Content-Type": _content_type(target, session.purpose),
            }
            if session.purpose == "download":
                filename = quote(PurePosixPath(session.path).name, safe="")
                headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}"
            ranges = request.headers.getlist("range")
            start, length, status = 0, size, 200
            if ranges:
                interval = _byte_range(ranges[0], size) if len(ranges) == 1 else None
                if interval is None:
                    file.close()
                    return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
                start, end = interval
                length, status = end - start + 1, 206
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            headers["Content-Length"] = str(length)
            if request.method == "HEAD":
                file.close()
                return Response(status_code=status, headers=headers)
            return _MediaResponse(file, start, length, status, headers)
        except BaseException:
            file.close()
            raise
