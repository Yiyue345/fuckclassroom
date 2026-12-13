"""Dual-mode CLI transport: stdlib in-process ASGI and loopback HTTP daemon."""

from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException as HTTPClientError
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
from typing import Any, Iterable, Mapping
from urllib.parse import urlencode, urlsplit

from ..core.config import AppConfig
from .protocol import CliError, ExitCode, classify_http_error, extract_plugin_id


DAEMON_STATE_FILENAME = "cli_daemon.json"
_LOOPBACK_HOST = "127.0.0.1"


@dataclass(frozen=True, slots=True)
class CliRuntimeOptions:
    mode: str = "auto"  # auto | embedded | daemon
    server: str | None = None
    token: str | None = None
    data_dir: Path | None = None
    plugins_dir: Path | None = None
    models_dir: Path | None = None
    logs_dir: Path | None = None
    plugins: tuple[str, ...] | None = None
    timeout: float = 60.0


@dataclass(frozen=True, slots=True)
class ApiResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        if not self.body:
            return None
        return json.loads(self.body.decode("utf-8"))

    def detail(self) -> str:
        if not self.body:
            return f"HTTP {self.status}"
        try:
            payload = self.json()
        except (ValueError, UnicodeDecodeError):
            text = self.text().strip()
            return text[:400] if text else f"HTTP {self.status}"
        if isinstance(payload, dict):
            for key in ("detail", "message", "error"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return f"HTTP {self.status}"


def build_app_config(options: CliRuntimeOptions) -> AppConfig:
    base = AppConfig.from_env()
    return AppConfig(
        site_url=base.site_url,
        data_dir=options.data_dir if options.data_dir is not None else base.data_dir,
        auth_dir_name=base.auth_dir_name,
        login_timeout_seconds=base.login_timeout_seconds,
        browser_headless=base.browser_headless,
        plugins_dir_override=(
            options.plugins_dir if options.plugins_dir is not None else base.plugins_dir_override
        ),
        models_dir_override=(
            options.models_dir if options.models_dir is not None else base.models_dir_override
        ),
        logs_dir_override=(
            options.logs_dir if options.logs_dir is not None else base.logs_dir_override
        ),
        uv_cache_dir_override=base.uv_cache_dir_override,
    )


def parse_loopback_server(url: str) -> tuple[str, int]:
    endpoint = urlsplit((url or "").strip())
    if (
        endpoint.scheme != "http"
        or endpoint.hostname != _LOOPBACK_HOST
        or endpoint.port is None
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.query
        or endpoint.fragment
        or endpoint.path not in ("", "/")
    ):
        raise CliError(
            "只允许连接本地回环地址 http://127.0.0.1:<port>",
            code="invalid_server_url",
            exit_code=ExitCode.INVALID_USAGE,
        )
    if not 1 <= endpoint.port <= 65535:
        raise CliError(
            "服务端口必须在 1 到 65535 之间",
            code="invalid_server_port",
            exit_code=ExitCode.INVALID_USAGE,
        )
    return _LOOPBACK_HOST, endpoint.port


def is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # Access denied (5) means the process exists under another token.
            return ctypes.get_last_error() == 5 or kernel32.GetLastError() == 5
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class DaemonStateStore:
    """Atomic persistence and liveness probing for <data_dir>/cli_daemon.json."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / DAEMON_STATE_FILENAME

    def load(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        if not isinstance(payload.get("port"), int) or not isinstance(payload.get("token"), str):
            return None
        return payload

    def save(self, payload: Mapping[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=self.data_dir, prefix=".cli_daemon.", suffix=".tmp", delete=False
            ) as stream:
                temp_path = Path(stream.name)
                json.dump(dict(payload), stream, ensure_ascii=False, indent=2)
            if os.name != "nt":
                try:
                    os.chmod(temp_path, 0o600)
                except OSError:
                    pass
            temp_path.replace(self.path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def probe(self, *, timeout: float = 2.0) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Return (state, health_payload) if the daemon is alive and responsive."""
        state = self.load()
        if state is None:
            return None, None
        pid = state.get("pid")
        if isinstance(pid, int) and not is_pid_alive(pid):
            return state, None
        port = state.get("port")
        token = state.get("token")
        if not isinstance(port, int) or not isinstance(token, str) or not token:
            return state, None
        try:
            with LoopbackHttpTransport(_LOOPBACK_HOST, port, token, default_timeout=timeout) as client:
                response = client.request("GET", "/api/v1/health", timeout=timeout)
            if response.status == 200:
                health = response.json()
                if isinstance(health, dict) and health.get("ok") is True:
                    return state, health
        except (CliError, ValueError, OSError):
            pass
        return state, None


class CliTransport:
    """Common request interface implemented by embedded and loopback transports."""

    mode: str = "embedded"

    def __enter__(self) -> "CliTransport":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        return None

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        json_body: Any = None,
        form_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        raise NotImplementedError


def _encode_query(query: Mapping[str, Any] | None) -> str:
    if not query:
        return ""
    pairs: list[tuple[str, str]] = []
    for key, value in query.items():
        if value is None:
            continue
        if isinstance(value, bool):
            pairs.append((str(key), "true" if value else "false"))
        elif isinstance(value, (list, tuple)):
            for item in value:
                if item is not None:
                    pairs.append((str(key), str(item)))
        else:
            pairs.append((str(key), str(value)))
    return urlencode(pairs)


def _encode_body(
    json_body: Any,
    form_body: Mapping[str, Any] | None,
) -> tuple[bytes, str | None]:
    if json_body is not None and form_body is not None:
        raise ValueError("json_body and form_body are mutually exclusive")
    if json_body is not None:
        return json.dumps(json_body, ensure_ascii=False).encode("utf-8"), "application/json"
    if form_body is not None:
        encoded = urlencode(
            {str(k): "" if v is None else str(v) for k, v in form_body.items()}
        ).encode("utf-8")
        return encoded, "application/x-www-form-urlencoded"
    return b"", None


class LoopbackHttpTransport(CliTransport):
    """Loopback-only stdlib HTTP transport with Bearer authentication."""

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        *,
        default_timeout: float = 60.0,
        mode: str = "daemon",
    ) -> None:
        if host != _LOOPBACK_HOST:
            raise CliError(
                "LoopbackHttpTransport 仅允许连接 127.0.0.1",
                code="invalid_server_url",
                exit_code=ExitCode.INVALID_USAGE,
            )
        if not 1 <= int(port) <= 65535:
            raise CliError(
                "服务端口无效",
                code="invalid_server_port",
                exit_code=ExitCode.INVALID_USAGE,
            )
        if not token:
            raise CliError(
                "缺少认证令牌（--token 或 FC_SESSION_TOKEN）",
                code="missing_token",
                exit_code=ExitCode.AUTH_ERROR,
            )
        self.host = host
        self.port = int(port)
        self.token = token
        self.default_timeout = default_timeout
        self.mode = mode

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        json_body: Any = None,
        form_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        target = path if path.startswith("/") else "/" + path
        qs = _encode_query(query)
        if qs:
            separator = "&" if "?" in target else "?"
            target = f"{target}{separator}{qs}"

        body, content_type = _encode_body(json_body, form_body)
        req_headers = {
            "Host": f"{self.host}:{self.port}",
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if content_type is not None:
            req_headers["Content-Type"] = content_type
        if headers:
            for key, value in headers.items():
                req_headers[str(key)] = str(value)

        effective_timeout = self.default_timeout if timeout is None else timeout
        try:
            with closing(HTTPConnection(self.host, self.port, timeout=effective_timeout)) as conn:
                conn.request(method.upper(), target, body=body if body else None, headers=req_headers)
                resp = conn.getresponse()
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                return ApiResponse(status=resp.status, headers=resp_headers, body=raw)
        except (TimeoutError, socket.timeout) as exc:
            raise CliError(
                f"请求本地守护进程超时：{method.upper()} {path}",
                code="timeout",
                exit_code=ExitCode.TIMEOUT,
            ) from exc
        except (HTTPClientError, OSError) as exc:
            raise CliError(
                f"无法连接本地守护进程 127.0.0.1:{self.port}：{exc}",
                code="daemon_unreachable",
                exit_code=ExitCode.UPSTREAM_ERROR,
                hint="运行 `python cli.py daemon status` 检查守护进程状态，或使用 `--mode embedded`",
            ) from exc


class EmbeddedAsgiTransport(CliTransport):
    """Pure-stdlib in-process ASGI runner over create_desktop_runtime_app."""

    mode = "embedded"

    def __init__(
        self,
        config: AppConfig,
        *,
        enabled_plugins: tuple[str, ...] | None = None,
        default_timeout: float = 60.0,
    ) -> None:
        self.config = config
        self.enabled_plugins = enabled_plugins
        self.default_timeout = default_timeout
        self._token = secrets.token_hex(24)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._app: Any = None
        self._lifespan_in: asyncio.Queue[dict[str, Any]] | None = None
        self._lifespan_task: asyncio.Task[None] | None = None
        self._prev_plugins_env: str | None = None
        self._patched_plugins_env = False
        self._closed = False

    def __enter__(self) -> "EmbeddedAsgiTransport":
        from ..desktop_runtime import create_desktop_runtime_app

        if self.enabled_plugins is not None:
            self._prev_plugins_env = os.environ.get("FUCKCLASSROOM_PLUGINS")
            os.environ["FUCKCLASSROOM_PLUGINS"] = ",".join(self.enabled_plugins)
            self._patched_plugins_env = True

        try:
            self._app = create_desktop_runtime_app(self.config, session_token=self._token)
        except BaseException:
            self.close()
            raise
        loop = asyncio.new_event_loop()
        self._loop = loop
        ready = threading.Event()
        startup_error: list[BaseException] = []

        def _runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=_runner, name="fc-cli-asgi", daemon=True)
        self._thread.start()
        ready.wait(timeout=5.0)

        try:
            future = asyncio.run_coroutine_threadsafe(self._start_lifespan(), loop)
            future.result(timeout=max(30.0, self.default_timeout))
        except BaseException as exc:
            startup_error.append(exc)
            self.close()
            if isinstance(exc, CliError):
                raise
            raise CliError(
                f"启动本地 Headless Runtime 失败：{exc}",
                code="runtime_startup_failed",
                exit_code=ExitCode.RUNTIME_ERROR,
            ) from exc
        return self

    async def _start_lifespan(self) -> None:
        self._lifespan_in = asyncio.Queue()
        started = asyncio.Event()
        failed: list[str] = []

        async def receive() -> dict[str, Any]:
            assert self._lifespan_in is not None
            return await self._lifespan_in.get()

        async def send(message: dict[str, Any]) -> None:
            msg_type = message.get("type")
            if msg_type == "lifespan.startup.complete":
                started.set()
            elif msg_type == "lifespan.startup.failed":
                failed.append(str(message.get("message") or "lifespan startup failed"))
                started.set()

        scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}}
        self._lifespan_task = asyncio.create_task(self._app(scope, receive, send))
        self._lifespan_task.add_done_callback(lambda _: started.set())
        await self._lifespan_in.put({"type": "lifespan.startup"})
        await started.wait()
        if failed:
            raise RuntimeError(failed[0])
        if self._lifespan_task.done():
            await self._lifespan_task
            raise RuntimeError("本地运行时在启动完成前退出")

    async def _stop_lifespan(self) -> None:
        if self._lifespan_in is not None and self._lifespan_task is not None:
            await self._lifespan_in.put({"type": "lifespan.shutdown"})
            try:
                await asyncio.wait_for(self._lifespan_task, timeout=15.0)
            except (asyncio.TimeoutError, Exception):
                self._lifespan_task.cancel()
                try:
                    await self._lifespan_task
                except BaseException:
                    pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        loop = self._loop
        thread = self._thread
        if loop is not None and loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(self._stop_lifespan(), loop)
                fut.result(timeout=20.0)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        if loop is not None and not loop.is_closed():
            try:
                loop.close()
            except Exception:
                pass
        if self._patched_plugins_env:
            if self._prev_plugins_env is None:
                os.environ.pop("FUCKCLASSROOM_PLUGINS", None)
            else:
                os.environ["FUCKCLASSROOM_PLUGINS"] = self._prev_plugins_env
            self._patched_plugins_env = False

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        json_body: Any = None,
        form_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        if self._loop is None or not self._loop.is_running():
            raise CliError(
                "内置 Headless Runtime 未启动",
                code="runtime_not_started",
                exit_code=ExitCode.RUNTIME_ERROR,
            )
        effective_timeout = self.default_timeout if timeout is None else timeout
        future = asyncio.run_coroutine_threadsafe(
            self._asgi_request(
                method.upper(),
                path,
                query=query,
                json_body=json_body,
                form_body=form_body,
                headers=headers,
            ),
            self._loop,
        )
        try:
            return future.result(timeout=effective_timeout)
        except TimeoutError as exc:
            future.cancel()
            raise CliError(
                f"请求超时：{method.upper()} {path}",
                code="timeout",
                exit_code=ExitCode.TIMEOUT,
            ) from exc

    async def _asgi_request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None,
        json_body: Any,
        form_body: Mapping[str, Any] | None,
        headers: Mapping[str, str] | None,
    ) -> ApiResponse:
        clean_path = path if path.startswith("/") else "/" + path
        inline_qs = ""
        if "?" in clean_path:
            clean_path, inline_qs = clean_path.split("?", 1)
        extra_qs = _encode_query(query)
        full_qs = "&".join(part for part in (inline_qs, extra_qs) if part)

        body, content_type = _encode_body(json_body, form_body)
        req_headers: dict[str, str] = {
            "host": _LOOPBACK_HOST,
            "authorization": f"Bearer {self._token}",
            "accept": "application/json",
        }
        if content_type is not None:
            req_headers["content-type"] = content_type
        if body:
            req_headers["content-length"] = str(len(body))
        if headers:
            for key, value in headers.items():
                req_headers[str(key).lower()] = str(value)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": clean_path,
            "raw_path": clean_path.encode("utf-8"),
            "query_string": full_qs.encode("ascii"),
            "root_path": "",
            "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in req_headers.items()],
            "client": (_LOOPBACK_HOST, 0),
            "server": (_LOOPBACK_HOST, 8765),
        }

        sent_body = False

        async def receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        status_code = 500
        response_headers: dict[str, str] = {}
        chunks: list[bytes] = []

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                status_code = int(message["status"])
                for raw_key, raw_val in message.get("headers") or ():
                    response_headers[raw_key.decode("latin-1").lower()] = raw_val.decode("latin-1")
            elif msg_type == "http.response.body":
                part = message.get("body") or b""
                if part:
                    chunks.append(part)

        await self._app(scope, receive, send)
        return ApiResponse(status=status_code, headers=response_headers, body=b"".join(chunks))


def open_transport(options: CliRuntimeOptions) -> CliTransport:
    """Resolve and construct the transport according to CLI mode and flags."""
    if options.server:
        host, port = parse_loopback_server(options.server)
        token = options.token or os.getenv("FC_SESSION_TOKEN") or ""
        return LoopbackHttpTransport(
            host, port, token, default_timeout=options.timeout, mode="remote"
        )

    config = build_app_config(options)
    store = DaemonStateStore(config.data_dir)

    if options.mode == "embedded":
        return EmbeddedAsgiTransport(
            config, enabled_plugins=options.plugins, default_timeout=options.timeout
        )

    if options.mode == "daemon":
        state, health = store.probe(timeout=min(3.0, options.timeout))
        if state is None or health is None:
            if state is not None and health is None:
                store.clear()
            raise CliError(
                "未检测到正在运行的 CLI 守护进程",
                code="daemon_not_running",
                exit_code=ExitCode.CONFLICT,
                hint="运行 `python cli.py daemon start` 启动后台守护进程，或改用 `--mode embedded`",
            )
        return LoopbackHttpTransport(
            _LOOPBACK_HOST,
            int(state["port"]),
            str(state["token"]),
            default_timeout=options.timeout,
            mode="daemon",
        )

    # auto mode: reuse healthy daemon unless explicit --plugins override is requested.
    if options.plugins is None:
        state, health = store.probe(timeout=1.5)
        if state is not None and health is not None:
            return LoopbackHttpTransport(
                _LOOPBACK_HOST,
                int(state["port"]),
                str(state["token"]),
                default_timeout=options.timeout,
                mode="daemon",
            )
        if state is not None and health is None:
            store.clear()

    return EmbeddedAsgiTransport(
        config, enabled_plugins=options.plugins, default_timeout=options.timeout
    )


def _discover_enabled_plugins(transport: CliTransport) -> Iterable[str] | None:
    try:
        resp = transport.request("GET", "/api/v1/plugins", timeout=5.0)
        if resp.status != 200:
            return None
        payload = resp.json()
        if isinstance(payload, dict) and isinstance(payload.get("status_rows"), list):
            return [
                str(row["id"])
                for row in payload["status_rows"]
                if isinstance(row, dict) and row.get("loaded") is True and row.get("id")
            ]
    except Exception:
        return None
    return None


def api_json(
    transport: CliTransport,
    method: str,
    path: str,
    *,
    query: Mapping[str, Any] | None = None,
    json_body: Any = None,
    form_body: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float | None = None,
    ok_statuses: tuple[int, ...] = (200, 201, 204),
) -> Any:
    """Execute an API call and return parsed JSON or raise a classified CliError."""
    response = transport.request(
        method,
        path,
        query=query,
        json_body=json_body,
        form_body=form_body,
        headers=headers,
        timeout=timeout,
    )
    if response.status not in ok_statuses:
        enabled: Iterable[str] | None = None
        if response.status == 404 and extract_plugin_id(path) is not None:
            enabled = _discover_enabled_plugins(transport)
        raise classify_http_error(
            response.status, response.detail(), path=path, enabled_plugins=enabled
        )
    if response.status == 204 or not response.body:
        return {"ok": True}
    try:
        return response.json()
    except (ValueError, UnicodeDecodeError) as exc:
        raise CliError(
            f"接口返回了非 JSON 内容：{method.upper()} {path}",
            code="invalid_response",
            exit_code=ExitCode.RUNTIME_ERROR,
            http_status=response.status,
            details={"body_preview": response.text()[:300]},
        ) from exc
