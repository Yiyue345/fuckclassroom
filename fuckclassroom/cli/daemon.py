"""CLI background daemon lifecycle: run, start, status, stop."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from uuid import uuid4

from ..core.config import AppConfig
from .protocol import CliError, ExitCode
from .transport import (
    CliRuntimeOptions,
    DaemonStateStore,
    LoopbackHttpTransport,
    build_app_config,
    is_pid_alive,
)


_LOOPBACK_HOST = "127.0.0.1"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def run_daemon_foreground(
    config: AppConfig,
    *,
    port: int = 0,
    enabled_plugins: tuple[str, ...] | None = None,
) -> int:
    """Run the loopback HTTP runtime in the foreground and maintain cli_daemon.json."""
    import uvicorn
    from starlette.responses import JSONResponse

    from ..core.logging_setup import build_uvicorn_log_config, configure_startup_logging
    from ..desktop_runtime import create_desktop_runtime_app

    if not 0 <= int(port) <= 65535:
        raise CliError(
            "--port 必须在 0 到 65535 之间",
            code="invalid_port",
            exit_code=ExitCode.INVALID_USAGE,
        )

    store = DaemonStateStore(config.data_dir)
    prev_plugins_env: str | None = None
    patched_plugins = False
    if enabled_plugins is not None:
        prev_plugins_env = os.environ.get("FUCKCLASSROOM_PLUGINS")
        os.environ["FUCKCLASSROOM_PLUGINS"] = ",".join(enabled_plugins)
        patched_plugins = True

    token = os.getenv("FC_CLI_DAEMON_TOKEN") or secrets.token_hex(32)
    session_id = str(uuid4())
    uvicorn_options: dict[str, Any] = {}
    try:
        log_path = configure_startup_logging(config.logs_dir)
        uvicorn_options["log_config"] = build_uvicorn_log_config(log_path)
    except OSError:
        log_path = None

    app = create_desktop_runtime_app(config, session_token=token, session_id=session_id)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((_LOOPBACK_HOST, int(port)))
            sock.listen(socket.SOMAXCONN)
            bound_port = int(sock.getsockname()[1])

            async def daemon_app(scope, receive, send):
                if scope["type"] == "http" and scope["path"] == "/api/v1/daemon/stop":
                    auth = dict(scope["headers"]).get(b"authorization", b"")
                    if scope["method"] != "POST" or not secrets.compare_digest(auth, b"Bearer " + token.encode()):
                        await JSONResponse({"detail": "Unauthorized"}, status_code=403)(scope, receive, send)
                        return
                    server.should_exit = True
                    await JSONResponse({"ok": True})(scope, receive, send)
                    return
                await app(scope, receive, send)

            server = uvicorn.Server(
                uvicorn.Config(
                    daemon_app,
                    host=_LOOPBACK_HOST,
                    port=bound_port,
                    access_log=False,
                    proxy_headers=False,
                    lifespan="on",
                    **uvicorn_options,
                )
            )
            store.save(
                {
                    "pid": os.getpid(),
                    "host": _LOOPBACK_HOST,
                    "port": bound_port,
                    "session_id": session_id,
                    "token": token,
                    "started_at": _utc_now(),
                    "data_dir": str(config.data_dir.resolve()),
                    "plugins_dir": str(config.plugins_dir.resolve()),
                    "log_file": str(log_path) if log_path is not None else None,
                }
            )
            server.run(sockets=[sock])
    finally:
        current = store.load()
        if current is not None and current.get("pid") == os.getpid():
            store.clear()
        if patched_plugins:
            if prev_plugins_env is None:
                os.environ.pop("FUCKCLASSROOM_PLUGINS", None)
            else:
                os.environ["FUCKCLASSROOM_PLUGINS"] = prev_plugins_env
    return 0


def _public_daemon_info(
    state: dict[str, Any],
    *,
    health: dict[str, Any] | None = None,
    runtime_info: dict[str, Any] | None = None,
    show_token: bool = False,
    state_file: Path,
    already_running: bool | None = None,
) -> dict[str, Any]:
    port = int(state["port"])
    payload: dict[str, Any] = {
        "running": health is not None,
        "pid": state.get("pid"),
        "host": state.get("host", _LOOPBACK_HOST),
        "port": port,
        "url": f"http://{state.get('host', _LOOPBACK_HOST)}:{port}",
        "session_id": state.get("session_id"),
        "started_at": state.get("started_at"),
        "data_dir": state.get("data_dir"),
        "plugins_dir": state.get("plugins_dir"),
        "state_file": str(state_file),
        "log_file": state.get("log_file"),
    }
    if show_token:
        payload["token"] = state.get("token")
    if already_running is not None:
        payload["already_running"] = already_running
    if health is not None:
        payload["health"] = health
    if runtime_info is not None:
        payload["runtime"] = runtime_info
    return payload


def daemon_status(
    options: CliRuntimeOptions,
    *,
    show_token: bool = False,
) -> dict[str, Any]:
    config = build_app_config(options)
    store = DaemonStateStore(config.data_dir)
    state, health = store.probe(timeout=min(3.0, options.timeout))
    if state is None:
        return {
            "running": False,
            "state_file": str(store.path),
            "data_dir": str(config.data_dir.resolve()),
        }
    if health is None:
        stale_pid = state.get("pid")
        store.clear()
        return {
            "running": False,
            "stale_cleaned": True,
            "stale_pid": stale_pid,
            "state_file": str(store.path),
            "data_dir": str(config.data_dir.resolve()),
        }
    runtime_info = None
    try:
        with LoopbackHttpTransport(
            _LOOPBACK_HOST, int(state["port"]), str(state["token"]), default_timeout=3.0
        ) as client:
            resp = client.request("GET", "/api/v1/runtime/info", timeout=3.0)
            if resp.status == 200:
                runtime_info = resp.json()
    except Exception:
        runtime_info = None
    return _public_daemon_info(
        state,
        health=health,
        runtime_info=runtime_info,
        show_token=show_token,
        state_file=store.path,
    )


def daemon_start(
    options: CliRuntimeOptions,
    *,
    port: int = 0,
    startup_timeout: float = 30.0,
    show_token: bool = False,
) -> dict[str, Any]:
    config = build_app_config(options)
    store = DaemonStateStore(config.data_dir)
    existing_state, existing_health = store.probe(timeout=2.0)
    if existing_state is not None and existing_health is not None:
        return _public_daemon_info(
            existing_state,
            health=existing_health,
            show_token=show_token,
            state_file=store.path,
            already_running=True,
        )
    if existing_state is not None:
        store.clear()

    config.logs_dir.mkdir(parents=True, exist_ok=True)
    daemon_log = config.logs_dir / "cli_daemon.log"

    cmd = [sys.executable, "-m", "fuckclassroom"]
    if options.data_dir is not None:
        cmd.extend(["--data-dir", str(options.data_dir)])
    if options.plugins_dir is not None:
        cmd.extend(["--plugins-dir", str(options.plugins_dir)])
    if options.models_dir is not None:
        cmd.extend(["--models-dir", str(options.models_dir)])
    if options.logs_dir is not None:
        cmd.extend(["--logs-dir", str(options.logs_dir)])
    if options.plugins is not None:
        cmd.extend(["--plugins", ",".join(options.plugins)])
    cmd.extend(["daemon", "run", "--port", str(int(port))])

    expected_token = secrets.token_hex(32)
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FC_CLI_DAEMON_TOKEN"] = expected_token
    env.setdefault("PYTHONUTF8", "1")

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "env": env,
        "close_fds": True,
    }
    if os.name == "nt":
        creationflags = 0
        for flag_name in ("CREATE_NEW_PROCESS_GROUP", "DETACHED_PROCESS", "CREATE_NO_WINDOW"):
            creationflags |= int(getattr(subprocess, flag_name, 0))
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    with daemon_log.open("ab") as log_stream:
        popen_kwargs["stdout"] = log_stream
        popen_kwargs["stderr"] = log_stream
        proc = subprocess.Popen(cmd, **popen_kwargs)

    # Reap the child in long-lived callers without blocking the short-lived CLI.
    threading.Thread(target=proc.wait, name="cli-daemon-wait", daemon=True).start()

    deadline = time.monotonic() + max(2.0, float(startup_timeout))
    while time.monotonic() < deadline:
        exit_code = proc.poll()
        if exit_code is not None:
            tail = ""
            try:
                tail = daemon_log.read_text(encoding="utf-8", errors="replace")[-1000:]
            except OSError:
                pass
            raise CliError(
                f"守护进程启动失败并提前退出（code={exit_code}）",
                code="daemon_start_failed",
                exit_code=ExitCode.RUNTIME_ERROR,
                details={"log_file": str(daemon_log), "log_tail": tail},
            )
        state, health = store.probe(timeout=1.5)
        if state is not None and health is not None and state.get("token") == expected_token:
            if proc.pid != state.get("pid") and state.get("launcher_pid") != proc.pid:
                state = {**state, "launcher_pid": proc.pid}
                store.save(state)
            info = _public_daemon_info(
                state,
                health=health,
                show_token=show_token,
                state_file=store.path,
                already_running=False,
            )
            info["daemon_log_file"] = str(daemon_log)
            return info
        time.sleep(0.15)

    _terminate_pid(proc.pid)
    raise CliError(
        f"等待守护进程启动超时（{startup_timeout:g}s）",
        code="daemon_start_timeout",
        exit_code=ExitCode.TIMEOUT,
        details={"log_file": str(daemon_log)},
    )


def _terminate_pid(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError as exc:
        if is_pid_alive(pid):
            raise CliError(f"无法停止进程 {pid}：{exc}", code="daemon_stop_failed",
                           exit_code=ExitCode.CONFLICT) from exc


def daemon_stop(
    options: CliRuntimeOptions,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    config = build_app_config(options)
    store = DaemonStateStore(config.data_dir)
    state, health = store.probe(timeout=min(timeout, 2.0))
    if state is None:
        return {
            "stopped": True,
            "was_running": False,
            "state_file": str(store.path),
        }

    pid = state.get("pid")
    launcher_pid = state.get("launcher_pid")
    target_pids = [
        value for value in (pid, launcher_pid)
        if isinstance(value, int) and value > 0
    ]
    # Deduplicate while preserving order (stop worker first, then launcher shim).
    unique_pids = list(dict.fromkeys(target_pids))
    was_running = any(is_pid_alive(value) for value in unique_pids)
    if was_running:
        if (not health or not state.get("session_id") or health.get("pid") != pid
                or health.get("session_id") != state["session_id"]):
            raise CliError("无法验证守护进程身份，未终止进程", code="daemon_identity_mismatch",
                           exit_code=ExitCode.CONFLICT)
        with LoopbackHttpTransport(_LOOPBACK_HOST, state["port"], state["token"]) as client:
            response = client.request("POST", "/api/v1/daemon/stop", timeout=min(timeout, 3.0))
        if response.status == 404:
            # Older daemons have no graceful stop endpoint. Only signal the verified worker.
            _terminate_pid(pid)
        elif response.status != 200:
            raise CliError("守护进程拒绝停止请求", code="daemon_stop_failed", exit_code=ExitCode.CONFLICT)
        deadline = time.monotonic() + max(1.0, float(timeout))
        while any(is_pid_alive(value) for value in unique_pids):
            if time.monotonic() >= deadline:
                raise CliError(f"无法在 {timeout:g}s 内停止守护进程（pid={pid}）",
                               code="daemon_stop_timeout", exit_code=ExitCode.TIMEOUT)
            time.sleep(0.1)

    if store.load() == state:
        store.clear()
    return {
        "stopped": True,
        "was_running": was_running,
        "pid": pid,
        "state_file": str(store.path),
    }
