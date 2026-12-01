"""Standalone loopback HTTP server for the Phase 0 desktop labs."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import hmac
from http.client import HTTPConnection, HTTPException as HTTPClientError
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import tempfile
import time
from urllib.parse import urlsplit
from uuid import uuid4
import wave

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn


HOST_ORIGINS = frozenset({
    "http://tauri.localhost", "tauri://localhost", "https://tauri.localhost",
    "http://localhost:5173", "http://127.0.0.1:5173",
})
PLUGIN_ID = "hello-desktop"
PLUGIN_API = f"/api/v1/plugins/{PLUGIN_ID}"
PLUGIN_UI = f"/plugin-ui/{PLUGIN_ID}"
HOST_PLUGIN = f"/api/v1/host/plugins/{PLUGIN_ID}"
CHILD_BRIDGE = "/desktop-bridge/hello"
DEFAULT_PLUGIN_DIR = Path(__file__).resolve().parents[1] / "examples" / "hello-desktop-plugin"
MEDIA_TTL = 120
MAX_DEMO_TASKS = 16
HLS_CONTENT_TYPE = "application/vnd.apple.mpegurl"
HLS_SEGMENT_COUNT = 3
HLS_FRAMES_PER_SEGMENT = 48
HLS_FRAME_SAMPLES = 1024
HLS_SAMPLE_RATE = 48_000
HLS_DURATION = HLS_FRAMES_PER_SEGMENT * HLS_FRAME_SAMPLES / HLS_SAMPLE_RATE


def make_wav() -> bytes:
    sample_rate = 44_100
    samples = (
        round(5400 * math.sin(2 * math.pi * 440 * index / sample_rate))
        for index in range(sample_rate * 3)
    )
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        wav.writeframes(b"".join(struct.pack("<h", sample) for sample in samples))
    return output.getvalue()


def _psi(section: bytes) -> bytes:
    """Prefix a PAT/PMT section with a pointer and append its MPEG-2 CRC."""
    crc = 0xFFFFFFFF
    for byte in section:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    return b"\x00" + section + crc.to_bytes(4, "big")


def _ts_packet(pid: int, continuity: int, payload: bytes, pcr: int | None = None) -> bytes:
    # Each packet starts a section or a complete PES packet. Padding goes in
    # the adaptation field, outside the payload understood by the demuxer.
    adaptation = bytearray(b"\x00")
    if pcr is not None:
        adaptation[0] = 0x10
        adaptation.extend(((pcr << 15) | 0x7E00).to_bytes(6, "big"))
    adaptation.extend(b"\xff" * (183 - len(payload) - len(adaptation)))
    header = bytes((0x47, 0x40 | (pid >> 8), pid & 0xFF, 0x30 | (continuity & 0x0F)))
    return header + bytes((len(adaptation),)) + adaptation + payload


def make_hls_segments() -> tuple[bytes, ...]:
    # AAC-LC stereo silent access unit from hls.js's AAC helper (Apache-2.0).
    # https://github.com/video-dev/hls.js/blob/master/src/remux/aac-helper.ts
    # ADTS adds the format and length for this 48 kHz access unit.
    aac_frame = bytes.fromhex("fff14c80021ffc 210049900219002380")
    pat = _psi(bytes.fromhex("00b00d0001c100000001f000"))
    pmt = _psi(bytes.fromhex("02b0120001c10000e100f0000fe100f000"))
    segments = []
    for index in range(HLS_SEGMENT_COUNT):
        packets = [_ts_packet(0, index, pat), _ts_packet(0x1000, index, pmt)]
        for frame in range(HLS_FRAMES_PER_SEGMENT):
            sample = (index * HLS_FRAMES_PER_SEGMENT + frame) * HLS_FRAME_SAMPLES
            pts = 90_000 + sample * 90_000 // HLS_SAMPLE_RATE
            pts_bytes = bytes((
                0x21 | ((pts >> 29) & 0x0E), (pts >> 22) & 0xFF,
                ((pts >> 14) & 0xFE) | 1, (pts >> 7) & 0xFF, ((pts << 1) & 0xFE) | 1,
            ))
            pes = b"\x00\x00\x01\xc0" + (8 + len(aac_frame)).to_bytes(2, "big")
            pes += b"\x80\x80\x05" + pts_bytes + aac_frame
            packets.append(_ts_packet(0x100, frame, pes, pcr=pts - 9_000))
        segments.append(b"".join(packets))
    return tuple(segments)


def read_manifest(plugin_dir: Path) -> dict:
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    ui = manifest["ui"]
    entry = ui["page"]["entry"]
    if (
        manifest["id"] != PLUGIN_ID
        or ui["api_version"] != 1
        or not isinstance(manifest["version"], str)
        or not entry.startswith("ui/")
        or _ui_file(plugin_dir, entry[3:]) is None
    ):
        raise ValueError("Invalid hello-desktop UI manifest")
    for slot in ui["micro_slots"]:
        if slot["rpc_method"] != "tasks.demo" or not all(
            isinstance(slot.get(key), str) for key in ("id", "slot", "label")
        ):
            raise ValueError("Invalid hello-desktop micro-slot")
    return manifest


def _ui_file(plugin_dir: Path, path: str) -> Path | None:
    parts = path.split("/")
    if not all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) for part in parts):
        return None
    root = (plugin_dir / "ui").resolve()
    candidate = root.joinpath(*parts).resolve()
    if root.is_relative_to(plugin_dir.resolve()) and candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return None


@dataclass
class PluginView:
    id: str = field(default_factory=lambda: secrets.token_hex(32))
    token: str = field(default_factory=lambda: secrets.token_hex(32))
    plugin_id: str = PLUGIN_ID
    config: dict | None = None
    report: dict | None = None


class Theme(BaseModel):
    theme: str = Field(pattern=r"^(light|dark)$")
    tokens: dict[str, str]


class ChildReport(BaseModel):
    checks: dict[str, bool]
    commandBlocked: bool
    commandDetail: str | None = None


class MediaRequest(BaseModel):
    asset_id: str


class Lab:
    def __init__(
        self, plugin_dir: Path, session_id: str, session_token: str,
        bridge_url: str | None, bridge_token: str | None,
    ):
        self.plugin_dir = plugin_dir
        self.session_id = session_id
        self.session_token = session_token
        self.bridge_url = urlsplit(bridge_url) if bridge_url else None
        if self.bridge_url and (
            self.bridge_url.scheme != "http"
            or self.bridge_url.hostname != "127.0.0.1"
            or self.bridge_url.port is None
            or self.bridge_url.username is not None
            or self.bridge_url.query
            or self.bridge_url.fragment
        ):
            raise ValueError("Internal Host Bridge URL must be loopback HTTP")
        self.bridge_token = bridge_token
        self.signing_key = secrets.token_bytes(32)
        self.manifest = read_manifest(plugin_dir)
        self.generation = 1
        self.view: PluginView | None = None
        self.wav = make_wav()
        self.hls_segments = make_hls_segments()
        self.sequence = 0
        self.events: asyncio.Queue[dict] = asyncio.Queue(maxsize=256)
        self.tasks: set[asyncio.Task] = set()

    def authorize(self, request: Request, plugin_id: str | None = None) -> None:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Bearer token required", {"WWW-Authenticate": "Bearer"})
        if hmac.compare_digest(token.encode(), self.session_token.encode()):
            origin = request.headers.get("origin")
            if origin is None or origin in HOST_ORIGINS:
                return
            raise HTTPException(403, "Host token requires a desktop origin")
        if (
            self.view is not None and plugin_id == self.view.plugin_id
            and hmac.compare_digest(token.encode(), self.view.token.encode())
        ):
            return
        raise HTTPException(403, "Token is invalid for this endpoint")

    def require_view(self, view_id: str) -> PluginView:
        if self.view is None or not hmac.compare_digest(view_id.encode(), self.view.id.encode()):
            raise HTTPException(403, "Plugin view has expired")
        return self.view

    def signed_path(self, path: str, expires: int) -> str:
        sig = hmac.new(self.signing_key, f"{path}:{expires}".encode(), sha256).hexdigest()
        return f"{path}?exp={expires}&sig={sig}"

    def verify_media(self, request: Request, *, allow_host: bool = False) -> int | None:
        # An opaque plugin frame can reach control-plane error responses, but
        # only the trusted desktop or a native player may access the media plane.
        origin = request.headers.get("origin")
        if origin is not None and origin not in HOST_ORIGINS:
            raise HTTPException(403, "Origin cannot access media")
        if allow_host and request.headers.get("authorization"):
            try:
                self.authorize(request)
                return None
            except HTTPException:
                pass
        expires = request.query_params.get("exp", "")
        signature = request.query_params.get("sig", "")
        if re.fullmatch(r"[0-9]{1,12}", expires) and re.fullmatch(r"[a-f0-9]{64}", signature):
            expiration = int(expires)
            expected = self.signed_path(request.url.path, expiration).rsplit("=", 1)[1]
            if expiration >= int(time.time()) and hmac.compare_digest(expected, signature):
                return expiration
        raise HTTPException(403, "Invalid or expired media URL")

    async def emit(
        self, source: str, kind: str, generation: int, payload: dict, task_id: str | None = None,
    ) -> None:
        if not self.bridge_url or not self.bridge_token:
            return
        self.sequence += 1
        await self.events.put({
            "schema_version": 1,
            "session_id": self.session_id,
            "sequence": self.sequence,
            "source": source,
            "runtime_generation": generation,
            "type": kind,
            "task_id": task_id,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "payload": payload,
        })

    def _post_event(self, envelope: dict) -> None:
        endpoint = self.bridge_url
        if not endpoint or not self.bridge_token:
            return
        try:
            with closing(HTTPConnection(endpoint.hostname, endpoint.port, timeout=0.5)) as connection:
                connection.request("POST", endpoint.path or "/", json.dumps(envelope).encode(), {
                    "Content-Type": "application/json",
                    "X-FC-Host-Bridge-Token": self.bridge_token,
                })
                with connection.getresponse():
                    pass
        except (HTTPClientError, OSError):
            # The demo task also runs with an absent or shutting-down bridge.
            pass

    async def dispatch_events(self) -> None:
        while True:
            envelope = await self.events.get()
            await asyncio.to_thread(self._post_event, envelope)

    async def run_demo(self, task_id: str, generation: int) -> None:
        for progress in range(0, 101, 25):
            if progress:
                await asyncio.sleep(0.375)
            await self.emit("task_manager", "task.progress", generation, {"progress": progress}, task_id)
        await self.emit("task_manager", "task.completed", generation, {"progress": 100}, task_id)


def range_response(request: Request, data: bytes, content_type: str) -> Response:
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    value = request.headers.get("range")
    if value is None:
        return Response(data, media_type=content_type, headers=headers)
    size = len(data)
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value.strip(), flags=re.ASCII)
    if match and any(match.groups()):
        left, right = match.groups()
        start = int(left) if left else max(0, size - int(right))
        end = min(size - 1, int(right)) if left and right else size - 1
        if 0 <= start <= end:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            return Response(data[start:end + 1], 206, headers, content_type)
    headers["Content-Range"] = f"bytes */{size}"
    return Response(status_code=416, headers=headers)


def create_app(lab: Lab) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        dispatcher = asyncio.create_task(lab.dispatch_events())
        try:
            yield
        finally:
            unfinished = [dispatcher, *lab.tasks]
            for task in unfinished:
                task.cancel()
            await asyncio.gather(*unfinished, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def check_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        path = request.url.path
        local_origin = str(request.base_url).rstrip("/")
        trusted = origin in HOST_ORIGINS
        # Allow opaque iframe origins on the auth probes so the plugin observes
        # actual HTTP 403s. Origin never grants any bearer-token scope.
        plugin_access = (origin in {"null", local_origin} and (
            path.startswith(f"{PLUGIN_UI}/") or path.startswith("/api/v1/plugins/")
            or path == "/api/v1/host/secret-check"
            or (origin == local_origin and path == CHILD_BRIDGE)
        ))
        if origin is not None and not (trusted or plugin_access):
            return Response(status_code=403)
        if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
            method = request.headers["access-control-request-method"].upper()
            headers = request.headers.get("access-control-request-headers", "")
            if method not in {"GET", "POST", "PUT", "DELETE"} or any(
                item.strip().lower() not in {"authorization", "content-type", "range"}
                for item in headers.split(",") if item.strip()
            ):
                return Response(status_code=403)
            response = Response(status_code=204, headers={
                "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, Range",
            })
        else:
            response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        if origin is not None:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Expose-Headers"] = "Accept-Ranges, Content-Range, Content-Length"
            response.headers.add_vary_header("Origin")
        return response

    @app.get("/api/v1/health")
    async def health(request: Request):
        lab.authorize(request)
        return {"ok": True, "session_id": lab.session_id, "runtime_generation": lab.generation}

    @app.get("/api/v1/host/secret-check")
    async def secret_check(request: Request):
        lab.authorize(request)
        return {"ok": True, "scope": "host_only"}

    @app.get("/api/v1/host/bootstrap")
    async def bootstrap(request: Request):
        lab.authorize(request)
        lab.view = PluginView()
        path = lab.manifest["ui"]["page"]["entry"].removeprefix("ui/")
        return {
            "manifest": lab.manifest,
            "runtime_generation": lab.generation,
            "plugin_ui_url": str(request.url_for("plugin_ui", path=path)),
            "scoped_plugin_token": lab.view.token,
            "view_id": lab.view.id,
        }

    @app.post(f"{HOST_PLUGIN}/reload")
    async def reload_plugin(request: Request):
        lab.authorize(request)
        try:
            manifest = read_manifest(lab.plugin_dir)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(409, f"Plugin manifest could not be loaded: {error}") from error
        lab.manifest = manifest
        lab.generation += 1
        lab.view = None
        generation = lab.generation
        await lab.emit("plugin_runtime", "runtime.reloaded", generation, {
            "plugin_id": PLUGIN_ID, "version": manifest["version"],
        })
        return {"runtime_generation": generation}

    @app.put(f"{HOST_PLUGIN}/views/{{view_id}}")
    async def configure_view(view_id: str, theme: Theme, request: Request):
        lab.authorize(request)
        lab.require_view(view_id).config = theme.model_dump()
        return {"ok": True}

    @app.get(f"{HOST_PLUGIN}/views/{{view_id}}")
    async def get_view_report(view_id: str, request: Request):
        lab.authorize(request)
        return {"report": lab.require_view(view_id).report}

    @app.delete(f"{HOST_PLUGIN}/views/{{view_id}}", status_code=204)
    async def unmount_view(view_id: str, request: Request):
        lab.authorize(request)
        lab.require_view(view_id)
        lab.view = None

    def child_view(request: Request) -> PluginView:
        scheme, _, ticket = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise HTTPException(403, "Child view requires a bearer ticket")
        return lab.require_view(ticket)

    @app.get(CHILD_BRIDGE)
    async def child_config(request: Request):
        view = child_view(request)
        if view.config is None:
            raise HTTPException(403, "Child view is not configured")
        return {**view.config, "scopedToken": view.token}

    @app.post(CHILD_BRIDGE)
    async def child_report(report: ChildReport, request: Request):
        view = child_view(request)
        if view.config is None:
            raise HTTPException(403, "Child view is not configured")
        view.report = report.model_dump(exclude_none=True)
        return {"ok": True}

    @app.get("/api/v1/plugins/{plugin_id}/ping")
    async def ping(plugin_id: str, request: Request):
        lab.authorize(request, plugin_id)
        if plugin_id != PLUGIN_ID:
            raise HTTPException(404)
        return {"ok": True, "plugin_id": plugin_id, "runtime_generation": lab.generation}

    @app.post("/api/v1/plugins/{plugin_id}/tasks/demo")
    async def start_task(plugin_id: str, request: Request):
        lab.authorize(request, plugin_id)
        if plugin_id != PLUGIN_ID:
            raise HTTPException(404)
        if len(lab.tasks) >= MAX_DEMO_TASKS:
            raise HTTPException(429, "Too many demo tasks are running")
        task_id = str(uuid4())
        task = asyncio.create_task(lab.run_demo(task_id, lab.generation))
        lab.tasks.add(task)
        task.add_done_callback(lab.tasks.discard)
        return {"task_id": task_id}

    @app.get("/api/v1/plugins/{plugin_id}/secret")
    async def other_secret(plugin_id: str, request: Request):
        lab.authorize(request, plugin_id)
        if plugin_id != "other":
            raise HTTPException(404)
        return {"scope": "other"}

    @app.get(f"{PLUGIN_UI}/{{path:path}}")
    async def plugin_ui(path: str, request: Request):
        file = _ui_file(lab.plugin_dir, path)
        if file is None:
            raise HTTPException(404)
        local_origin = str(request.base_url).rstrip("/")
        return FileResponse(file, headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src {local_origin}; style-src {local_origin} 'unsafe-inline'; "
                f"connect-src {local_origin}; frame-ancestors {' '.join(sorted(HOST_ORIGINS))}; "
                "base-uri 'none'; form-action 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        })

    @app.post("/api/v1/host/media-token")
    async def media_token(media: MediaRequest, request: Request):
        lab.authorize(request)
        if media.asset_id == "demo-wav":
            path = "/api/v1/media/stream/demo-wav"
            metadata = {"content_type": "audio/wav", "size": len(lab.wav), "duration": 3}
        elif media.asset_id == "demo-hls":
            path = "/api/v1/media/hls/demo-hls/index.m3u8"
            metadata = {"content_type": HLS_CONTENT_TYPE, "duration": HLS_DURATION * HLS_SEGMENT_COUNT}
        else:
            raise HTTPException(404, "Unknown asset")
        expires = int(time.time()) + MEDIA_TTL
        base = str(request.base_url).rstrip("/")
        return {
            "asset_id": media.asset_id, "url": base + lab.signed_path(path, expires),
            "expires_at": expires, **metadata,
        }

    @app.get("/api/v1/media/stream/{asset_id}")
    async def stream(asset_id: str, request: Request):
        lab.verify_media(request)
        if asset_id != "demo-wav":
            raise HTTPException(404, "Unknown asset")
        return range_response(request, lab.wav, "audio/wav")

    @app.get("/api/v1/media/hls/{asset_id}/index.m3u8")
    async def playlist(asset_id: str, request: Request):
        expires = lab.verify_media(request, allow_host=True)
        if asset_id != "demo-hls":
            raise HTTPException(404, "Unknown asset")
        lines = [
            "#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2",
            "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
        ]
        for index in range(HLS_SEGMENT_COUNT):
            name = f"seg-{index}.ts"
            if expires is not None:
                name = lab.signed_path(f"/api/v1/media/hls/{asset_id}/{name}", expires)
            lines.extend((f"#EXTINF:{HLS_DURATION:.3f},", name))
        lines.extend(("#EXT-X-ENDLIST", ""))
        return Response("\n".join(lines), media_type=HLS_CONTENT_TYPE)

    @app.get("/api/v1/media/hls/{asset_id}/seg-{index}.ts")
    async def segment(asset_id: str, index: int, request: Request):
        lab.verify_media(request, allow_host=True)
        if asset_id != "demo-hls" or not 0 <= index < len(lab.hls_segments):
            raise HTTPException(404, "Unknown segment")
        return range_response(request, lab.hls_segments[index], "video/mp2t")

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    return app


def write_handshake(path: Path, port: int, session_id: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump({"port": port, "pid": os.getpid(), "session_id": session_id}, file)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handshake-file", type=Path)
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1"])
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--plugin-dir", type=Path, default=DEFAULT_PLUGIN_DIR)
    args = parser.parse_args()
    session_token = os.environ.get("FC_SESSION_TOKEN")
    if not session_token:
        parser.error("FC_SESSION_TOKEN is required")
    session_id = str(uuid4())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # Do not enable address reuse on Windows. The bound listener is handed
        # to Uvicorn itself, so no other process can acquire the port in between.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((args.host, args.port))
        sock.listen(socket.SOMAXCONN)
        lab = Lab(
            args.plugin_dir, session_id, session_token,
            os.environ.get("FC_HOST_BRIDGE_URL"), os.environ.get("FC_HOST_BRIDGE_TOKEN"),
        )
        server = uvicorn.Server(uvicorn.Config(
            create_app(lab), host=args.host, port=sock.getsockname()[1],
            access_log=False, proxy_headers=False,
        ))
        if args.handshake_file:
            write_handshake(args.handshake_file, sock.getsockname()[1], session_id)
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()
