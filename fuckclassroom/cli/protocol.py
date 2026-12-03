"""CLI protocol: exit codes, structured errors, envelopes, and redaction."""

from __future__ import annotations

from enum import IntEnum
import re
from typing import Any, Iterable


CLI_SCHEMA_VERSION = 1

_PLUGIN_PATH_RE = re.compile(r"^/api/v1/plugins/([a-z][a-z0-9_-]{1,63})(?:/|$)")
_AUTH_CONFLICT_MARKERS = (
    "请先登录",
    "请重新登录",
    "会话可能已失效",
    "会话已失效",
    "会话失效",
    "短信动态码",
    "验证码",
    "未登录",
    "login",
    "session",
)
_SENSITIVE_KEY_MARKERS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "cookie",
    "authorization",
    "credential",
)


class ExitCode(IntEnum):
    OK = 0
    RUNTIME_ERROR = 1
    INVALID_USAGE = 2
    AUTH_ERROR = 3
    NOT_FOUND = 4
    CONFLICT = 5
    UPSTREAM_ERROR = 6
    TASK_FAILED = 7
    TIMEOUT = 8
    INTERRUPTED = 130


EXIT_CODE_DESCRIPTIONS: dict[int, str] = {
    int(ExitCode.OK): "Success",
    int(ExitCode.RUNTIME_ERROR): "Unexpected runtime or local I/O error",
    int(ExitCode.INVALID_USAGE): "Invalid CLI arguments, JSON payload, or request parameters",
    int(ExitCode.AUTH_ERROR): "Authentication required, invalid credentials, or expired session",
    int(ExitCode.NOT_FOUND): "Target resource, task, file, or endpoint not found",
    int(ExitCode.CONFLICT): "State conflict, busy lock, plugin disabled, or precondition failed",
    int(ExitCode.UPSTREAM_ERROR): "Upstream platform, registry, AI service, or network error",
    int(ExitCode.TASK_FAILED): "Background task failed or was cancelled while waiting",
    int(ExitCode.TIMEOUT): "Operation, task wait, or daemon startup timed out",
    int(ExitCode.INTERRUPTED): "Interrupted by user signal (SIGINT)",
}


class CliError(Exception):
    """Structured error carrying deterministic exit code and actionable hint."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "runtime_error",
        exit_code: ExitCode = ExitCode.RUNTIME_ERROR,
        http_status: int | None = None,
        hint: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.exit_code = ExitCode(exit_code)
        self.http_status = http_status
        self.hint = hint
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "exit_code": int(self.exit_code),
        }
        if self.http_status is not None:
            payload["http_status"] = self.http_status
        if self.hint:
            payload["hint"] = self.hint
        if self.details is not None:
            payload["details"] = redact_sensitive(self.details)
        return payload


def extract_plugin_id(path: str) -> str | None:
    match = _PLUGIN_PATH_RE.match(path or "")
    return match.group(1) if match else None


def redact_sensitive(value: Any) -> Any:
    """Recursively mask sensitive fields before emitting diagnostics."""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key).lower()
            if any(marker in key_text for marker in _SENSITIVE_KEY_MARKERS):
                if isinstance(item, str) and item:
                    result[key] = "***"
                elif item is None or item == "":
                    result[key] = item
                else:
                    result[key] = "***"
            else:
                result[key] = redact_sensitive(item)
        return result
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, tuple):
        return [redact_sensitive(item) for item in value]
    return value


def classify_http_error(
    status: int,
    detail: str,
    *,
    path: str = "",
    enabled_plugins: Iterable[str] | None = None,
) -> CliError:
    """Map an HTTP error response from the runtime into a structured CliError."""
    message = (detail or "").strip() or f"HTTP {status}"
    lowered = message.lower()

    if status in (400, 422):
        return CliError(
            message,
            code="invalid_request",
            exit_code=ExitCode.INVALID_USAGE,
            http_status=status,
        )

    if status in (401, 403):
        return CliError(
            message,
            code="auth_error",
            exit_code=ExitCode.AUTH_ERROR,
            http_status=status,
            hint="检查会话令牌或重新登录后重试",
        )

    if status == 404:
        plugin_id = extract_plugin_id(path)
        if plugin_id is not None and enabled_plugins is not None and plugin_id not in set(enabled_plugins):
            return CliError(
                f"插件未启用或未安装：{plugin_id}",
                code="plugin_not_enabled",
                exit_code=ExitCode.CONFLICT,
                http_status=status,
                hint=f"运行 `python cli.py plugins enable {plugin_id}` 或 `python cli.py plugins registry install {plugin_id}`",
                details={"plugin_id": plugin_id},
            )
        return CliError(
            message,
            code="not_found",
            exit_code=ExitCode.NOT_FOUND,
            http_status=status,
        )

    if status == 409:
        if any(marker in message or marker in lowered for marker in _AUTH_CONFLICT_MARKERS):
            return CliError(
                message,
                code="auth_required",
                exit_code=ExitCode.AUTH_ERROR,
                http_status=status,
                hint="请检查统一登录凭据或执行对应系统的 login / verify 命令",
            )
        return CliError(
            message,
            code="conflict",
            exit_code=ExitCode.CONFLICT,
            http_status=status,
        )

    if status == 429:
        return CliError(
            message,
            code="rate_limited",
            exit_code=ExitCode.CONFLICT,
            http_status=status,
            hint="当前任务数过多或请求过于频繁，请稍后重试",
        )

    if status in (502, 503, 504):
        return CliError(
            message,
            code="upstream_error",
            exit_code=ExitCode.UPSTREAM_ERROR,
            http_status=status,
            hint="请检查网络连接、Hy2/WebVPN 设置或上游平台状态后重试",
        )

    return CliError(
        message,
        code="runtime_error",
        exit_code=ExitCode.RUNTIME_ERROR,
        http_status=status,
    )


def success_envelope(command: str, data: Any, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "command": command,
        "data": data,
        "meta": meta or {},
    }


def error_envelope(command: str, error: CliError, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "command": command,
        "error": error.to_dict(),
        "meta": meta or {},
    }
