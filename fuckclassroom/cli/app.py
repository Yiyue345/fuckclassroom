"""CLI argument parsing, command dispatch, and output."""

from __future__ import annotations

import argparse
from contextlib import nullcontext, redirect_stdout
from contextvars import ContextVar
from dataclasses import dataclass
from inspect import signature
import os
from pathlib import Path
import sys

from .. import __version__
from .commands import register_all_commands
from .commands._common import CommandContext, CommandResult
from .human import COMMAND_ALIASES, command_typo_hint, format_welcome_screen, is_terminal
from .protocol import CliError, ExitCode
from .render import OutputRenderer, configure_cli_logging, ensure_utf8_stdio
from .transport import CliRuntimeOptions, open_transport


_FORMATS = ("auto", "json", "jsonl", "text")
_PLAIN_HELP = ContextVar("plain_cli_help", default=False)


class _RootHelpFormatter(argparse.RawDescriptionHelpFormatter):
    def _format_action(self, action: argparse.Action) -> str:
        if isinstance(action, argparse._SubParsersAction):
            return ""
        return super()._format_action(action)


class _CliArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        kwargs.setdefault("exit_on_error", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str, *, hint: str | None = None) -> None:
        raise CliError(message, code="invalid_arguments", exit_code=ExitCode.INVALID_USAGE, hint=hint)

    def _get_formatter(self) -> argparse.HelpFormatter:
        formatter = super()._get_formatter()
        if _PLAIN_HELP.get() and hasattr(formatter, "_set_color"):
            formatter._set_color(False)
        return formatter

    def _check_value(self, action: argparse.Action, value: object) -> None:
        try:
            super()._check_value(action, value)
        except argparse.ArgumentError as exc:
            if isinstance(action, argparse._SubParsersAction):
                self.error(str(exc), hint=command_typo_hint(str(value), action.choices, self.prog))
            raise

    def parse_args(self, args=None, namespace=None) -> argparse.Namespace:
        try:
            return super().parse_args(args, namespace)
        except argparse.ArgumentError as exc:
            self.error(str(exc))


def build_parser() -> argparse.ArgumentParser:
    invoked_as = Path(sys.argv[0]).name.casefold() if sys.argv else ""
    prog = os.getenv("FC_CLI_PROG") or ("fc" if invoked_as in {"fc", "fc.exe"} else "fuckclassroom")
    parser = _CliArgumentParser(
        prog=prog, description=format_welcome_screen(prog), formatter_class=_RootHelpFormatter,
    )
    parser.add_argument("--format", choices=_FORMATS, default="auto", help="输出格式")
    parser.add_argument("--json", dest="format", action="store_const", const="json", help="等同于 --format json")
    parser.add_argument("--jsonl", dest="format", action="store_const", const="jsonl", help="等同于 --format jsonl")
    parser.add_argument("--compact", action="store_true", help="输出紧凑的 JSON")
    parser.add_argument("--mode", choices=("auto", "embedded", "daemon"), default="auto", help="运行模式")
    parser.add_argument("--server", help="连接指定的本地回环服务")
    token = parser.add_mutually_exclusive_group()
    token.add_argument("--token", help="服务会话令牌")
    token.add_argument("--token-env", metavar="VAR", help="从指定环境变量读取会话令牌")
    parser.add_argument("--data-dir", type=Path, help="数据目录")
    parser.add_argument("--plugins-dir", type=Path, help="插件目录")
    parser.add_argument("--models-dir", type=Path, help="模型目录")
    parser.add_argument("--logs-dir", type=Path, help="日志目录")
    parser.add_argument("--plugins", help="用逗号分隔的插件 ID")
    parser.add_argument("--timeout", type=float, default=60.0, help="请求超时秒数")
    parser.add_argument("--non-interactive", action="store_true", help="禁用交互式输入")
    parser.add_argument("--no-color", action="store_true", help="禁用终端颜色输出")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出详细日志")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="root_command", metavar="命令")
    register_all_commands(subparsers)
    for alias, name in COMMAND_ALIASES.items():
        subparsers.choices.setdefault(alias, subparsers.choices[name])
    return parser


@dataclass(slots=True)
class _PreparedArguments:
    argv: list[str]
    command_path: str
    fmt: str
    compact: bool
    no_color: bool
    missing_value: str | None


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _hoist_global_options(
    parser: argparse.ArgumentParser, argv: list[str], *, defaults: argparse.Namespace | None = None,
) -> _PreparedArguments:
    global_options = {
        flag: action for flag, action in parser._option_string_actions.items()
        if not isinstance(action, argparse._HelpAction)
    }
    current = parser
    command = []
    global_args = []
    command_args = []
    fmt = defaults.format if defaults is not None else "auto"
    compact = defaults.compact if defaults is not None else False
    no_color = defaults.no_color if defaults is not None else False
    missing_value = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            command_args.extend(argv[index:])
            break
        index += 1
        flag, equals, value = token.partition("=")
        action = global_options.get(flag)
        next_value = (
            index < len(argv) and argv[index] != "--" and parser._parse_optional(argv[index]) is None
        )

        # `plugins registry install --version` takes a value. A bare flag still prints the CLI version.
        local_option = current is not parser and flag in current._option_string_actions
        if action is None or (local_option and (equals or next_value)):
            command_args.append(token)
            child = _subcommands(current).get(token)
            if child is not None:
                command.append(COMMAND_ALIASES.get(token, token) if current is parser else token)
                current = child
            continue

        global_args.append(token)
        if action.nargs != 0 and not equals:
            if not next_value:
                missing_value = missing_value or flag
                continue
            value = argv[index]
            global_args.append(value)
            index += 1

        if flag == "--format" and value in _FORMATS:
            fmt = value
        elif flag in ("--json", "--jsonl"):
            fmt = action.const
        elif flag == "--compact":
            compact = True
        elif flag == "--no-color":
            no_color = True

    return _PreparedArguments(global_args + command_args, " ".join(command), fmt, compact, no_color, missing_value)


def _runtime_options(args: argparse.Namespace) -> CliRuntimeOptions:
    token = args.token
    if args.token_env is not None:
        token = os.getenv(args.token_env)
        if not token:
            raise CliError(
                f"环境变量 {args.token_env} 未设置或为空",
                code="missing_token",
                exit_code=ExitCode.INVALID_USAGE,
            )
    plugins = None
    if args.plugins is not None:
        plugins = tuple(plugin for part in args.plugins.split(",") if (plugin := part.strip()))
    return CliRuntimeOptions(
        mode=args.mode,
        server=args.server,
        token=token,
        data_dir=args.data_dir,
        plugins_dir=args.plugins_dir,
        models_dir=args.models_dir,
        logs_dir=args.logs_dir,
        plugins=plugins,
        timeout=args.timeout,
    )


def run_cli(argv: list[str] | None = None, *, stdout=None, stderr=None) -> int:
    return _run_cli(sys.argv[1:] if argv is None else argv, stdout=stdout, stderr=stderr)


def _run_cli(
    argv: list[str], *, stdout=None, stderr=None, session: CommandContext | None = None,
) -> int:
    renderer = OutputRenderer(stdout=stdout, stderr=stderr)
    command_path = ""
    meta = {}
    try:
        parser = build_parser() if session is None else session.parser
        defaults = None
        if session is not None:
            defaults = argparse.Namespace(**{
                action.dest: getattr(session.args, action.dest)
                for action in parser._actions
                if action.option_strings and hasattr(session.args, action.dest)
            })
            defaults.token = session.options.token
            defaults.token_env = None
            defaults.non_interactive = session.non_interactive
        prepared = _hoist_global_options(parser, argv, defaults=defaults)
        command_path = prepared.command_path
        color_options = {}
        if prepared.no_color and "color" in signature(OutputRenderer).parameters:
            color_options["color"] = False
        renderer = OutputRenderer(
            fmt=prepared.fmt, compact=prepared.compact, stdout=stdout, stderr=stderr, **color_options,
        )
        if prepared.missing_value is not None:
            parser.error(f"argument {prepared.missing_value}: expected one argument")
        plain_help = _PLAIN_HELP.set(prepared.no_color)
        try:
            with redirect_stdout(renderer.stdout):
                args = parser.parse_args(prepared.argv, namespace=defaults)
        except SystemExit as exc:
            return int(exc.code)
        finally:
            _PLAIN_HELP.reset(plain_help)

        if args.root_command is None:
            if is_terminal(renderer.stdout) and args.format in ("auto", "text") and not args.non_interactive:
                renderer.emit_raw(format_welcome_screen(parser.prog))
                return int(ExitCode.OK)
            if renderer.format == "text":
                renderer.format = "json"
            parser.error("the following arguments are required: root_command")

        options = _runtime_options(args)
        ctx = CommandContext(args, options, renderer, parser, command_path, args.non_interactive)
        if session is not None and command_path == "repl":
            parser.error("当前已在交互控制台中")
        if args._needs_transport:
            if session is not None and options != session.options:
                parser.error("请在启动控制台时指定连接选项")
            connection = open_transport(options) if session is None else nullcontext(session.require_transport())
            with connection as transport:
                ctx.transport = transport
                meta["mode"] = transport.mode
                result = args._handler(ctx)
        else:
            result = args._handler(ctx)

        if isinstance(result, CommandResult):
            if result.mode_override is not None:
                meta["mode"] = result.mode_override
            if result.raw_text is not None:
                renderer.emit_raw(result.raw_text)
                return int(ExitCode.OK)
            result = result.data
        renderer.emit_success(command_path, result, meta)
        return int(ExitCode.OK)
    except CliError as exc:
        error = exc
    except KeyboardInterrupt:
        error = CliError("命令已中断", code="interrupted", exit_code=ExitCode.INTERRUPTED)
    except Exception as exc:
        error = CliError(str(exc) or type(exc).__name__, code="runtime_error", exit_code=ExitCode.RUNTIME_ERROR)

    renderer.emit_error(command_path, error, meta)
    return int(error.exit_code)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    end = arguments.index("--") if "--" in arguments else len(arguments)
    ensure_utf8_stdio()
    configure_cli_logging(verbose=any(option in ("-v", "--verbose") for option in arguments[:end]))
    return run_cli(arguments)
