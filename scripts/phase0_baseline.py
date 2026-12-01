"""Measure the FuckClassroom 0.2.0 web baseline on Windows."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Sequence, TypedDict


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASELINE_VERSION = "0.2.0"
HOST = "127.0.0.1"
ROUTES = ("/tasks", "/settings", "/plugins", "/accounts")
SETTLE_SECONDS = 3
STARTUP_TIMEOUT = 60
HTTP_TIMEOUT = 5
LISTENING = re.compile(rb"Uvicorn running on http://127\.0\.0\.1:(\d+) \(")


@dataclass(frozen=True)
class ProcessMemory:
    pid: int
    parent_pid: int
    name: str
    working_set_bytes: int
    private_bytes: int


class TreeMemory(TypedDict):
    working_set_bytes: int
    private_bytes: int
    processes: list[ProcessMemory]


class RouteLatency(TypedDict):
    p50: float
    p95: float
    max: float


@dataclass(frozen=True)
class Baseline:
    app_version: str
    measured_at_utc: str
    platform: str
    python: str
    root_pid: int
    iterations: int
    settle_seconds: float
    idle_seconds: float
    idle_elapsed_seconds: float
    cold_start_ms: float
    idle_memory_tree: TreeMemory
    idle_cpu_percent: float
    route_latency_ms: dict[str, RouteLatency]
    baseline_version: str = BASELINE_VERSION


def percentile(samples: Sequence[float], quantile: float) -> float:
    """Linearly interpolate at the rank (n - 1) × quantile."""
    if not samples:
        raise ValueError("percentile requires at least one sample")
    if not 0 <= quantile <= 1:
        raise ValueError("quantile must be between 0 and 1")
    ordered = sorted(samples)
    rank = (len(ordered) - 1) * quantile
    lower = math.floor(rank)
    return ordered[lower] + (ordered[math.ceil(rank)] - ordered[lower]) * (rank - lower)


def aggregate_tree_memory(processes: Sequence[ProcessMemory]) -> TreeMemory:
    """Sum one memory sample per member of the job, including the root."""
    return {
        "working_set_bytes": sum(process.working_set_bytes for process in processes),
        "private_bytes": sum(process.private_bytes for process in processes),
        "processes": sorted(processes, key=lambda process: process.pid),
    }


def render_markdown(report: Baseline) -> str:
    memory = report.idle_memory_tree
    lines = [
        f"# FuckClassroom {report.baseline_version} performance baseline",
        "",
        f"Measured {report.app_version} on {report.platform} at {report.measured_at_utc}.",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Cold start to HTTP 200 on `{ROUTES[0]}` | {report.cold_start_ms:.2f} ms |",
        f"| Idle tree working set | {memory['working_set_bytes'] / 2**20:.2f} MiB |",
        f"| Idle tree private bytes | {memory['private_bytes'] / 2**20:.2f} MiB |",
        f"| Idle tree CPU (100% = one logical core) | {report.idle_cpu_percent:.2f}% |",
        "",
        f"Clean app data, {report.settle_seconds:g} s settling, "
        f"{report.idle_elapsed_seconds:.3f} s of idle CPU sampling.",
        "",
        f"HTTP GET latency through response-body completion ({report.iterations} per route).",
        "",
        "| Route | P50 (ms) | P95 (ms) | Max (ms) |",
        "| --- | ---: | ---: | ---: |",
    ]
    for route, latency in report.route_latency_ms.items():
        lines.append(
            f"| `{route}` | {latency['p50']:.2f} | {latency['p95']:.2f} | {latency['max']:.2f} |"
        )
    lines.extend([
        "",
        f"Idle process tree rooted at PID {report.root_pid}.",
        "",
        "| PID | Parent PID | Process | Working set (MiB) | Private bytes (MiB) |",
        "| ---: | ---: | --- | ---: | ---: |",
    ])
    for process in memory["processes"]:
        name = process.name.replace("|", r"\|")
        lines.append(
            f"| {process.pid} | {process.parent_pid} | {name} | "
            f"{process.working_set_bytes / 2**20:.2f} | {process.private_bytes / 2**20:.2f} |"
        )
    return "\n".join(lines) + "\n"


class ProcessEntry(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
        ("default_heap", ct.c_size_t), ("module_id", wt.DWORD), ("threads", wt.DWORD),
        ("parent_pid", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
        ("name", wt.WCHAR * wt.MAX_PATH),
    ]


class ThreadEntry(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("usage", wt.DWORD), ("tid", wt.DWORD), ("pid", wt.DWORD),
        ("base_priority", wt.LONG), ("delta_priority", wt.LONG), ("flags", wt.DWORD),
    ]


class MemoryCounters(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("page_fault_count", wt.DWORD),
        ("peak_working_set", ct.c_size_t), ("working_set", ct.c_size_t),
        ("peak_paged_pool", ct.c_size_t), ("paged_pool", ct.c_size_t),
        ("peak_non_paged_pool", ct.c_size_t), ("non_paged_pool", ct.c_size_t),
        ("pagefile", ct.c_size_t), ("peak_pagefile", ct.c_size_t),
        ("private_bytes", ct.c_size_t),
    ]


class JobBasicLimits(ct.Structure):
    _fields_ = [
        ("process_time_limit", ct.c_int64), ("job_time_limit", ct.c_int64),
        ("limit_flags", wt.DWORD), ("min_working_set", ct.c_size_t),
        ("max_working_set", ct.c_size_t), ("active_process_limit", wt.DWORD),
        ("affinity", ct.c_size_t), ("priority_class", wt.DWORD),
        ("scheduling_class", wt.DWORD),
    ]


class JobExtendedLimits(ct.Structure):
    _fields_ = [
        ("basic", JobBasicLimits), ("io_counters", ct.c_uint64 * 6),
        ("process_memory_limit", ct.c_size_t), ("job_memory_limit", ct.c_size_t),
        ("peak_process_memory", ct.c_size_t), ("peak_job_memory", ct.c_size_t),
    ]


class JobAccounting(ct.Structure):
    _fields_ = [
        ("user_time", ct.c_int64), ("kernel_time", ct.c_int64),
        ("period_user_time", ct.c_int64), ("period_kernel_time", ct.c_int64),
        ("page_faults", wt.DWORD), ("total_processes", wt.DWORD),
        ("active_processes", wt.DWORD), ("terminated_processes", wt.DWORD),
    ]


class WindowsJob:
    """Keep the benchmark processes together from launch through cleanup."""

    CREATE_SUSPENDED = 0x00000004
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JOB_BASIC_ACCOUNTING_INFORMATION = 1
    JOB_BASIC_PROCESS_ID_LIST = 3
    JOB_EXTENDED_LIMIT_INFORMATION = 9
    TH32CS_SNAPPROCESS = 0x00000002
    TH32CS_SNAPTHREAD = 0x00000004
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001
    SYNCHRONIZE = 0x00100000
    THREAD_SUSPEND_RESUME = 0x0002
    ERROR_NO_MORE_FILES = 18
    ERROR_MORE_DATA = 234
    ERROR_INVALID_PARAMETER = 87
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 258

    def __init__(self) -> None:
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": (wt.HANDLE, wt.LPVOID, wt.LPCWSTR),
            "SetInformationJobObject": (wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD),
            "QueryInformationJobObject": (
                wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD, wt.LPVOID,
            ),
            "AssignProcessToJobObject": (wt.BOOL, wt.HANDLE, wt.HANDLE),
            "IsProcessInJob": (wt.BOOL, wt.HANDLE, wt.HANDLE, ct.POINTER(wt.BOOL)),
            "TerminateJobObject": (wt.BOOL, wt.HANDLE, wt.UINT),
            "CreateToolhelp32Snapshot": (wt.HANDLE, wt.DWORD, wt.DWORD),
            "Process32FirstW": (wt.BOOL, wt.HANDLE, ct.POINTER(ProcessEntry)),
            "Process32NextW": (wt.BOOL, wt.HANDLE, ct.POINTER(ProcessEntry)),
            "Thread32First": (wt.BOOL, wt.HANDLE, ct.POINTER(ThreadEntry)),
            "Thread32Next": (wt.BOOL, wt.HANDLE, ct.POINTER(ThreadEntry)),
            "OpenProcess": (wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD),
            "OpenThread": (wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD),
            "ResumeThread": (wt.DWORD, wt.HANDLE),
            "WaitForSingleObject": (wt.DWORD, wt.HANDLE, wt.DWORD),
            "K32GetProcessMemoryInfo": (wt.BOOL, wt.HANDLE, ct.POINTER(MemoryCounters), wt.DWORD),
            "CloseHandle": (wt.BOOL, wt.HANDLE),
        }
        for name, (result, *parameters) in signatures.items():
            function = getattr(self.kernel, name)
            function.restype = result
            function.argtypes = parameters
        self.handle = None
        self.process: subprocess.Popen[bytes] | None = None
        self.assigned = False

    def __enter__(self) -> WindowsJob:
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        limits = JobExtendedLimits()
        limits.basic.limit_flags = self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(
            self.handle, self.JOB_EXTENDED_LIMIT_INFORMATION, ct.byref(limits), ct.sizeof(limits)
        ):
            error = ct.WinError(ct.get_last_error())
            self.kernel.CloseHandle(self.handle)
            raise error
        return self

    def __exit__(self, *_exc: object) -> None:
        try:
            if self.assigned:
                self.terminate_tree()
            elif self.process is not None:
                self.process.kill()
            if self.process is not None:
                self.process.wait(timeout=10)
        finally:
            self.kernel.CloseHandle(self.handle)

    def terminate_tree(self) -> None:
        with ExitStack() as handles:
            members = []
            for pid in self.member_pids():
                access = self.SYNCHRONIZE | self.PROCESS_QUERY_LIMITED_INFORMATION
                handle = self.kernel.OpenProcess(access, False, pid)
                if not handle:
                    error = ct.get_last_error()
                    if error == self.ERROR_INVALID_PARAMETER:
                        continue  # The process already exited.
                    raise ct.WinError(error)
                handles.callback(self.kernel.CloseHandle, handle)
                if self.contains(handle):
                    members.append(handle)

            if not self.kernel.TerminateJobObject(self.handle, 1):
                raise ct.WinError(ct.get_last_error())
            deadline = time.monotonic() + 10
            # The job's active count can reach zero before process handles are signaled.
            for handle in members:
                remaining_ms = max(0, math.ceil((deadline - time.monotonic()) * 1000))
                result = self.kernel.WaitForSingleObject(handle, remaining_ms)
                if result == self.WAIT_TIMEOUT:
                    raise TimeoutError("timed out waiting for a benchmark process to exit")
                if result != self.WAIT_OBJECT_0:
                    raise ct.WinError(ct.get_last_error())
            while self.accounting().active_processes:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for the benchmark job to exit")
                time.sleep(0.02)

    def contains(self, process_handle: int) -> bool:
        member = wt.BOOL()
        if not self.kernel.IsProcessInJob(process_handle, self.handle, ct.byref(member)):
            raise ct.WinError(ct.get_last_error())
        return bool(member.value)

    def launch(self, python: str, app_dir: Path, log_path: Path) -> subprocess.Popen[bytes]:
        env = {
            key: value for key, value in os.environ.items()
            if not key.upper().startswith(("FUCKCLASSROOM_", "PYTHON", "UVICORN_"))
        }
        env.update(FUCKCLASSROOM_HOST=HOST, FUCKCLASSROOM_PORT="0")
        with log_path.open("wb") as log:
            self.process = subprocess.Popen(
                [python, "-E", "-s", "-B", "-u", str(app_dir / "main.py")],
                cwd=app_dir, env=env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, creationflags=self.CREATE_SUSPENDED,
            )

        # Assign the root before it can start the venv interpreter or any workers.
        pid = self.process.pid
        access = self.PROCESS_SET_QUOTA | self.PROCESS_TERMINATE
        handle = self.kernel.OpenProcess(access, False, pid)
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

    def resume_primary_thread(self, pid: int) -> None:
        snapshot = self.snapshot(self.TH32CS_SNAPTHREAD)
        try:
            entry = ThreadEntry(size=ct.sizeof(ThreadEntry))
            found = self.kernel.Thread32First(snapshot, ct.byref(entry))
            while found:
                if entry.pid == pid:
                    thread = self.kernel.OpenThread(self.THREAD_SUSPEND_RESUME, False, entry.tid)
                    if not thread:
                        raise ct.WinError(ct.get_last_error())
                    try:
                        count = self.kernel.ResumeThread(thread)
                        if count == 0xFFFFFFFF:
                            raise ct.WinError(ct.get_last_error())
                        if count != 1:
                            raise RuntimeError(f"unexpected suspend count for PID {pid}: {count}")
                    finally:
                        self.kernel.CloseHandle(thread)
                    return
                found = self.kernel.Thread32Next(snapshot, ct.byref(entry))
            error = ct.get_last_error()
            if error != self.ERROR_NO_MORE_FILES:
                raise ct.WinError(error)
            raise RuntimeError(f"cannot find the primary thread for PID {pid}")
        finally:
            self.kernel.CloseHandle(snapshot)

    def snapshot(self, flags: int) -> int:
        handle = self.kernel.CreateToolhelp32Snapshot(flags, 0)
        if handle == ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        return handle

    def accounting(self) -> JobAccounting:
        counters = JobAccounting()
        if not self.kernel.QueryInformationJobObject(
            self.handle, self.JOB_BASIC_ACCOUNTING_INFORMATION,
            ct.byref(counters), ct.sizeof(counters), None,
        ):
            raise ct.WinError(ct.get_last_error())
        return counters

    def cpu_seconds(self) -> float:
        # The cumulative job counter includes workers that exited during the window.
        counters = self.accounting()
        return (counters.user_time + counters.kernel_time) / 10_000_000

    def member_pids(self) -> set[int]:
        capacity = 16
        while True:
            class ProcessIdList(ct.Structure):
                _fields_ = [
                    ("assigned", wt.DWORD), ("count", wt.DWORD),
                    ("pids", ct.c_size_t * capacity),
                ]

            members = ProcessIdList()
            if self.kernel.QueryInformationJobObject(
                self.handle, self.JOB_BASIC_PROCESS_ID_LIST,
                ct.byref(members), ct.sizeof(members), None,
            ):
                if members.count == members.assigned:
                    return set(members.pids[:members.count])
            elif ct.get_last_error() != self.ERROR_MORE_DATA:
                raise ct.WinError(ct.get_last_error())
            capacity = max(capacity * 2, members.assigned)

    def process_metadata(self, pids: set[int]) -> dict[int, tuple[int, str]]:
        snapshot = self.snapshot(self.TH32CS_SNAPPROCESS)
        try:
            metadata = {}
            entry = ProcessEntry(size=ct.sizeof(ProcessEntry))
            found = self.kernel.Process32FirstW(snapshot, ct.byref(entry))
            while found:
                if entry.pid in pids:
                    metadata[entry.pid] = (entry.parent_pid, entry.name)
                    if len(metadata) == len(pids):
                        break
                found = self.kernel.Process32NextW(snapshot, ct.byref(entry))
            if not found and ct.get_last_error() != self.ERROR_NO_MORE_FILES:
                raise ct.WinError(ct.get_last_error())
            return metadata
        finally:
            self.kernel.CloseHandle(snapshot)

    def memory(self, root_pid: int) -> TreeMemory:
        # Job membership also preserves descendants whose parent has already exited.
        pids = self.member_pids()
        metadata = self.process_metadata(pids)
        processes = []
        for pid in sorted(pids):
            try:
                if pid not in metadata:
                    raise RuntimeError(f"PID {pid} missing from the process snapshot")
                parent_pid, name = metadata[pid]
                processes.append(self.process_memory(pid, parent_pid, name))
            except (OSError, RuntimeError):
                if pid in self.member_pids():
                    raise
        if not any(process.pid == root_pid for process in processes):
            raise RuntimeError("the root process exited before the idle memory sample")
        return aggregate_tree_memory(processes)

    def process_memory(self, pid: int, parent_pid: int, name: str) -> ProcessMemory:
        handle = self.kernel.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            if not self.contains(handle):
                raise RuntimeError(f"PID {pid} left the benchmark job before sampling")
            counters = MemoryCounters(size=ct.sizeof(MemoryCounters))
            if not self.kernel.K32GetProcessMemoryInfo(handle, ct.byref(counters), counters.size):
                raise ct.WinError(ct.get_last_error())
            return ProcessMemory(pid, parent_pid, name, counters.working_set, counters.private_bytes)
        finally:
            self.kernel.CloseHandle(handle)


def request_page(port: int, route: str, timeout: float = HTTP_TIMEOUT) -> tuple[int, float]:
    started = time.perf_counter()
    connection = HTTPConnection(HOST, port, timeout=timeout)
    try:
        connection.request("GET", route)
        with connection.getresponse() as response:
            response.read()
            return response.status, (time.perf_counter() - started) * 1000
    finally:
        connection.close()


def wait_until_ready(
    process: subprocess.Popen[bytes], startup_log_dir: Path, started: float,
) -> tuple[int, float]:
    deadline = started + STARTUP_TIMEOUT
    port = None
    with ExitStack() as resources:
        log = None
        while time.perf_counter() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"main.py exited before readiness (code {process.returncode})")
            if log is None:
                startup_log = next(startup_log_dir.glob("startup-*.log"), None)
                if startup_log is not None:
                    log = resources.enter_context(startup_log.open("rb"))
            if port is None and log is not None:
                line_start = log.tell()
                while line := log.readline():
                    if not line.endswith(b"\n"):
                        log.seek(line_start)
                        break
                    match = LISTENING.search(line)
                    if match:
                        port = int(match[1])
                        break
                    line_start = log.tell()
            if port is not None:
                try:
                    remaining = deadline - time.perf_counter()
                    if remaining <= 0:
                        break
                    status, _ = request_page(port, ROUTES[0], min(remaining, HTTP_TIMEOUT))
                    if status == 200:
                        return port, (time.perf_counter() - started) * 1000
                except (OSError, HTTPException):
                    pass
            time.sleep(0.025)
    raise TimeoutError(f"main.py did not return HTTP 200 on {ROUTES[0]} within {STARTUP_TIMEOUT}s")


def measure_route(port: int, route: str, iterations: int) -> RouteLatency:
    samples = []
    for _ in range(iterations):
        status, latency_ms = request_page(port, route)
        if status != 200:
            raise RuntimeError(f"GET {route} returned HTTP {status}, expected 200")
        samples.append(latency_ms)
    return {"p50": percentile(samples, 0.5), "p95": percentile(samples, 0.95), "max": max(samples)}


def measure(python: str, iterations: int, idle_seconds: float) -> Baseline:
    with tempfile.TemporaryDirectory(prefix=".phase0-baseline-", dir=PROJECT_ROOT) as directory:
        app_dir = Path(directory)
        # AppConfig derives data_dir from its own source location. Copy the runtime
        # files so both that default and any cwd-relative paths point inside the sandbox.
        shutil.copy2(PROJECT_ROOT / "main.py", app_dir)
        for name in ("fuckclassroom", "static", "templates"):
            shutil.copytree(
                PROJECT_ROOT / name, app_dir / name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
        package = (app_dir / "fuckclassroom" / "__init__.py").read_text(encoding="utf-8")
        version = re.search(r'^__version__ = "([^"]+)"', package, re.MULTILINE)
        if version is None or version[1].split(".dev", 1)[0] != BASELINE_VERSION:
            raise RuntimeError(f"the copied app must be a {BASELINE_VERSION} build")

        log_path = app_dir / "benchmark.log"
        measured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with WindowsJob() as job:
                started = time.perf_counter()
                process = job.launch(python, app_dir, log_path)
                port, cold_start_ms = wait_until_ready(process, app_dir / "data" / "logs", started)
                time.sleep(SETTLE_SECONDS)
                memory = job.memory(process.pid)
                idle_start = time.perf_counter()
                cpu_start = job.cpu_seconds()
                time.sleep(idle_seconds)
                cpu_end = job.cpu_seconds()
                idle_elapsed = time.perf_counter() - idle_start
                cpu_percent = 100 * (cpu_end - cpu_start) / idle_elapsed
                latencies = {route: measure_route(port, route, iterations) for route in ROUTES}
                if process.poll() is not None:
                    raise RuntimeError(f"main.py exited during measurement (code {process.returncode})")
        except (OSError, RuntimeError, HTTPException) as error:
            if log_path.exists():
                with log_path.open("rb") as log:
                    log.seek(max(0, log_path.stat().st_size - 8192))
                    tail = log.read().decode("utf-8", errors="replace").strip()
                if tail:
                    raise RuntimeError(f"{error}\n\nApp log tail:\n{tail}") from error
            raise
        return Baseline(
            app_version=version[1], measured_at_utc=measured_at, platform=platform.platform(),
            python=python, root_pid=process.pid, iterations=iterations,
            settle_seconds=SETTLE_SECONDS, idle_seconds=idle_seconds,
            idle_elapsed_seconds=idle_elapsed, cold_start_ms=cold_start_ms,
            idle_memory_tree=memory, idle_cpu_percent=cpu_percent, route_latency_ms=latencies,
        )


def output_path(value: str) -> Path:
    path = Path(value).resolve()
    # Check both the requested destination and its resolved target.
    requested = Path(os.path.abspath(value))
    for name in ("data", ".git", "fuckclassroom", "main.py"):
        protected = PROJECT_ROOT / name
        for candidate in (path, requested):
            if candidate.is_relative_to(protected) or candidate.is_relative_to(protected.resolve()):
                raise argparse.ArgumentTypeError(f"output path is in a protected location: {value}")
    return path


def write_report(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent,
        prefix=".phase0-report-", delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-json", type=output_path, default="output/phase0-baseline.json")
    parser.add_argument("--output-md", type=output_path, default="output/phase0-baseline.md")
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--idle-seconds", type=float, default=5)
    parser.add_argument("--python", default=sys.executable, help="Python executable with app requirements")
    args = parser.parse_args(argv)
    if args.iterations < 1:
        parser.error("--iterations must be at least 1")
    if not math.isfinite(args.idle_seconds) or args.idle_seconds <= 0:
        parser.error("--idle-seconds must be positive and finite")
    if args.output_json == args.output_md:
        parser.error("JSON and Markdown must have distinct output paths")
    if os.name != "nt":
        parser.error("this baseline uses Windows process metrics and requires Windows")
    python = shutil.which(args.python)
    if python is None:
        parser.error(f"Python executable not found: {args.python}")
    try:
        report = measure(os.path.abspath(python), args.iterations, args.idle_seconds)
        write_report(args.output_json, json.dumps(asdict(report), ensure_ascii=False, indent=2) + "\n")
        write_report(args.output_md, render_markdown(report))
    except (OSError, RuntimeError, HTTPException) as error:
        parser.exit(1, f"Baseline failed: {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Baseline interrupted\n")
    print(f"Wrote {args.output_json} and {args.output_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
