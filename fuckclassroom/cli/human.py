"""Interactive CLI commands and shell completion."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from dataclasses import dataclass, replace
from difflib import get_close_matches
from getpass import getpass
import shlex
import sys
from typing import Iterable, TextIO

from .commands._common import CommandContext, CommandResult, run_task_command
from .protocol import CliError, ExitCode
from .schema import build_cli_schema
from .transport import api_json


COMMAND_ALIASES = {
    "c": "classroom",
    "p": "processing",
    "s": "selection",
    "l": "lab",
    "a": "attendance",
    "t": "tasks",
    "shell": "repl",
}


def format_welcome_screen(prog: str) -> str:
    return (
        f"{prog} 命令行工具\n"
        "\n快速开始\n"
        "  setup（首次配置向导）  shell / repl（交互控制台）  accounts status  info  auth\n"
        "\n录播与学习\n"
        "  classroom (c)  processing (p)  ai  ocr  asr\n"
        "\n选课与实验\n"
        "  selection (s)  lab (l)  attendance (a)\n"
        "\n系统与自动化\n"
        "  daemon  tasks (t)  plugins  settings  schema  completion\n"
        "  health  reload  core  migration  api  rpc\n"
        f"\n运行 {prog} <命令> --help 查看命令用法。"
    )


def command_typo_hint(word: str, choices: Iterable[str], prog: str) -> str | None:
    matches = get_close_matches(word, choices, n=3)
    if matches:
        return f"你是不是想输入：{'、'.join(matches)}？运行 {prog} --help 查看命令。"
    return None


def is_terminal(stream: TextIO) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def _read_input(output: TextIO, prompt: str = "") -> str:
    with redirect_stdout(output):
        line = input(prompt)
    if line == "\x1a":
        raise EOFError
    return line


def run_repl(ctx: CommandContext) -> CommandResult:
    # The dispatcher owns the parser and transport factory.
    from .app import _run_cli, open_transport

    renderer = ctx.renderer
    interactive = not (ctx.args.batch or ctx.non_interactive) and is_terminal(sys.stdin)
    output = renderer.stdout if renderer.format == "text" else renderer.stderr
    with open_transport(ctx.options) as transport:
        session = replace(ctx, non_interactive=not interactive, transport=transport)
        prompt = f"fc[{transport.mode}]> " if interactive else ""
        while True:
            try:
                line = _read_input(output, prompt)
                argv = shlex.split(line)
                if not argv:
                    continue
                if len(argv) == 1:
                    if argv[0] in ("exit", "quit", "q"):
                        break
                    if argv[0] in ("help", "?"):
                        print(format_welcome_screen(ctx.parser.prog), file=output, flush=True)
                        continue
                    if argv[0] in ("clear", "cls"):
                        if interactive and is_terminal(output):
                            print("\033[2J\033[H", end="", file=output, flush=True)
                        continue
                _run_cli(argv, stdout=renderer.stdout, stderr=renderer.stderr, session=session)
            except EOFError:
                if interactive:
                    print(file=output, flush=True)
                break
            except KeyboardInterrupt:
                if interactive:
                    print(file=output, flush=True)
            except ValueError as exc:
                renderer.emit_error(
                    ctx.command_path,
                    CliError(f"无法解析命令：{exc}", code="invalid_arguments", exit_code=ExitCode.INVALID_USAGE),
                )
    return CommandResult(data=None, raw_text="")


_ACCOUNTS = "/api/v1/accounts"
_PLUGINS = "/api/v1/plugins"
_VERIFY_PLUGINS = {"classroom": "课堂", "course_selection": "选课"}


def _show_account_status(accounts: dict, output: TextIO) -> None:
    credentials = accounts.get("credential_status") or ("已保存" if accounts.get("has_credentials") else "尚未配置")
    username = accounts.get("username")
    print(f"统一桂电账号：{username}（{credentials}）" if username else f"统一桂电账号：{credentials}", file=output)
    sessions = accounts.get("sessions", {})
    for key, label in (("classroom", "课堂"), ("selection", "选课"), ("webvpn", "WebVPN")):
        session = sessions.get(key)
        if session is not None:
            status = session.get("message") or session.get("reason") or session.get("state") or "状态未知"
            print(f"{label}会话：{status}", file=output)


def _confirm(output: TextIO, prompt: str) -> bool:
    return _read_input(output, f"{prompt} [y/N] ").strip().lower() in ("y", "yes")


def run_setup(ctx: CommandContext) -> CommandResult:
    transport = ctx.require_transport()
    output = ctx.renderer.stderr
    interactive = not ctx.non_interactive and is_terminal(sys.stdin)
    if not interactive and ctx.renderer.format == "text":
        ctx.renderer.format = "json"
    accounts = api_json(transport, "GET", _ACCOUNTS)
    offer_verification = interactive
    if interactive:
        _show_account_status(accounts, output)
        try:
            if _confirm(output, "设置或更新统一桂电账号？"):
                username = _read_input(output, "用户名：").strip()
                if not username:
                    raise CliError("用户名不能为空", code="invalid_arguments", exit_code=ExitCode.INVALID_USAGE)
                password = getpass("密码：", stream=output)
                if not password:
                    raise CliError("密码不能为空", code="missing_secret", exit_code=ExitCode.INVALID_USAGE)
                api_json(transport, "PUT", f"{_ACCOUNTS}/credentials", json_body={
                    "username": username, "password": password,
                })
                accounts = api_json(transport, "GET", _ACCOUNTS)
                print("凭据已保存。", file=output)
        except EOFError:
            offer_verification = False
    plugins = api_json(transport, "GET", _PLUGINS)
    if interactive:
        rows = plugins.get("status_rows", [])
        loaded = {row["id"] for row in rows if row.get("current_enabled", row.get("loaded"))}
        names = [
            row.get("name") or row["id"]
            for row in rows if row["id"] in loaded or row.get("desired_enabled")
        ]
        print(f"已启用插件：{'、'.join(names) if names else '无'}", file=output)
        if offer_verification:
            for plugin_id, label in _VERIFY_PLUGINS.items():
                if plugin_id not in loaded:
                    continue
                try:
                    confirmed = _confirm(output, f"验证{label}会话？")
                except EOFError:
                    break
                if not confirmed:
                    continue
                try:
                    run_task_command(ctx, "POST", f"{_PLUGINS}/{plugin_id}/auth/verify")
                except CliError as exc:
                    print(f"{label}会话验证失败：{exc.message}", file=output)
                else:
                    print(f"{label}会话验证通过。", file=output)
                accounts = api_json(transport, "GET", _ACCOUNTS)

    prog = ctx.parser.prog
    next_steps = [f"{prog} shell", f"{prog} classroom courses", f"{prog} daemon start"]
    data = {"accounts": accounts, "plugins": plugins, "next_steps": next_steps}
    raw_text = "下一步\n  " + "\n  ".join(next_steps) if ctx.renderer.format == "text" else None
    return CommandResult(data=data, raw_text=raw_text)


@dataclass
class _CompletionNode:
    children: dict[str, str]
    flags: list[str]
    value_flags: list[str]


def _completion_nodes(parser: argparse.ArgumentParser) -> dict[str, _CompletionNode]:
    schema = build_cli_schema(parser)
    arguments_by_path = {command["path"]: command["arguments"] for command in schema["commands"]}
    arguments_by_path[""] = schema["global_options"]
    nodes: dict[str, _CompletionNode] = {}

    def walk(current: argparse.ArgumentParser, path: str) -> None:
        subparsers = next(
            (action.choices for action in current._actions if isinstance(action, argparse._SubParsersAction)), {},
        )
        canonical: dict[argparse.ArgumentParser, str] = {}
        children: dict[str, str] = {}
        for name, child in subparsers.items():
            if child not in canonical:
                canonical[child] = f"{path} {name}" if path else name
                walk(child, canonical[child])
            children[name] = canonical[child]

        arguments = arguments_by_path.get(path)
        if arguments is not None:
            flags = [flag for entry in arguments for flag in entry["flags"]]
            value_flags = [flag for entry in arguments if entry.get("nargs") != 0 for flag in entry["flags"]]
            for action in current._actions:
                if isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
                    flags.extend(action.option_strings)
        else:
            actions = current._option_string_actions
            flags = list(actions)
            value_flags = [flag for flag, action in actions.items() if action.nargs != 0]
        nodes[path] = _CompletionNode(children, flags, value_flags)

    walk(parser, "")
    return nodes


def _powershell_completion(nodes: dict[str, _CompletionNode]) -> str:
    def quote(word: str) -> str:
        return "'" + word.replace("'", "''") + "'"

    def array(words: list[str]) -> str:
        return "@(" + ", ".join(map(quote, words)) + ")"

    rows = []
    for path, node in nodes.items():
        children = "; ".join(f"{quote(name)} = {quote(child)}" for name, child in node.children.items())
        rows.append(
            f"        {quote(path)} = @{{ Children = @{{{children}}}; "
            f"Flags = {array(node.flags)}; ValueFlags = {array(node.value_flags)} }}"
        )
    return (
        "Register-ArgumentCompleter -Native -CommandName @('fc', 'fc.exe', 'fuckclassroom') -ScriptBlock {\n"
        "    param($wordToComplete, $commandAst, $cursorPosition)\n"
        "    $nodes = @{\n" + "\n".join(rows) + "\n    }\n"
        r"""    $root = $nodes['']
    $node = $root
    $awaitingValue = $false
    $wordStart = $cursorPosition - $wordToComplete.Length
    foreach ($element in ($commandAst.CommandElements | Select-Object -Skip 1)) {
        if ($element.Extent.EndOffset -gt $wordStart) { break }
        $word = if ($element -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
            $element.Value
        } else { $element.Extent.Text }
        if ($awaitingValue) { $awaitingValue = $false; continue }
        if ($word -eq '--') { return }
        if ($word -in $node.ValueFlags -or $word -in $root.ValueFlags) {
            $awaitingValue = $true
        } elseif ($node.Children.ContainsKey($word)) {
            $node = $nodes[$node.Children[$word]]
        }
    }
    if ($awaitingValue) { return }
    $choices = @($node.Children.Keys) + $node.Flags + $root.Flags
    foreach ($choice in ($choices | Sort-Object -Unique)) {
        if ($choice.StartsWith($wordToComplete, [StringComparison]::Ordinal)) {
            [System.Management.Automation.CompletionResult]::new($choice, $choice, 'ParameterValue', $choice)
        }
    }
}
"""
    )


def _unix_completion(shell: str, nodes: dict[str, _CompletionNode]) -> str:
    rows = []
    for path, node in nodes.items():
        children = " ".join(shlex.quote(f"{name}={child}") for name, child in node.children.items())
        options = " ".join(map(shlex.quote, node.flags))
        values = " ".join(map(shlex.quote, node.value_flags))
        rows.append(
            f"        {shlex.quote(path)}) children=({children}); flags=({options}); value_flags=({values}) ;;"
        )

    script = "_fc_read_node() {\n    case \"$1\" in\n" + "\n".join(rows) + "\n    esac\n}\n\n"
    script += r"""_fc_find_matches() {
    local prefix="$1" word entry candidate awaiting_value=""
    local -a children flags value_flags global_flags global_value_flags
    shift
    _fc_read_node ""
    global_flags=("${flags[@]}")
    global_value_flags=("${value_flags[@]}")
    for word in "$@"; do
        if [[ -n "$awaiting_value" ]]; then
            # Bash can split --flag=value at the equals sign.
            if [[ "$awaiting_value" == 1 && "$word" == = ]]; then
                awaiting_value=2
                continue
            fi
            awaiting_value=""
            continue
        fi
        [[ "$word" == -- ]] && return
        for entry in "${value_flags[@]}" "${global_value_flags[@]}"; do
            if [[ "$word" == "$entry" ]]; then
                awaiting_value=1
                break
            fi
        done
        [[ -n "$awaiting_value" ]] && continue
        for entry in "${children[@]}"; do
            if [[ "$word" == "${entry%%=*}" ]]; then
                _fc_read_node "${entry#*=}"
                break
            fi
        done
    done
    [[ -n "$awaiting_value" ]] && return
    for entry in "${children[@]}"; do
        candidate="${entry%%=*}"
        [[ "$candidate" == "$prefix"* ]] && matches+=("$candidate")
    done
    for candidate in "${flags[@]}" "${global_flags[@]}"; do
        [[ "$candidate" == "$prefix"* ]] || continue
        for entry in "${matches[@]}"; do
            [[ "$entry" == "$candidate" ]] && continue 2
        done
        matches+=("$candidate")
    done
    return 0
}

"""
    if shell == "bash":
        return script + r"""_fc_complete() {
    local -a matches=()
    _fc_find_matches "${COMP_WORDS[COMP_CWORD]}" "${COMP_WORDS[@]:1:COMP_CWORD-1}"
    COMPREPLY=("${matches[@]}")
}
complete -F _fc_complete fc fuckclassroom fc.exe
"""
    return script + r"""_fc_complete() {
    local index
    local -a matches=() preceding=()
    for ((index = 2; index < CURRENT; index++)); do
        preceding+=("${words[index]}")
    done
    _fc_find_matches "$PREFIX" "${preceding[@]}"
    compadd -a matches
}
compdef _fc_complete fc fuckclassroom fc.exe
"""


def generate_completion(ctx: CommandContext) -> CommandResult:
    shell = ctx.args.shell
    nodes = _completion_nodes(ctx.parser)
    script = _powershell_completion(nodes) if shell == "powershell" else _unix_completion(shell, nodes)
    raw = ctx.args.raw or ctx.args.format in ("auto", "text")
    return CommandResult(data={"shell": shell, "script": script}, raw_text=script if raw else None)
