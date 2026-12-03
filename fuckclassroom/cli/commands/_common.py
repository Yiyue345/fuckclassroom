"""Shared CLI command context and argument helpers."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import getpass
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable, Mapping

from ..protocol import CliError, ExitCode
from ..render import OutputRenderer
from ..tasks import handle_task_response
from ..transport import CliRuntimeOptions, CliTransport, api_json


@dataclass(slots=True)
class CommandContext:
    args: argparse.Namespace
    options: CliRuntimeOptions
    renderer: OutputRenderer
    parser: argparse.ArgumentParser
    command_path: str
    non_interactive: bool
    transport: CliTransport | None = None

    def require_transport(self) -> CliTransport:
        if self.transport is None:
            raise CliError(
                "当前命令缺少运行时连接",
                code="transport_unavailable",
                exit_code=ExitCode.RUNTIME_ERROR,
            )
        return self.transport


@dataclass(frozen=True, slots=True)
class CommandResult:
    data: Any
    raw_text: str | None = None
    mode_override: str | None = None


CommandHandler = Callable[[CommandContext], Any]


def set_command_meta(
    parser: argparse.ArgumentParser,
    handler: CommandHandler,
    *,
    needs_transport: bool = True,
    plugin_dependency: str | None = None,
    supports_wait: bool = False,
) -> None:
    parser.set_defaults(
        _handler=handler,
        _needs_transport=needs_transport,
        _plugin_dependency=plugin_dependency,
        _supports_wait=supports_wait,
    )


def add_wait_arguments(
    parser: argparse.ArgumentParser,
    *,
    default_timeout: float = 600.0,
) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--wait",
        dest="wait",
        action="store_true",
        default=True,
        help="等待后台任务完成（默认启用）",
    )
    group.add_argument(
        "--no-wait",
        dest="wait",
        action="store_false",
        help="立即返回 task_id 不等待（仅 Daemon/Remote 模式支持）",
    )
    parser.add_argument(
        "--task-timeout",
        dest="task_timeout",
        type=float,
        default=default_timeout,
        help=f"等待后台任务超时秒数（默认 {int(default_timeout)}）",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=0.5,
        help="任务轮询间隔秒数（默认 0.5）",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        default=False,
        help="等待任务期间以 NDJSON 流式输出进度与日志事件",
    )
    parser.set_defaults(_supports_wait=True)


def add_confirm_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        default=False,
        help="确认执行破坏性/删除操作",
    )


def require_confirm(args: argparse.Namespace, action_description: str) -> None:
    if not getattr(args, "yes", False):
        raise CliError(
            f"执行「{action_description}」需要显式传入 --yes 确认",
            code="confirmation_required",
            exit_code=ExitCode.INVALID_USAGE,
            hint="在命令中追加 --yes 后重试",
        )


def ensure_wait_allowed(transport: CliTransport, wait: bool) -> None:
    if not wait and transport.mode == "embedded":
        raise CliError(
            "Embedded 模式下不支持 --no-wait（进程退出会终止后台任务）",
            code="embedded_no_wait_unsupported",
            exit_code=ExitCode.INVALID_USAGE,
            hint="请先运行 `python cli.py daemon start` 后使用 --no-wait，或移除 --no-wait 等待任务完成",
        )


def run_task_command(
    ctx: CommandContext,
    method: str,
    path: str,
    *,
    query: Mapping[str, Any] | None = None,
    json_body: Any = None,
    form_body: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    transport = ctx.require_transport()
    wait = bool(getattr(ctx.args, "wait", True))
    ensure_wait_allowed(transport, wait)
    payload = api_json(
        transport,
        method,
        path,
        query=query,
        json_body=json_body,
        form_body=form_body,
        headers=headers,
    )
    return handle_task_response(
        transport,
        payload,
        wait=wait,
        timeout=float(getattr(ctx.args, "task_timeout", 600.0)),
        poll_interval=float(getattr(ctx.args, "poll_interval", 0.5)),
        stream=bool(getattr(ctx.args, "stream", False)),
        renderer=ctx.renderer,
        non_interactive=ctx.non_interactive,
    )


def read_json_arg(raw: str | None, *, label: str = "JSON") -> Any:
    if raw is None:
        return None
    text = raw.strip()
    if text == "-":
        source = sys.stdin.read()
    elif text.startswith("@") and len(text) > 1:
        file_path = Path(text[1:])
        try:
            source = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CliError(
                f"无法读取 {label} 文件：{file_path} ({exc})",
                code="invalid_json_file",
                exit_code=ExitCode.INVALID_USAGE,
            ) from exc
    else:
        source = raw
    try:
        return json.loads(source)
    except ValueError as exc:
        raise CliError(
            f"{label} 格式无效：{exc}",
            code="invalid_json",
            exit_code=ExitCode.INVALID_USAGE,
        ) from exc


def parse_key_value_pairs(items: list[str] | None, *, label: str = "参数") -> dict[str, str]:
    result: dict[str, str] = {}
    for entry in items or ():
        if "=" not in entry:
            raise CliError(
                f"{label} 必须为 key=value 格式：{entry}",
                code="invalid_kv_pair",
                exit_code=ExitCode.INVALID_USAGE,
            )
        key, value = entry.split("=", 1)
        key = key.strip()
        if not key:
            raise CliError(
                f"{label} 键名不能为空：{entry}",
                code="invalid_kv_pair",
                exit_code=ExitCode.INVALID_USAGE,
            )
        result[key] = value
    return result


def read_secret_arg(
    *,
    value: str | None = None,
    from_stdin: bool = False,
    env_var: str | None = None,
    prompt: str = "Password: ",
    non_interactive: bool = False,
) -> str:
    if from_stdin:
        secret = sys.stdin.readline().rstrip("\r\n")
        if not secret:
            raise CliError(
                "标准输入中未读取到密码",
                code="missing_secret",
                exit_code=ExitCode.INVALID_USAGE,
            )
        return secret
    if env_var:
        secret = os.getenv(env_var, "")
        if not secret:
            raise CliError(
                f"环境变量 {env_var} 未设置或为空",
                code="missing_secret",
                exit_code=ExitCode.INVALID_USAGE,
            )
        return secret
    if value is not None:
        if not value:
            raise CliError(
                "密码不能为空",
                code="missing_secret",
                exit_code=ExitCode.INVALID_USAGE,
            )
        return value
    if non_interactive or not bool(getattr(sys.stdin, "isatty", lambda: False)()):
        raise CliError(
            "非交互模式下必须通过 --password-stdin、--password-env 或 --password 提供密码",
            code="missing_secret",
            exit_code=ExitCode.INVALID_USAGE,
            hint="推荐使用 `--password-env <ENV_VAR>` 或 `--password-stdin` 避免命令行泄露密码",
        )
    secret = getpass.getpass(prompt)
    if not secret:
        raise CliError(
            "密码不能为空",
            code="missing_secret",
            exit_code=ExitCode.INVALID_USAGE,
        )
    return secret
