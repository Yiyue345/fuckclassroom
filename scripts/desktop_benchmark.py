"""Benchmark 0.3.0 using a complete process tree and the Phase 0 metric definitions.

Sidecar mode needs no display. On Windows, --desktop-exe launches an isolated
WebView2/AppShell session. To attach to an existing desktop with API/event
measurements, pass the local WebView2 DevTools port with --pid --cdp-port.
With DevTools the benchmark creates a diagnostic task to measure event delivery.
PID attachment has no cold-start sample. Without DevTools it measures idle
resources only.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ctypes as ct
from ctypes import wintypes as wt
import hmac
import json
import math
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Sequence
from urllib.parse import urlsplit

if __package__:
    from .phase0_baseline import (
        HOST, PROJECT_ROOT, SETTLE_SECONDS, ProcessMemory, WindowsJob,
        aggregate_tree_memory, percentile,
    )
else:
    from phase0_baseline import (
        HOST, PROJECT_ROOT, SETTLE_SECONDS, ProcessMemory, WindowsJob,
        aggregate_tree_memory, percentile,
    )


ROUTES = tuple(f"/api/v1/{route}" for route in ("runtime/info", "plugins", "tasks", "settings", "accounts"))
HEALTH = "/api/v1/health"
DEMO = "/api/v1/diagnostics/demo-task"
MIB = 2**20


@dataclass(frozen=True)
class Baseline:
    cold_start_ms: float
    idle_working_set_mib: float
    idle_cpu_percent: float
    route_latency_ms: dict[str, dict[str, float]]


def load_baseline(path: Path, *, json_format: bool = False) -> Baseline:
    if json_format:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return Baseline(
            data["cold_start_ms"], data["idle_memory_tree"]["working_set_bytes"] / MIB,
            data["idle_cpu_percent"], data["route_latency_ms"],
        )
    rows = [line.strip().strip("|").split("|") for line in path.read_text(encoding="utf-8-sig").splitlines()
            if line.startswith("| ")]
    metrics = {row[0].strip(): row[1].strip() for row in rows if len(row) == 2}
    routes = {
        row[0].strip().strip("`"): dict(zip(("p50", "p95", "max"), (float(value) for value in row[1:])))
        for row in rows if len(row) == 4 and row[0].strip().startswith("`/")
    }
    def metric(label: str) -> float:
        value = next((value for key, value in metrics.items() if key.startswith(label)), "")
        match = re.match(r"([0-9]+(?:\.[0-9]+)?)", value)
        if match is None:
            raise ValueError(f"Missing baseline metric: {label}")
        return float(match[1])

    return Baseline(metric("Cold start"), metric("Idle tree working set"), metric("Idle tree CPU"), routes)


def latency(samples: Sequence[float]) -> dict[str, float]:
    return {"p50": percentile(samples, .5), "p95": percentile(samples, .95), "max": max(samples)}


def delta(current: float | None, baseline: float | None) -> float | None:
    return (current - baseline) * 100 / baseline if current is not None and baseline else None


def compare(report: dict, baseline: Baseline) -> dict:
    return {
        "cold_start_ms": delta(report["cold_start_ms"], baseline.cold_start_ms),
        "idle_working_set_mib": delta(report["idle_working_set_mib"], baseline.idle_working_set_mib),
        "idle_cpu_percent": delta(report["idle_cpu_percent"], baseline.idle_cpu_percent),
        "route_latency_ms": {
            route: {key: delta(value, baseline.route_latency_ms.get(route.removeprefix("/api/v1"), {}).get(key))
                    for key, value in stats.items()}
            for route, stats in report["route_latency_ms"].items()
        },
    }


def evaluate_gates(report: dict, baseline: Baseline) -> dict:
    def reduction(value, reference, factor):
        if value is None:
            return "WARN"
        return "PASS" if value <= reference * factor else "FAIL" if value > reference else "WARN"

    routes = report["route_latency_ms"]
    comparable = {route: baseline.route_latency_ms[route.removeprefix("/api/v1")]
                  for route in ROUTES if route.removeprefix("/api/v1") in baseline.route_latency_ms}
    if any(values["p95"] > 100 for values in routes.values()):
        route_gate = "FAIL"
    elif set(routes) != set(ROUTES) or len(comparable) != 4:
        route_gate = "WARN"
    else:
        results = [reduction(routes[route]["p50"], reference["p50"], .5)
                   for route, reference in comparable.items()]
        route_gate = max(results, key=("PASS", "WARN", "FAIL").index)

    # ADR gives a qualitative CPU target. Use the measured idle baseline and a 1% warning band.
    cpu = report["idle_cpu_percent"]
    event = report["event_delivery_ms"]
    event_scope = report.get("event_scope")
    if event is None:
        event_gate = "FAIL" if event_scope else "WARN"
    elif event["max"] > 500:
        event_gate = "FAIL"
    else:
        event_gate = "WARN" if event_scope and "completion" in event_scope else "PASS"
    return {
        "cold_start": reduction(report["cold_start_ms"], baseline.cold_start_ms, .70),
        "idle_working_set": reduction(report["idle_working_set_mib"], baseline.idle_working_set_mib, .75),
        "idle_cpu": "PASS" if cpu <= baseline.idle_cpu_percent else "WARN" if cpu <= 1 else "FAIL",
        "api_route_switch": route_gate,
        "event_delivery": event_gate,
    }


@dataclass(frozen=True)
class ProcessSample:
    memory: ProcessMemory
    started: float
    cpu_seconds: float


class _UnicodeString(ct.Structure):
    _fields_ = [("length", wt.USHORT), ("capacity", wt.USHORT), ("buffer", ct.c_void_p)]


class _SystemProcessInfo(ct.Structure):
    # SYSTEM_PROCESS_INFORMATION through PrivatePageCount. The trailing thread array is skipped.
    _fields_ = [
        ("next_offset", wt.ULONG), ("thread_count", wt.ULONG), ("private_working_set", ct.c_int64),
        ("hard_faults", wt.ULONG), ("peak_threads", wt.ULONG), ("cycles", ct.c_uint64),
        ("created", ct.c_int64), ("user", ct.c_int64), ("kernel", ct.c_int64),
        ("name", _UnicodeString), ("base_priority", wt.LONG), ("pid", ct.c_size_t),
        ("parent", ct.c_size_t), ("handles", wt.ULONG), ("session", wt.ULONG),
        ("process_key", ct.c_size_t), ("peak_virtual", ct.c_size_t), ("virtual", ct.c_size_t),
        ("page_faults", wt.ULONG), ("peak_working_set", ct.c_size_t), ("working_set", ct.c_size_t),
        ("pool_and_pagefile", ct.c_size_t * 6), ("private_bytes", ct.c_size_t),
    ]


def windows_snapshot() -> dict[int, ProcessSample]:
    # One system snapshot includes sandboxed WebView2 renderers that deny individual process handles.
    query = ct.WinDLL("ntdll").NtQuerySystemInformation
    query.argtypes = [wt.ULONG, ct.c_void_p, wt.ULONG, ct.POINTER(wt.ULONG)]
    query.restype = ct.c_uint32
    length = wt.ULONG()
    size = 256 * 1024
    while True:
        buffer = ct.create_string_buffer(size)
        status = query(5, buffer, size, ct.byref(length))  # SystemProcessInformation
        if status == 0:
            break
        if status != 0xC0000004 or size >= 64 * MIB:  # STATUS_INFO_LENGTH_MISMATCH
            raise OSError(f"Windows process snapshot failed (NTSTATUS 0x{status:08x})")
        size = max(size * 2, length.value)

    result = {}
    start = ct.addressof(buffer)
    offset = 0
    while offset + ct.sizeof(_SystemProcessInfo) <= length.value <= size:
        entry = _SystemProcessInfo.from_buffer(buffer, offset)
        name = "System" if entry.pid else "Idle"
        if entry.name.length:
            address = entry.name.buffer
            if not address or not start <= address <= start + length.value - entry.name.length:
                raise RuntimeError("Invalid process name in the Windows process snapshot")
            name = ct.wstring_at(address, entry.name.length // ct.sizeof(ct.c_wchar))
        memory = ProcessMemory(entry.pid, entry.parent, name, entry.working_set, entry.private_bytes)
        result[entry.pid] = ProcessSample(memory, entry.created / 10_000_000 - 11644473600,
                                          (entry.kernel + entry.user) / 10_000_000)
        if not entry.next_offset:
            return result
        if entry.next_offset < ct.sizeof(_SystemProcessInfo):
            break
        offset += entry.next_offset
    raise RuntimeError("Invalid Windows process snapshot layout")


def tree_members(root_pid: int, metadata: dict[int, tuple[int, str]]) -> set[int]:
    if root_pid not in metadata:
        return set()
    children: dict[int, list[int]] = {}
    for pid, (parent, _) in metadata.items():
        children.setdefault(parent, []).append(pid)
    pending = [root_pid]
    result: set[int] = set()
    while pending:
        pid = pending.pop()
        if pid not in result:
            result.add(pid)
            pending.extend(children.get(pid, ()))
    return result


class BenchmarkJob(WindowsJob):
    """Use the same Windows job and CPU accounting as the 0.2.0 runner."""

    def launch_command(self, command: list[str], env: dict[str, str], log) -> subprocess.Popen:
        self.process = subprocess.Popen(
            command, cwd=PROJECT_ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, creationflags=self.CREATE_SUSPENDED,
        )
        pid = self.process.pid
        handle = self.kernel.OpenProcess(self.PROCESS_SET_QUOTA | self.PROCESS_TERMINATE, False, pid)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            if not self.kernel.AssignProcessToJobObject(self.handle, handle):
                raise ct.WinError(ct.get_last_error())
            self.assigned = True
        finally:
            self.kernel.CloseHandle(handle)
        self.resume_primary_thread(pid)
        return self.process

    def terminate_tree(self) -> None:
        try:
            super().terminate_tree()
            return
        except PermissionError:
            # Job-level termination still works when a renderer's process handle is restricted.
            if not self.kernel.TerminateJobObject(self.handle, 1):
                raise ct.WinError(ct.get_last_error())
        deadline = time.monotonic() + 10
        while self.accounting().active_processes:
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for the benchmark job to exit")
            time.sleep(.02)


class LiveTree:
    """Take PID-identity-aware samples when there is no benchmark-owned Windows job."""

    def __init__(self, pid: int):
        self.pid = pid
        self.started: float | None = None
        self.tracked: set[tuple[int, float]] = set()
        if os.name != "nt" and not sys.platform.startswith("linux"):
            raise RuntimeError("Native process-tree sampling is supported on Windows and Linux")

    def _linux_snapshot(self) -> dict[int, ProcessSample]:
        hz = os.sysconf("SC_CLK_TCK")
        page_size = os.sysconf("SC_PAGE_SIZE")
        boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
        result = {}
        for path in Path("/proc").iterdir():
            if not path.name.isdecimal():
                continue
            try:
                name, fields = (path / "stat").read_text(errors="replace").rsplit(")", 1)
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
            parts = fields.split()
            if parts[0] == "Z":
                continue
            pid, parent = int(path.name), int(parts[1])
            memory = ProcessMemory(pid, parent, name.split("(", 1)[1], max(0, int(parts[21])) * page_size, 0)
            result[pid] = ProcessSample(memory, boot + int(parts[19]) / hz,
                                        (int(parts[11]) + int(parts[12])) / hz)
        return result

    def sample(self) -> dict[tuple[int, float], ProcessSample]:
        processes = windows_snapshot() if os.name == "nt" else self._linux_snapshot()
        root = processes.get(self.pid)
        if root is None or (self.started is not None and self.started != root.started):
            raise RuntimeError("Benchmark root process exited")
        self.started = root.started
        # Exclude a reused PID and include descendants of previously observed, now reparented workers.
        metadata = {}
        for pid, sample in processes.items():
            if sample.started >= root.started:
                parent_id = sample.memory.parent_pid
                parent = processes.get(parent_id)
                # A child can outlive its parent and retain its original parent PID.
                if parent and parent.started > sample.started:
                    parent_id = 0
                metadata[pid] = (parent_id, sample.memory.name)
        members = tree_members(self.pid, metadata)
        for pid, born in self.tracked:
            if pid in processes and processes[pid].started == born and pid not in members:
                members.update(tree_members(pid, metadata))
        result = {(pid, processes[pid].started): processes[pid] for pid in members}
        self.tracked = set(result)
        return result


def measure_idle(pid: int, seconds: float, job: BenchmarkJob | None, tree: LiveTree | None) -> tuple[dict, float, float]:
    if job is not None:
        members = job.member_pids()
        processes = windows_snapshot()
        if pid not in members or pid not in processes:
            raise RuntimeError("Benchmark root process exited before idle memory sampling")
        memory = aggregate_tree_memory([processes[member].memory for member in members & processes.keys()])
        started = time.perf_counter()
        initial = job.cpu_seconds()
        time.sleep(seconds)
        cpu = job.cpu_seconds() - initial
        elapsed = time.perf_counter() - started
        return memory, cpu * 100 / elapsed, elapsed
    assert tree is not None
    previous = tree.sample()
    memory = aggregate_tree_memory([sample.memory for sample in previous.values()])
    started = time.perf_counter()
    started_wall = time.time()
    cpu = 0.0
    while time.perf_counter() - started < seconds:
        time.sleep(max(0, min(.1, seconds - (time.perf_counter() - started))))
        current = tree.sample()
        for key, sample in current.items():
            if key in previous:
                cpu += max(0, sample.cpu_seconds - previous[key].cpu_seconds)
            elif sample.started >= started_wall:
                cpu += sample.cpu_seconds
        previous = current
    elapsed = time.perf_counter() - started
    return memory, cpu * 100 / elapsed, elapsed


def http_json(port: int, path: str, token: str | None = None, data: dict | None = None, timeout: float = 5):
    connection = HTTPConnection(HOST, port, timeout=timeout)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data)
    started = time.perf_counter()
    try:
        connection.request("POST" if body is not None else "GET", path, body, headers)
        with connection.getresponse() as response:
            raw = response.read()
            elapsed = (time.perf_counter() - started) * 1000
            if response.status != 200:
                raise RuntimeError(f"{path} returned HTTP {response.status}")
        return json.loads(raw), elapsed
    finally:
        connection.close()


@contextmanager
def event_receiver():
    token = secrets.token_hex(32)
    events: Queue = Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.connection.settimeout(2)
            if self.path != "/events" or not hmac.compare_digest(self.headers.get("X-FC-Host-Bridge-Token", ""), token):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1_048_576:
                    raise ValueError
                envelope = json.loads(self.rfile.read(size))
                if not isinstance(envelope, dict):
                    raise ValueError
            except (ValueError, OSError):
                self.send_error(400)
                return
            received = time.time() * 1000
            if envelope.get("type") == "task.progress":
                events.put((envelope, received))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer((HOST, 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port, token, events
        finally:
            server.shutdown()
            worker.join()


def event_latency(event: dict, received_ms: float) -> float:
    published_ms = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp() * 1000
    return max(0.0, received_ms - published_ms)


def sidecar_events(port: int, token: str, session: str, events: Queue) -> dict | None:
    steps = 3
    reply, _ = http_json(port, DEMO, token, {"steps": steps, "step_delay_ms": 250, "notify": False})
    task = reply["task"]["id"]
    samples = []
    deadline = time.monotonic() + 5
    while len(samples) < steps and time.monotonic() < deadline:
        try:
            envelope, received = events.get(timeout=max(0, deadline - time.monotonic()))
        except Empty:
            break
        if envelope.get("task_id") == task and envelope.get("session_id") == session:
            samples.append(event_latency(envelope, received))
    return latency(samples) if len(samples) == steps else None


def sidecar_ready(process: subprocess.Popen, handshake: Path, token: str, deadline: float):
    while time.perf_counter() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Sidecar exited before readiness ({process.returncode})")
        try:
            info = json.loads(handshake.read_text(encoding="utf-8"))
            health, _ = http_json(info["port"], HEALTH, token, timeout=.25)
        except (OSError, HTTPException, RuntimeError):
            time.sleep(.02)
            continue
        if health.get("ok") and health.get("session_id") == info["session_id"] and health.get("pid") == info["pid"]:
            return info
        raise RuntimeError("Sidecar health does not match its startup handshake")
    raise TimeoutError("Sidecar did not reach authenticated health readiness")


class DesktopProbe:
    """Use the trusted main WebView's existing IPC and HTTP client over local DevTools."""

    def __init__(self, socket):
        self.socket = socket
        self.sequence = 0

    def evaluate(self, body: str):
        self.sequence += 1
        self.socket.send(json.dumps({
            "id": self.sequence, "method": "Runtime.evaluate",
            "params": {"expression": "(async () => {" + body + "})()", "awaitPromise": True, "returnByValue": True},
        }))
        deadline = time.monotonic() + 8
        while True:
            message = json.loads(self.socket.recv(timeout=max(0, deadline - time.monotonic())))
            if message.get("id") != self.sequence:
                continue
            result = message.get("result", {})
            if "exceptionDetails" in result or "error" in message:
                raise RuntimeError("AppShell benchmark probe failed")
            return result.get("result", {}).get("value")

    def request(self, body: str):
        return self.evaluate(r"""
            const internals = window.__TAURI_INTERNALS__
            if (!internals || !document.querySelector('.status-dot.online')) return null
            const { baseUrl, sessionToken, sessionId } = await internals.invoke('get_sidecar_config')
            if (!/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(baseUrl)) return null
            async function request(path, options) {
                const started = performance.now()
                const response = await fetch(baseUrl + path, {
                    ...options, cache: 'no-store', redirect: 'error', credentials: 'omit',
                    headers: { Authorization: 'Bearer ' + sessionToken, 'Content-Type': 'application/json' },
                })
                const text = await response.text()
                const elapsed = performance.now() - started
                if (!response.ok) throw Error('HTTP ' + response.status)
                return { data: JSON.parse(text), elapsed }
            }
        """ + body)

    def ready(self) -> int | None:
        return self.request("""
            const { data } = await request('/api/v1/health')
            return data.ok && data.session_id === sessionId ? data.pid : null
        """)

    def events(self, *, progress: bool) -> dict | None:
        # The host keeps a single progress Channel. Replace it only in a disposable session.
        samples = self.request("""
            const event = 'fc://event'
            const progress = """ + json.dumps(progress) + """
            const eventType = progress ? 'task.progress' : 'task.completed'
            const arrivals = []
            function record(envelope) {
                if (envelope?.type === eventType && envelope.session_id === sessionId) {
                    arrivals.push([envelope.task_id, Math.max(0, Date.now() - Date.parse(envelope.timestamp))])
                }
            }
            const callback = internals.transformCallback(message => record(progress ? message.message : message.payload))
            let eventId
            try {
                if (progress) {
                    await internals.invoke('subscribe_event_channel', { onEvent: '__CHANNEL__:' + callback })
                } else {
                    eventId = await internals.invoke('plugin:event|listen', { event, target: { kind: 'Any' }, handler: callback })
                }
                const { data } = await request('""" + DEMO + """', {
                    method: 'POST', body: JSON.stringify({ steps: 3, step_delay_ms: 250, notify: false }),
                })
                const deadline = performance.now() + 5000
                while (performance.now() < deadline) {
                    const samples = arrivals.filter(([id]) => id === data.task.id).map(([, value]) => value)
                    if (samples.length >= (progress ? 3 : 1)) return samples
                    await new Promise(resolve => setTimeout(resolve, 20))
                }
                return null
            } finally {
                if (eventId != null) {
                    window.__TAURI_EVENT_PLUGIN_INTERNALS__.unregisterListener(event, eventId)
                    await internals.invoke('plugin:event|unlisten', { event, eventId })
                }
                internals.unregisterCallback(callback)
            }
        """)
        return latency(samples) if samples else None


def connect_desktop(port: int, deadline: float, member_pids, process, stack: ExitStack) -> DesktopProbe:
    try:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect
    except ImportError as error:
        raise RuntimeError("Desktop DevTools instrumentation requires websockets with sync client support") from error
    trusted_origins = {"http://tauri.localhost", "https://tauri.localhost", "tauri://localhost",
                       "http://localhost:5173", "http://127.0.0.1:5173"}
    while time.perf_counter() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"Desktop exited before readiness ({process.returncode})")
        try:
            targets, _ = http_json(port, "/json/list", timeout=.4)
        except (OSError, HTTPException, RuntimeError):
            time.sleep(.05)
            continue
        for target in targets:
            address = urlsplit(target.get("url", ""))
            if target.get("type") != "page" or f"{address.scheme}://{address.netloc}" not in trusted_origins:
                continue
            websocket = target.get("webSocketDebuggerUrl", "")
            endpoint = urlsplit(websocket)
            if endpoint.scheme != "ws" or endpoint.netloc != f"{HOST}:{port}" or not endpoint.path.startswith("/devtools/page/"):
                continue
            try:
                with ExitStack() as candidate:
                    probe = DesktopProbe(candidate.enter_context(connect(websocket, open_timeout=1, close_timeout=.5)))
                    sidecar_pid = probe.ready()
                    if sidecar_pid is not None and sidecar_pid in member_pids():
                        stack.enter_context(candidate.pop_all())
                        return probe
            except (OSError, WebSocketException, RuntimeError, TimeoutError):
                continue
        time.sleep(.05)
    raise TimeoutError("No ready AppShell with a sidecar in the selected desktop process tree")


def _isolated_env(root: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("FC_", "FUCKCLASSROOM_", "PYTHON", "UVICORN_", "WEBVIEW2_"))}
    env.update(FC_APP_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1")
    return env


def _launch(stack: ExitStack, command: list[str], env: dict, log):
    if os.name == "nt":
        job = stack.enter_context(BenchmarkJob())
        return job.launch_command(command, env, log), job
    process = subprocess.Popen(command, cwd=PROJECT_ROOT, env=env, stdin=subprocess.DEVNULL,
                               stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    def stop():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=10)

    stack.callback(stop)
    return process, None


def measure(
    mode: str, *, python: str = sys.executable, desktop_exe: Path | None = None, pid: int | None = None,
    cdp_port: int | None = None, iterations: int = 20, idle_seconds: float = 5,
    settle_seconds: float = SETTLE_SECONDS, startup_timeout: float = 60,
) -> dict:
    if mode not in {"sidecar", "desktop"} or (mode == "desktop" and (desktop_exe is None) == (pid is None)):
        raise ValueError("Choose sidecar mode or desktop mode with exactly one executable or PID")
    if mode == "desktop" and desktop_exe is not None and os.name != "nt":
        raise ValueError("Launching with --desktop-exe requires a Windows WebView2 session")
    if (iterations < 1 or not all(math.isfinite(value) for value in (idle_seconds, settle_seconds, startup_timeout))
            or idle_seconds <= 0 or startup_timeout <= 0 or settle_seconds < 0):
        raise ValueError("Use positive iterations, idle and startup timeout, and nonnegative settling time")

    with ExitStack() as stack:
        request = None
        get_events = None
        event_scope = None
        startup_scope = None
        cold_start = None
        version = None
        process = job = None
        probe = None
        if pid is None:
            workspace = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="fc-benchmark-")))
            app_root = workspace / "app"
            env = _isolated_env(app_root)
            log_path = workspace / "process.log"
            log = stack.enter_context(log_path.open("wb"))
            if mode == "sidecar":
                bridge_port, bridge_token, events = stack.enter_context(event_receiver())
                token = secrets.token_hex(32)
                handshake = workspace / "handshake.json"
                env.update(
                    FC_SESSION_TOKEN=token, FC_DATA_DIR=str(app_root / "data"),
                    FC_MODELS_DIR=str(app_root / "models"), FC_PLUGINS_DIR=str(app_root / "plugins"),
                    FC_LOGS_DIR=str(app_root / "logs"), FC_UV_CACHE_DIR=str(app_root / "cache" / "uv"),
                    FC_HOST_BRIDGE_URL=f"http://{HOST}:{bridge_port}/events", FC_HOST_BRIDGE_TOKEN=bridge_token,
                )
                command = [python, "-B", "-m", "fuckclassroom.desktop_runtime", "--handshake-file", str(handshake)]
            else:
                with socket.socket() as reservation:
                    reservation.bind((HOST, 0))
                    cdp_port = reservation.getsockname()[1]
                env.update(
                    WEBVIEW2_USER_DATA_FOLDER=str(workspace / "webview2"),
                    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-address={HOST} --remote-debugging-port={cdp_port}",
                )
                command = [str(desktop_exe.resolve(strict=True))]
            started = time.perf_counter()
            process, job = _launch(stack, command, env, log)
            pid = process.pid
        else:
            started = time.perf_counter()

        tree = LiveTree(pid) if job is None else None

        def member_pids():
            return job.member_pids() if job else {key[0] for key in tree.sample()}

        if mode == "sidecar":
            info = sidecar_ready(process, handshake, token, started + startup_timeout)
            cold_start = (time.perf_counter() - started) * 1000
            if info["pid"] not in member_pids():
                raise RuntimeError("Sidecar handshake PID is outside the launched process tree")
            startup_scope = "launch to authenticated HTTP health"
            port, session = info["port"], info["session_id"]

            def request(path):
                return http_json(port, path, token)

            def get_events():
                return sidecar_events(port, token, session, events)

            event_scope = "task progress to loopback Host Bridge receiver"
        elif cdp_port is not None:
            probe = connect_desktop(cdp_port, started + startup_timeout, member_pids, process, stack)
            if process is not None:
                cold_start = (time.perf_counter() - started) * 1000
                startup_scope = "launch to online AppShell and authenticated HTTP health"

            def request(path):
                response = probe.request("return await request(" + json.dumps(path) + ")")
                if response is None:
                    raise RuntimeError("AppShell disconnected during API sampling")
                return response["data"], response["elapsed"]

            def get_events():
                return probe.events(progress=process is not None)

            event_scope = ("task progress to AppShell Channel" if process is not None
                           else "task completion to AppShell Tauri Event")

        if request:
            version = request(ROUTES[0])[0]["app_version"]
        time.sleep(settle_seconds)
        memory, cpu, elapsed = measure_idle(pid, idle_seconds, job, tree)
        samples: dict[str, list[float]] = {route: [] for route in ROUTES} if request else {}
        if request:
            for route in ROUTES:
                for _ in range(iterations):
                    samples[route].append(request(route)[1])
        event_stats = get_events() if get_events else None
        return {
            "benchmark_version": "0.3.0", "app_version": version, "mode": mode,
            "measured_at_utc": datetime.now(timezone.utc).isoformat(), "platform": platform.platform(),
            "root_pid": pid, "iterations": iterations if request else 0, "settle_seconds": settle_seconds,
            "idle_seconds": idle_seconds, "idle_elapsed_seconds": elapsed, "cold_start_ms": cold_start,
            "startup_scope": startup_scope, "idle_memory_tree": memory,
            "idle_working_set_mib": memory["working_set_bytes"] / MIB, "idle_cpu_percent": cpu,
            "process_accounting": "Windows Job Object" if job else "sampled process ancestry",
            "private_bytes_available": os.name == "nt",
            "route_latency_ms": {route: latency(values) for route, values in samples.items()},
            "event_delivery_ms": event_stats, "event_scope": event_scope,
        }


def add_comparison(report: dict, baseline: Baseline) -> dict:
    gates = evaluate_gates(report, baseline)
    scope = "desktop performance" if report["mode"] == "desktop" and report["cold_start_ms"] is not None else "partial measurement"
    return report | {
        "baseline": asdict(baseline), "delta_percent": compare(report, baseline), "gates": gates,
        "gate_scope": scope, "overall": max([*gates.values(), "PASS" if scope == "desktop performance" else "WARN"],
                                            key=("PASS", "WARN", "FAIL").index),
    }


def render_markdown(report: dict) -> str:
    changes = report["delta_percent"]

    def number(value, suffix=""):
        return "—" if value is None else f"{value:.2f}{suffix}"

    def change(value):
        return "—" if value is None else f"{value:+.2f}%"

    lines = [
        "# FuckClassroom 0.3.0 performance benchmark", "",
        f"Mode: {report['mode']}. App version: {report['app_version'] or 'unavailable'}.",
        f"Measured on {report['platform']} at {report['measured_at_utc']}.",
        f"Result: **{report['overall']}** ({report['gate_scope']}).", "",
        "| Metric | Measurement | Δ vs. 0.2.0 | Gate |", "| --- | ---: | ---: | --- |",
    ]
    for name, metric, unit, gate in (
        ("Cold start", "cold_start_ms", " ms", "cold_start"),
        ("Idle tree working set", "idle_working_set_mib", " MiB", "idle_working_set"),
        ("Idle tree CPU (100% = one logical core)", "idle_cpu_percent", "%", "idle_cpu"),
    ):
        lines.append(f"| {name} | {number(report[metric], unit)} | {change(changes[metric])} | {report['gates'][gate]} |")
    events = report["event_delivery_ms"]
    lines.extend([
        f"| Event delivery (max) | {number(events['max'] if events else None, ' ms')} | — | {report['gates']['event_delivery']} |",
        "", f"Readiness: {report['startup_scope'] or 'unavailable for attachment'}.",
        f"Event endpoint: {report['event_scope'] or 'unavailable'}.",
        f"Idle sampling: {report['idle_elapsed_seconds']:.3f} s after {report['settle_seconds']:g} s settling.",
        "", f"HTTP GET through response-body completion ({report['iterations']} samples per route).",
        "The 0.2.0 reference routes served web pages. The 0.3.0 routes below serve JSON and measure the local API portion of navigation.",
        f"Local API gate: **{report['gates']['api_route_switch']}**.", "",
        "| Route | P50 (ms) | P95 (ms) | Max (ms) | Δ P50 | Δ P95 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for route, values in report["route_latency_ms"].items():
        deltas = changes["route_latency_ms"][route]
        lines.append(f"| `{route}` | {number(values['p50'])} | {number(values['p95'])} | "
                     f"{number(values['max'])} | {change(deltas['p50'])} | {change(deltas['p95'])} |")
    if events:
        lines.extend(["", f"Event delivery P50 {events['p50']:.2f} ms, P95 {events['p95']:.2f} ms."])
    lines.extend([
        "", f"Process tree rooted at PID {report['root_pid']} ({report['process_accounting']}).", "",
        "| PID | Parent PID | Process | Working set / RSS (MiB) | Private bytes (MiB) |",
        "| ---: | ---: | --- | ---: | ---: |",
    ])
    for process in report["idle_memory_tree"]["processes"]:
        name = process.name.replace("|", r"\|").replace("\n", " ")
        private = number(process.private_bytes / MIB if report["private_bytes_available"] else None)
        lines.append(f"| {process.pid} | {process.parent_pid} | {name} | {number(process.working_set_bytes / MIB)} | {private} |")
    lines.extend([
        "", "The CPU gate uses the 0.2.0 idle CPU as the passing threshold and 1% as the warning ceiling.",
        "A missed reduction target is a warning within the baseline and a failure after regression. "
        "The local API P95 limit is 100 ms and the event delivery limit is 500 ms.",
    ])
    if report["process_accounting"] == "sampled process ancestry":
        lines.append("Ancestry sampling can miss workers that start and exit between snapshots.")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=("sidecar", "desktop"), required=True)
    parser.add_argument("--desktop-exe", type=Path)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--cdp-port", type=int, help="Loopback WebView2 DevTools port for --pid")
    parser.add_argument("--python", default=sys.executable, help="Python interpreter for the sidecar")
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--idle-seconds", type=float, default=5)
    parser.add_argument("--settle-seconds", type=float, default=SETTLE_SECONDS)
    parser.add_argument("--startup-timeout", type=float, default=60)
    parser.add_argument("--baseline-json", type=Path, help="JSON report from phase0_baseline.py")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    parser.add_argument("--fail-on-gate", action="store_true",
                        help="Exit with code 2 after writing reports if a performance gate fails")
    args = parser.parse_args(argv)
    if args.mode == "sidecar" and any(value is not None for value in (args.desktop_exe, args.pid, args.cdp_port)):
        parser.error("Desktop options require desktop mode")
    if args.pid is not None and args.pid <= 0:
        parser.error("--pid must be positive")
    if args.cdp_port is not None and (args.pid is None or not 0 < args.cdp_port < 65536):
        parser.error("--cdp-port requires --pid and a port between 1 and 65535")
    if args.json_out and args.markdown_out and args.json_out.resolve() == args.markdown_out.resolve():
        parser.error("JSON and Markdown outputs must be separate files")
    try:
        baseline = load_baseline(args.baseline_json or PROJECT_ROOT / "docs" / "phase0-baseline.md",
                                 json_format=args.baseline_json is not None)
        report = add_comparison(measure(
            args.mode, python=args.python, desktop_exe=args.desktop_exe, pid=args.pid, cdp_port=args.cdp_port,
            iterations=args.iterations, idle_seconds=args.idle_seconds, settle_seconds=args.settle_seconds,
            startup_timeout=args.startup_timeout,
        ), baseline)
        result = json.dumps(report, default=asdict, indent=2, allow_nan=False) + "\n"
        if args.json_out:
            args.json_out.write_text(result, encoding="utf-8")
        else:
            print(result, end="")
        if args.markdown_out:
            args.markdown_out.write_text(render_markdown(report), encoding="utf-8")
    except (OSError, ValueError, RuntimeError, KeyError, HTTPException) as error:
        parser.exit(1, f"Benchmark failed: {error}\n")
    return 2 if args.fail_on_gate and report["overall"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
