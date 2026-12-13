"""Production loopback sidecar for the desktop host."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import queue
import re
import sys
import tempfile
import threading
import time
from contextlib import AsyncExitStack, closing
from dataclasses import asdict
from datetime import datetime, timezone
from functools import cached_property
from http.client import HTTPConnection, HTTPException as HTTPClientError
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .core.config import AppConfig
from .core.tasks import TaskProgressReporter

if TYPE_CHECKING:
    from .desktop_plugin_ui import DesktopPluginUi
    from .web.reloadable import ReloadableApplication


HOST_ORIGINS = frozenset({
    "http://tauri.localhost", "tauri://localhost", "https://tauri.localhost",
    "http://localhost:5173", "http://127.0.0.1:5173",
})
_LOOPBACK_HOST = "127.0.0.1"
_HOST_HEADER = re.compile(r"127\.0\.0\.1(?::[0-9]{1,5})?")
# Recognize the media routes at the boundary before loading their handlers.
_MEDIA_SIGN_PATH = "/api/v1/media/sign"
_MEDIA_STREAM_PREFIX = "/api/v1/media/stream/"
logger = logging.getLogger(__name__)


class _MediaRoot:
    """Provide the path that was resolved when the sidecar started."""

    def __init__(self, path: Path) -> None:
        self._resolved = path.resolve()

    def resolve(self) -> Path:
        return self._resolved


class HostBridgePublisher:
    """Best-effort, ordered delivery to the host outside the ASGI loop."""

    def __init__(self, session_id: str, url: str | None, token: str | None) -> None:
        self._session_id = session_id
        self._endpoint = self._parse_url(url) if url else None
        self._token = token or ""
        self._queue: queue.Queue[dict[str, object] | None] = queue.Queue(maxsize=512)
        self._lock = threading.Lock()
        self._sequence = 0
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def _parse_url(url: str) -> tuple[int, str]:
        error = "FC_HOST_BRIDGE_URL must use http://127.0.0.1:<port>/<path>"
        if any(character.isspace() or ord(character) < 32 for character in url) or "#" in url:
            raise ValueError(error)
        endpoint = urlsplit(url)
        if (
            endpoint.scheme != "http"
            or not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", endpoint.netloc)
            or not endpoint.path.startswith("/")
        ):
            raise ValueError(error)
        try:
            port = endpoint.port
        except ValueError as exc:
            raise ValueError(error) from exc
        if not port:
            raise ValueError(error)
        target = endpoint.path
        if endpoint.query:
            target += "?" + endpoint.query
        return port, target

    def start(self) -> None:
        with self._lock:
            if self._endpoint is None or self._thread is not None or self._stopping.is_set():
                return
            self._thread = threading.Thread(target=self._run, name="fc-host-bridge", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            if thread is None or self._stopping.is_set():
                return
            self._stopping.set()
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass  # The worker will see the stop flag after its current POST.
        thread.join(timeout=2)

    def publish(self, source: str, generation: int, event: dict[str, object]) -> None:
        with self._lock:
            if self._thread is None or self._stopping.is_set():
                return
            self._sequence += 1
            envelope = {
                "schema_version": 1,
                "session_id": self._session_id,
                "sequence": self._sequence,
                "source": source,
                "runtime_generation": generation,
                "type": event["type"],
                "task_id": event["task_id"],
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "payload": event["payload"],
            }
            try:
                self._queue.put_nowait(envelope)
            except queue.Full:
                pass  # A slow host cannot backpressure task workers or the ASGI loop.

    def _run(self) -> None:
        assert self._endpoint is not None
        port, target = self._endpoint
        while not self._stopping.is_set():
            envelope = self._queue.get()
            if envelope is None or self._stopping.is_set():
                break
            try:
                body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
                with closing(HTTPConnection(_LOOPBACK_HOST, port, timeout=0.8)) as connection:
                    connection.request("POST", target, body, {
                        "Content-Type": "application/json",
                        "X-FC-Host-Bridge-Token": self._token,
                    })
                    with connection.getresponse():
                        pass
            except (HTTPClientError, OSError, ValueError, TypeError) as exc:
                logger.debug("Desktop host bridge delivery failed (%s)", type(exc).__name__)


class _DesktopBoundary:
    def __init__(
        self,
        app: ASGIApp,
        reloadable: ReloadableApplication,
        publisher: HostBridgePublisher,
        session_token: str,
        plugin_ui: DesktopPluginUi,
        config: AppConfig | None,
    ) -> None:
        from .desktop_plugin_ui import ASSET_PREFIX, BRIDGE_PREFIX

        self._app = app
        self._reloadable = reloadable
        self._publisher = publisher
        self._session_token = session_token.encode("utf-8")
        self._plugin_ui = plugin_ui
        # Pin the roots at startup, as before, even though the media routes
        # are built on first use. A later link change must not move a root.
        self._media_roots = SimpleNamespace(
            downloads_dir=_MediaRoot(config.downloads_dir),
            outputs_dir=_MediaRoot(config.outputs_dir),
            cache_dir=_MediaRoot(config.cache_dir),
        ) if config is not None else None
        self._asset_prefix = ASSET_PREFIX
        self._bridge_prefix = BRIDGE_PREFIX
        self._cors = CORSMiddleware(
            self._authorized,
            allow_origins=sorted(HOST_ORIGINS),
            allow_methods=["GET", "HEAD", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Range"],
            expose_headers=["Accept-Ranges", "Content-Range", "Content-Disposition"],
        )

    @cached_property
    def _media_app(self) -> ASGIApp:
        from .desktop_media import DesktopMediaRouter

        media = DesktopMediaRouter(self._media_roots)
        media.stream_app.include_router(media.router)
        return media.stream_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(scope, receive, send)
            return

        async def send_no_store(message):
            if message["type"] in {"http.response.start", "websocket.http.response.start"}:
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        if len(hosts) != 1 or not _HOST_HEADER.fullmatch(hosts[0]):
            await self._reject(scope, receive, send_no_store, 400, "Invalid Host header")
            return
        origins = headers.getlist("origin")
        local_origin = f"http://{hosts[0]}"
        if origins and (len(origins) != 1 or (origins[0] != local_origin and origins[0] not in HOST_ORIGINS)):
            await self._reject(scope, receive, send_no_store, 403, "Untrusted origin")
            return
        await self._cors(scope, receive, send_no_store)

    async def _authorized(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        values = headers.getlist("authorization")
        path = scope["path"]
        is_http = scope["type"] == "http"
        if is_http and scope["method"] in {"GET", "HEAD"} and path.startswith(_MEDIA_STREAM_PREFIX):
            await self._media_app(scope, receive, send)
            return
        is_asset = is_http and scope["method"] in {"GET", "HEAD"} and path.startswith(self._asset_prefix)
        is_media_sign = is_http and scope["method"] == "POST" and path == _MEDIA_SIGN_PATH
        if not values and is_asset:
            await self._plugin_ui.child_app(scope, receive, send)
            return
        if not values:
            await self._reject(scope, receive, send, 401, "Bearer token required")
            return
        scheme, _, token = values[0].partition(" ")
        if len(values) == 1 and scheme.lower() == "bearer" and token:
            if is_http and scope["method"] == "GET" and path.startswith(self._bridge_prefix):
                await self._plugin_ui.child_app(scope, receive, send)
                return
            origin = headers.get("origin")
            host_origin = origin is None or (origin in HOST_ORIGINS and origin != f"http://{headers['host']}")
            if host_origin and hmac.compare_digest(token.encode("utf-8"), self._session_token):
                if is_media_sign:
                    await self._media_app(scope, receive, send)
                    return
                target = self._plugin_ui.child_app if is_asset else self._app
                await target(scope, receive, send)
                return
            if is_media_sign:
                plugin_id = self._plugin_ui.scoped_plugin_id(token)
                if plugin_id is not None:
                    await self._sign_plugin_media(scope, receive, send, token, plugin_id)
                    return
            if await self._plugin_ui.serve_scoped_api(scope, receive, send, token):
                return
        await self._reject(scope, receive, send, 403, "Invalid bearer token")

    async def _sign_plugin_media(
        self, scope: Scope, receive: Receive, send: Send, token: str, plugin_id: str,
    ) -> None:
        from .desktop_api import _generation_state
        from .desktop_plugin_ui import _discover

        try:
            async with _generation_state(self._reloadable) as state:
                if self._plugin_ui.scoped_plugin_id(token) != plugin_id:
                    raise HTTPException(403, "Invalid bearer token")
                ui = _discover(state).get(plugin_id)
                capabilities = ui.spec.get("page", {}).get("media_capabilities", ()) if ui else ()
                scoped = {**scope, "state": {
                    **scope.get("state", {}),
                    "desktop_scoped_plugin_id": plugin_id,
                    "desktop_media_capabilities": frozenset(capabilities),
                }}
                await self._media_app(scoped, receive, send)
        except HTTPException as exc:
            await self._reject(scope, receive, send, exc.status_code, exc.detail)

    @staticmethod
    async def _reject(
        scope: Scope, receive: Receive, send: Send, status: int, detail: str,
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        await JSONResponse({"detail": detail}, status_code=status, headers=headers)(
            scope, receive, send,
        )

    async def _lifespan(self, scope: Scope, receive: Receive, send: Send) -> None:
        def publish_task(event: dict[str, object]) -> None:
            self._publisher.publish("task_manager", self._reloadable.runtime_generation, event)

        async with AsyncExitStack() as cleanup:
            self._publisher.start()
            cleanup.push_async_callback(asyncio.to_thread, self._publisher.stop)
            cleanup.callback(self._reloadable.shared_task_manager.add_listener(publish_task))

            async def send_lifespan(message):
                if message["type"] in {
                    "lifespan.startup.failed", "lifespan.shutdown.complete", "lifespan.shutdown.failed",
                }:
                    await cleanup.aclose()
                await send(message)

            await self._reloadable(scope, receive, send_lifespan)


class _DemoTaskOptions(BaseModel):
    title: str = "Desktop diagnostics demo task"
    steps: int = Field(default=5, ge=1, le=20)
    step_delay_ms: int = Field(default=350, ge=10, le=2000)
    should_fail: bool = False
    notify: bool = True


def _installer_info(config: AppConfig) -> dict[str, object]:
    try:
        from .plugins.installer import describe_installer
    except ImportError:
        uv_path = os.getenv("FC_UV_BIN") or None
        mode = os.getenv("FC_INSTALLER_MODE") or ("uv" if uv_path else "pip")
        return {"installer_mode": mode, "uv_path": uv_path}

    installer = describe_installer(config)
    return {
        "installer_mode": installer.get("installer_mode", installer.get("mode", "pip")),
        "uv_path": installer.get("uv_path"),
    }


def _scheduler_activities(services) -> list[dict[str, str]]:
    activities = []
    for service_key, kind, status, label in (
        ("auto_selection", "course_selection", "attempting", "正在提交选课"),
        ("lab_waitlist", "lab_selection", "submitting", "正在提交实验候补"),
    ):
        try:
            service = services.get(service_key)
            list_jobs = getattr(service, "list_jobs", None)
            if list_jobs is None:
                continue
            for job in list_jobs():
                if isinstance(job, dict) and job.get("status") == status and job.get("id"):
                    activities.append({
                        "id": f"{kind}:{job['id']}", "kind": kind, "status": "running", "label": label,
                    })
        except KeyError:
            continue
        except Exception:
            logger.warning("Could not read desktop background activities from %s", service_key, exc_info=True)
    return activities


def create_desktop_runtime_app(
    config: AppConfig | None = None,
    *,
    session_token: str,
    session_id: str | None = None,
    host_bridge_url: str | None = None,
    host_bridge_token: str | None = None,
) -> ASGIApp:
    from platform import python_version

    from .desktop_api import DesktopTaskManager, _active_migration, build_desktop_api_router
    from .desktop_plugin_ui import DesktopPluginUi
    from .web.reloadable import create_reloadable_app

    if not session_token:
        raise ValueError("FC_SESSION_TOKEN is required")
    app_config = config if config is not None else AppConfig.from_env()
    session_id = session_id or str(uuid4())
    started_at = time.monotonic()
    publisher = HostBridgePublisher(session_id, host_bridge_url, host_bridge_token)
    tasks = DesktopTaskManager()
    rollback_active = asyncio.Event()

    def on_reloaded(generation: int, last_error: str) -> None:
        plugin_ui.invalidate(generation)
        publisher.publish("plugin_runtime", generation, {
            "type": "runtime.reloaded",
            "task_id": None,
            "payload": {"last_error": last_error},
        })

    reloadable = create_reloadable_app(
        app_config, headless=True, shared_task_manager=tasks, on_reloaded=on_reloaded,
    )
    desktop_api = build_desktop_api_router(reloadable, rollback_active=rollback_active)
    plugin_ui = DesktopPluginUi(reloadable, desktop_api, publish=publisher.publish)
    app = FastAPI(title="FuckClassroom Desktop", docs_url=None, redoc_url=None, openapi_url=None)
    runtime_identity = {
        "app_version": __version__,
        "python_version": python_version(),
        "python_executable": sys.executable,
        "paths": {
            attribute: str(getattr(app_config, attribute))
            for attribute in ("data_dir", "plugins_dir", "models_dir", "logs_dir", "uv_cache_dir")
        },
    }

    @app.get("/api/v1/health")
    async def health():
        return {
            "ok": True,
            "session_id": session_id,
            "runtime_generation": reloadable.runtime_generation,
            "pid": os.getpid(),
            "uptime_seconds": time.monotonic() - started_at,
            "mode": "desktop",
        }

    @app.get("/api/v1/runtime/info")
    async def runtime_info():
        runtime = reloadable.runtime_summary()
        return JSONResponse({
            **runtime_identity,
            **_installer_info(app_config),
            "runtime_generation": runtime["runtime_generation"],
            "reloading": runtime["reloading"],
            "last_reload_error": runtime["last_error"],
            "plugins_summary": runtime["plugins_summary"],
            "tasks_summary": {
                status: tasks.count_by_status(status)
                for status in ("running", "succeeded", "failed", "cancelled")
            },
        })

    @app.get("/api/v1/tasks")
    async def list_tasks():
        generation = reloadable._current
        runtime = getattr(generation.app.state, "plugin_runtime", None) if generation is not None else None
        services = getattr(runtime, "services", None)
        activities = await asyncio.to_thread(_scheduler_activities, services) if services is not None else []
        migration = _active_migration(tasks.named_tasks)
        if migration is not None:
            activities.append({
                "id": migration["id"], "kind": "migration", "status": "running", "label": migration["title"],
            })
        if rollback_active.is_set():
            activities.append({
                "id": "migration-rollback", "kind": "migration_rollback",
                "status": "running", "label": "正在回滚桌面数据",
            })
        return JSONResponse({
            "tasks": [asdict(state) for state in tasks.list_for_overview()],
            "background_activities": activities,
        })

    @app.get("/api/v1/tasks/{task_id}")
    async def get_task(task_id: str):
        snapshot = tasks.as_dict(task_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return JSONResponse({"task": snapshot})

    @app.post("/api/v1/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str):
        try:
            task = tasks.cancel(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task not found") from exc
        return {"ok": True, "task": task}

    @app.post("/api/v1/runtime/reload")
    async def reload_runtime():
        await reloadable.request_reload()
        return {"ok": True, "runtime_generation": reloadable.runtime_generation, "reloading": True}

    @app.post("/api/v1/diagnostics/demo-task")
    async def start_demo_task(options: _DemoTaskOptions | None = None):
        settings = options if options is not None else _DemoTaskOptions()

        def worker(reporter: TaskProgressReporter) -> None:
            for step in range(1, settings.steps + 1):
                reporter.raise_if_cancelled()
                reporter(step * 100 // settings.steps, f"Step {step} of {settings.steps}")
                reporter.detail(100, f"Step {step} progress")
                reporter.log(f"Finished demo step {step}")
                time.sleep(settings.step_delay_ms / 1000)
            reporter.raise_if_cancelled()
            if settings.should_fail:
                raise RuntimeError("Demo task failed")

        state = tasks.start(settings.title, worker, notify_on_complete=settings.notify)
        return {"ok": True, "task": asdict(state)}

    app.include_router(desktop_api)
    app.include_router(plugin_ui.host_router)
    app.mount("/", reloadable)
    return _DesktopBoundary(app, reloadable, publisher, session_token, plugin_ui, app_config)


def _write_handshake(path: Path, port: int, session_id: str) -> None:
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
    import argparse
    import socket

    import uvicorn

    from .core.logging_setup import build_uvicorn_log_config, configure_startup_logging

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handshake-file", type=Path, required=True)
    parser.add_argument("--host", default=_LOOPBACK_HOST, choices=[_LOOPBACK_HOST])
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    session_token = os.getenv("FC_SESSION_TOKEN")
    if not session_token:
        parser.error("FC_SESSION_TOKEN is required")

    config = AppConfig.from_env()
    uvicorn_options = {}
    try:
        log_path = configure_startup_logging(config.logs_dir)
        uvicorn_options["log_config"] = build_uvicorn_log_config(log_path)
    except OSError:
        logger.warning("Desktop startup logging is unavailable", exc_info=True)

    session_id = str(uuid4())
    try:
        app = create_desktop_runtime_app(
            config,
            session_token=session_token,
            session_id=session_id,
            host_bridge_url=os.getenv("FC_HOST_BRIDGE_URL"),
            host_bridge_token=os.getenv("FC_HOST_BRIDGE_TOKEN"),
        )
    except ValueError as exc:
        parser.error(str(exc))

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((args.host, args.port))
        sock.listen(socket.SOMAXCONN)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host=args.host, port=port, access_log=False, proxy_headers=False,
            lifespan="on", **uvicorn_options,
        ))
        _write_handshake(args.handshake_file, port, session_id)
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()
