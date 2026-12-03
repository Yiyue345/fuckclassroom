"""Verify first launch and sidecar cleanup for a bundled Windows desktop executable."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Mapping

if __package__:
    from .prepare_desktop_runtime import DEFAULT_OUTPUT, REPO_ROOT, read_manifest, verify_staged_runtime
else:
    from prepare_desktop_runtime import DEFAULT_OUTPUT, REPO_ROOT, read_manifest, verify_staged_runtime


EXE_NAME = "fuckclassroom-desktop.exe"
SYSTEM_ENV = {
    "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
    "COMPUTERNAME", "USERNAME", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
}
CLEAN_PATH = r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem"
POLL_INTERVAL = 0.2
CRASH_TIMEOUT = 5


def build_clean_environment(app_root: Path, source: Mapping[str, str] | None = None) -> dict[str, str]:
    if source is None:
        source = os.environ
    env = {key.upper(): value for key, value in source.items() if key.upper() in SYSTEM_ENV}
    env.update(PATH=CLEAN_PATH, FC_APP_ROOT=str(app_root), FC_RUNTIME_MODE="bundled")
    return env


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


@dataclass(frozen=True)
class Process:
    pid: int
    parent_pid: int
    image: str | None


class WindowsProcesses:
    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
        entry_pointer = ctypes.POINTER(ProcessEntry)
        signatures = {
            "CreateToolhelp32Snapshot": (handle, (dword, dword)),
            "Process32FirstW": (boolean, (handle, entry_pointer)),
            "Process32NextW": (boolean, (handle, entry_pointer)),
            "OpenProcess": (handle, (dword, boolean, dword)),
            "CloseHandle": (boolean, (handle,)),
            "GetExitCodeProcess": (boolean, (handle, ctypes.POINTER(dword))),
            "QueryFullProcessImageNameW": (boolean, (handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword))),
            "TerminateProcess": (boolean, (handle, wintypes.UINT)),
        }
        for name, (result, args) in signatures.items():
            function = getattr(kernel, name)
            function.restype = result
            function.argtypes = args
        self.kernel = kernel

    def snapshot(self) -> list[Process]:
        api = self.kernel
        snapshot = api.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snapshot == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        processes = []
        try:
            entry = ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            buffer = ctypes.create_unicode_buffer(32768)
            has_entry = api.Process32FirstW(snapshot, ctypes.byref(entry))
            while has_entry:
                pid = entry.th32ProcessID
                image = None
                active = True
                process = api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                if process:
                    try:
                        exit_code = wintypes.DWORD()
                        if api.GetExitCodeProcess(process, ctypes.byref(exit_code)):
                            active = exit_code.value == 259  # STILL_ACTIVE
                        size = wintypes.DWORD(len(buffer))
                        if active and api.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                            image = buffer[:size.value]
                    finally:
                        api.CloseHandle(process)
                if active:
                    processes.append(Process(pid, entry.th32ParentProcessID, image))
                has_entry = api.Process32NextW(snapshot, ctypes.byref(entry))
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            api.CloseHandle(snapshot)
        return processes

    def terminate_main(self, pid: int) -> None:
        api = self.kernel
        process = api.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not api.TerminateProcess(process, 1):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            api.CloseHandle(process)


def windows_path(value: str | Path) -> PureWindowsPath:
    path = str(value)
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    return PureWindowsPath(path.removeprefix("\\\\?\\"))


def processes_under(processes: list[Process], directory: Path) -> list[Process]:
    root = windows_path(directory)
    return [process for process in processes if process.image and windows_path(process.image).is_relative_to(root)]


def process_tree(processes: list[Process], roots: set[int]) -> list[Process]:
    children: dict[int, list[int]] = {}
    for process in processes:
        children.setdefault(process.parent_pid, []).append(process.pid)
    seen = set(roots)
    pending = list(roots)
    while pending:
        for pid in children.get(pending.pop(), ()):
            if pid not in seen:
                seen.add(pid)
                pending.append(pid)
    return [process for process in processes if process.pid in seen]


def find_executable(exe: Path | None) -> Path:
    candidates = [exe] if exe is not None else [
        REPO_ROOT / "target/release" / EXE_NAME,
        REPO_ROOT / "apps/desktop/src-tauri/target/release" / EXE_NAME,
    ]
    for path in candidates:
        if path.is_file():
            return path.resolve()
    paths = ", ".join(str(path) for path in candidates)
    raise FileNotFoundError(f"Desktop executable not found ({paths}). Build the release or pass --exe PATH.")


def stage_executable(exe: Path, source_runtime: Path, work: Path, *, strict_bundle: bool = False) -> tuple[Path, dict]:
    for runtime in (exe.parent / "resources/runtime", exe.parent / "runtime"):
        if (runtime / "manifest.json").is_file():
            if strict_bundle:
                try:
                    if not runtime.resolve().is_relative_to(exe.parent.resolve()):
                        raise ValueError(f"Runtime directory resolves outside the executable directory: {runtime}")
                    return exe, verify_staged_runtime(runtime)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise ValueError(f"Invalid adjacent runtime in strict bundle mode: {exc}") from exc
            return exe, read_manifest(runtime)

    if strict_bundle:
        raise FileNotFoundError(
            f"Strict bundle mode requires an adjacent resources/runtime or runtime directory with manifest.json: {exe}"
        )
    manifest = read_manifest(source_runtime)
    staged = work / "installed" / exe.name
    staged.parent.mkdir()
    shutil.copyfile(exe, staged)
    shutil.copytree(source_runtime, staged.parent / "resources/runtime", copy_function=shutil.copyfile)
    return staged, manifest


def completed_startup_log(logs: Path) -> Path | None:
    for path in sorted(logs.glob("startup-*.log")):
        # This message is emitted by Uvicorn after desktop_runtime binds its socket.
        if "Application startup complete." in path.read_text(encoding="utf-8", errors="replace"):
            return path
    return None


def verify_launch(api: WindowsProcesses, process: subprocess.Popen, app_root: Path, stamp: str,
                  timeout: float, report: dict) -> None:
    core = app_root / "environments/core"
    marker = core / ".fc-runtime-stamp.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        exit_code = process.poll()
        if exit_code is not None:
            raise RuntimeError(f"Desktop exited before sidecar startup (exit code {exit_code})")
        if marker.is_file():
            content = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(content, dict) or content.get("stamp") != stamp:
                raise ValueError(f"Runtime stamp does not match manifest.json: {marker}")
            report["checks"]["runtime_stamp"] = True
            log = completed_startup_log(app_root / "logs")
            descendants = process_tree(api.snapshot(), {process.pid})
            venv_python = [entry for entry in processes_under(descendants, core)
                           if windows_path(entry.image).name.lower() == "python.exe"]
            report["checks"]["venv_python"] = bool(venv_python)
            report["checks"]["startup_log"] = log is not None
            if venv_python and log:
                break
        time.sleep(POLL_INTERVAL)
    else:
        raise TimeoutError(f"Sidecar did not finish first launch within {timeout:g} seconds")

    # Windows venv launchers can start the real interpreter from the bundled
    # base Python directory. Track those descendants as well as FC_APP_ROOT.
    sidecar = process_tree(descendants, {entry.pid for entry in venv_python})
    report["sidecar_pids"] = [entry.pid for entry in sidecar]
    report["startup_log"] = str(log)
    if process.poll() is not None:
        raise RuntimeError("Desktop exited before the crash could be simulated")
    deadline = time.monotonic() + CRASH_TIMEOUT
    api.terminate_main(process.pid)
    process.wait(timeout=max(0, deadline - time.monotonic()))
    report["checks"]["main_terminated"] = True
    sidecar_pids = {entry.pid for entry in sidecar}
    while True:
        current = api.snapshot()
        survivors = {entry.pid: entry for entry in processes_under(current, app_root)}
        survivors.update((entry.pid, entry) for entry in process_tree(current, sidecar_pids))
        report["remaining_processes"] = [
            {"pid": entry.pid, "image": entry.image} for entry in survivors.values()
        ]
        if not survivors:
            report["checks"]["no_remaining_processes"] = True
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Processes survived the desktop crash for more than five seconds")
        time.sleep(min(POLL_INTERVAL, remaining))


def verify_bundle(exe: Path | None, runtime: Path, timeout: float, keep_temp: bool,
                  *, strict_bundle: bool = False) -> dict:
    report = {
        "passed": False,
        "checks": dict.fromkeys(("runtime_stamp", "venv_python", "startup_log", "main_terminated",
                                 "no_remaining_processes"), False),
    }
    work = None
    try:
        if os.name != "nt":
            raise RuntimeError("The clean bundle verifier must run on Windows.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("--timeout must be a positive, finite number of seconds")
        source_exe = find_executable(exe)
        work = Path(tempfile.mkdtemp(prefix="fc-clean-bundle-")).resolve()
        app_root = work / "app"
        app_root.mkdir()
        report["app_root"] = str(app_root)
        report["temp_dir"] = str(work)
        staged_exe, manifest = stage_executable(source_exe, runtime, work, strict_bundle=strict_bundle)
        report["exe"] = str(staged_exe)
        report["expected_stamp"] = manifest["stamp"]
        env = build_clean_environment(app_root)
        api = WindowsProcesses()
        desktop_output = work / "desktop-process.log"
        report["desktop_output"] = str(desktop_output)
        with desktop_output.open("wb") as output:
            process = subprocess.Popen(
                [str(staged_exe)], cwd=staged_exe.parent, env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT,
            )
            report["desktop_pid"] = process.pid
            try:
                verify_launch(api, process, app_root, manifest["stamp"], timeout, report)
            finally:
                if process.poll() is None:
                    api.terminate_main(process.pid)
                    process.wait(timeout=CRASH_TIMEOUT)
        report["passed"] = True
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
    finally:
        if work is not None:
            report["temp_kept"] = keep_temp
            if not keep_temp:
                try:
                    shutil.rmtree(work)
                except OSError as exc:
                    report["passed"] = False
                    report["temp_kept"] = work.exists()
                    report["cleanup_error"] = str(exc)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--strict-bundle", action="store_true",
                        help="Validate the runtime next to the executable without staging source resources.")
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args(argv)
    report = verify_bundle(args.exe, args.runtime_dir, args.timeout, args.keep_temp, strict_bundle=args.strict_bundle)
    print(json.dumps(report, indent=2))
    if report["passed"]:
        print("PASS: Bundled sidecar started and no sidecar processes survived the desktop crash.", file=sys.stderr)
        return 0
    print(f"FAIL: {report.get('error') or report['cleanup_error']}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
