"""Task polling, streaming progress events, and SMS challenge handling."""

from __future__ import annotations

import os
import sys
import time
from typing import Any, TextIO

from .protocol import CliError, ExitCode
from .render import OutputRenderer, _ANSI_ESCAPE, _task_status, display_width, truncate_display
from .transport import CliTransport, api_json


TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


class _TtyProgress:
    def __init__(self, stderr: TextIO) -> None:
        self.stderr = stderr
        self.width = 0

    def _line_limit(self) -> int:
        try:
            columns = os.get_terminal_size(self.stderr.fileno()).columns
        except (AttributeError, OSError, ValueError):
            columns = 79
        return max(0, min(78, columns - 1))

    def show(self, status: str, progress: Any, message: Any, detail_message: Any) -> None:
        try:
            percent = round(min(100, max(0, float(progress))))
        except (TypeError, ValueError, OverflowError):
            percent = 0
        messages = []
        for value in (message, detail_message):
            text = _ANSI_ESCAPE.sub("", str(value or ""))
            text = " ".join("".join(char for char in text if char.isprintable() or char.isspace()).split())
            if text and text not in messages:
                messages.append(text)
        label = " · ".join(messages) or _task_status(status)
        limit = self._line_limit()
        bar_width = min(16, max(0, limit - 8))
        filled = round(bar_width * percent / 100)
        bar = f"[{'█' * filled}{'░' * (bar_width - filled)}] " if bar_width else ""
        line = truncate_display(f"{bar}{percent:3d}% {label}", limit)
        width = display_width(line)
        self.stderr.write("\r" + line + " " * max(0, self.width - width))
        self.stderr.flush()
        self.width = width

    def clear(self) -> None:
        if self.width:
            self.stderr.write("\r" + " " * self.width + "\r")
            self.stderr.flush()
            self.width = 0

    def finish(self, message: str) -> None:
        self.clear()
        self.stderr.write(truncate_display(message, self._line_limit()) + "\n")
        self.stderr.flush()


def extract_task_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    task = payload.get("task")
    if isinstance(task, dict) and isinstance(task.get("id"), str) and task["id"]:
        return task["id"]
    task_id = payload.get("task_id")
    if isinstance(task_id, str) and task_id:
        return task_id
    return None


def fetch_task(transport: CliTransport, task_id: str) -> dict[str, Any]:
    resp = transport.request("GET", f"/api/v1/tasks/{task_id}", timeout=10.0)
    if resp.status == 200:
        payload = resp.json()
        if isinstance(payload, dict) and isinstance(payload.get("task"), dict):
            return payload["task"]
    if resp.status == 404:
        # Fallback for older sidecar servers that only expose GET /api/v1/tasks.
        listing = api_json(transport, "GET", "/api/v1/tasks", timeout=10.0)
        for item in listing.get("tasks") or ():
            if isinstance(item, dict) and item.get("id") == task_id:
                return item
        raise CliError(
            f"任务不存在：{task_id}",
            code="task_not_found",
            exit_code=ExitCode.NOT_FOUND,
            http_status=404,
        )
    raise CliError(
        resp.detail(),
        code="task_query_failed",
        exit_code=ExitCode.RUNTIME_ERROR,
        http_status=resp.status,
    )


def _check_challenge(transport: CliTransport) -> dict[str, Any] | None:
    try:
        resp = transport.request("GET", "/api/v1/auth/challenge", timeout=5.0)
        if resp.status != 200:
            return None
        payload = resp.json()
        challenge = payload.get("challenge") if isinstance(payload, dict) else None
        return challenge if isinstance(challenge, dict) and challenge.get("id") else None
    except Exception:
        return None


def _handle_tty_challenge(transport: CliTransport, challenge: dict[str, Any], stderr) -> bool:
    challenge_id = str(challenge["id"])
    system = str(challenge.get("system") or "CAS")
    message = str(challenge.get("message") or "需要短信动态码")
    stderr.write(f"\n[{system}] {message} (challenge_id={challenge_id})\n")
    stderr.write("按 Enter 发送短信动态码，或输入 6 位动态码直接验证，输入 q 取消: ")
    stderr.flush()
    try:
        line = input().strip()
    except EOFError:
        api_json(transport, "POST", f"/api/v1/auth/challenge/{challenge_id}/cancel")
        return False
    if line.lower() == "q":
        api_json(transport, "POST", f"/api/v1/auth/challenge/{challenge_id}/cancel")
        return False
    if line == "":
        api_json(transport, "POST", f"/api/v1/auth/challenge/{challenge_id}/send")
        stderr.write("已请求发送短信动态码，请输入 6 位动态码（输入 q 取消）: ")
        stderr.flush()
        try:
            code = input().strip()
        except EOFError:
            api_json(transport, "POST", f"/api/v1/auth/challenge/{challenge_id}/cancel")
            return False
        if code.lower() == "q":
            api_json(transport, "POST", f"/api/v1/auth/challenge/{challenge_id}/cancel")
            return False
        api_json(
            transport,
            "POST",
            f"/api/v1/auth/challenge/{challenge_id}/verify",
            json_body={"code": code},
        )
        return True
    api_json(
        transport,
        "POST",
        f"/api/v1/auth/challenge/{challenge_id}/verify",
        json_body={"code": line},
    )
    return True


def wait_for_task(
    transport: CliTransport,
    task_id: str,
    *,
    timeout: float = 600.0,
    poll_interval: float = 0.5,
    stream: bool = False,
    renderer: OutputRenderer | None = None,
    non_interactive: bool = False,
) -> dict[str, Any]:
    """Poll a task until terminal status, optionally streaming progress events."""
    deadline = time.monotonic() + max(0.5, float(timeout))
    interval = max(0.05, float(poll_interval))
    last_signature: tuple[Any, ...] | None = None
    seen_logs = 0
    handled_challenges: set[str] = set()
    interactive = (not non_interactive) and bool(getattr(sys.stdin, "isatty", lambda: False)())
    tty = None
    if (
        renderer is not None and not stream and renderer.format == "text" and not non_interactive
        and getattr(renderer.stderr, "isatty", lambda: False)()
    ):
        tty = _TtyProgress(renderer.stderr)

    try:
        while True:
            task = fetch_task(transport, task_id)
            status = str(task.get("status") or "")
            progress = task.get("progress")
            message = task.get("message")
            detail_progress = task.get("detail_progress")
            detail_message = task.get("detail_message")

            signature = (status, progress, message, detail_progress, detail_message)
            if signature != last_signature:
                if stream and renderer is not None:
                    renderer.emit_event(
                        {
                            "event": "task.progress",
                            "task_id": task_id,
                            "status": status,
                            "progress": progress,
                            "message": message,
                            "detail_progress": detail_progress,
                            "detail_message": detail_message,
                        },
                        to_stdout=(renderer.format == "jsonl"),
                    )
                elif tty is not None and status not in TERMINAL_STATUSES:
                    tty.show(status, progress, message, detail_message)
                last_signature = signature

            logs = task.get("logs")
            if stream and renderer is not None and isinstance(logs, list) and len(logs) > seen_logs:
                for entry in logs[seen_logs:]:
                    renderer.emit_event(
                        {"event": "task.log", "task_id": task_id, "entry": entry},
                        to_stdout=(renderer.format == "jsonl"),
                    )
                seen_logs = len(logs)

            if status in TERMINAL_STATUSES:
                if tty is not None:
                    tty.finish("任务" + _task_status(status))
                if status == "succeeded":
                    return task
                err_msg = str(task.get("error") or task.get("message") or f"任务未成功结束（{status}）")
                raise CliError(
                    err_msg,
                    code="task_cancelled" if status == "cancelled" else "task_failed",
                    exit_code=ExitCode.TASK_FAILED,
                    details={"task": task},
                )

            # Check for pending CAS SMS verification challenge.
            challenge = _check_challenge(transport)
            if challenge is not None:
                cid = str(challenge["id"])
                if interactive and cid not in handled_challenges:
                    handled_challenges.add(cid)
                    stderr = renderer.stderr if renderer is not None else sys.stderr
                    if tty is not None:
                        tty.finish("任务暂停，等待短信验证")
                        last_signature = None
                    try:
                        _handle_tty_challenge(transport, challenge, stderr)
                    except CliError:
                        handled_challenges.discard(cid)
                elif not interactive:
                    if tty is not None:
                        tty.finish("任务需要短信验证")
                    hint = (
                        f"运行 `python cli.py auth challenge send {cid}` 后再运行 "
                        f"`python cli.py auth challenge verify {cid} --code <6位验证码>`"
                        if transport.mode != "embedded"
                        else "请先运行 `python cli.py daemon start` 启动守护进程后重试，或在交互终端完成短信验证"
                    )
                    raise CliError(
                        "登录需要短信动态码验证",
                        code="sms_challenge_required",
                        exit_code=ExitCode.AUTH_ERROR,
                        hint=hint,
                        details={"task_id": task_id, "challenge": challenge},
                    )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if tty is not None:
                    tty.finish("等待任务超时")
                raise CliError(
                    f"等待任务超时（{timeout:g}s）：{task_id}",
                    code="task_timeout",
                    exit_code=ExitCode.TIMEOUT,
                    hint=f"可使用 `python cli.py tasks get {task_id}` 或 `python cli.py tasks wait {task_id}` 继续跟踪",
                    details={"task": task},
                )
            time.sleep(min(interval, remaining))
    finally:
        if tty is not None:
            tty.clear()


def handle_task_response(
    transport: CliTransport,
    payload: Any,
    *,
    wait: bool,
    timeout: float,
    poll_interval: float,
    stream: bool,
    renderer: OutputRenderer | None,
    non_interactive: bool,
) -> Any:
    """Enforce embedded wait invariant and optionally wait for task completion."""
    task_id = extract_task_id(payload)
    if task_id is None:
        return payload
    if not wait:
        if transport.mode == "embedded":
            raise CliError(
                "Embedded 模式下不支持 --no-wait（进程退出会终止后台任务）",
                code="embedded_no_wait_unsupported",
                exit_code=ExitCode.INVALID_USAGE,
                hint="请先运行 `python cli.py daemon start` 后使用 --no-wait，或移除 --no-wait 等待任务完成",
            )
        return payload
    final_task = wait_for_task(
        transport,
        task_id,
        timeout=timeout,
        poll_interval=poll_interval,
        stream=stream,
        renderer=renderer,
        non_interactive=non_interactive,
    )
    if isinstance(payload, dict):
        return {**payload, "task": final_task, "waited": True}
    return {"ok": True, "task": final_task, "waited": True}
