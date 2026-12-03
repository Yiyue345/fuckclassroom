"""Core runtime, administration, and API commands."""

from __future__ import annotations

import argparse
from functools import partial
import re
from typing import Any

from ..daemon import daemon_start, daemon_status, daemon_stop, run_daemon_foreground
from ..human import COMMAND_ALIASES, generate_completion, run_repl, run_setup
from ..protocol import CliError, ExitCode
from ..schema import build_cli_schema
from ..tasks import fetch_task, wait_for_task
from ..transport import api_json, build_app_config
from ._common import (
    CommandContext,
    CommandResult,
    add_confirm_argument,
    add_wait_arguments,
    parse_key_value_pairs,
    read_json_arg,
    read_secret_arg,
    require_confirm,
    run_task_command,
    set_command_meta,
)


_API = "/api/v1"
_TASKS = f"{_API}/tasks"
_PLUGINS = f"{_API}/plugins"
_REGISTRY = f"{_PLUGINS}/registry"
_SETTINGS = f"{_API}/settings"
_ACCOUNTS = f"{_API}/accounts"
_CREDENTIALS = f"{_ACCOUNTS}/credentials"
_CHALLENGE = f"{_API}/auth/challenge"
_MIGRATION = f"{_API}/migration"


def _request(ctx: CommandContext, method: str, path: str, **kwargs: Any) -> Any:
    return api_json(ctx.require_transport(), method, path, **kwargs)


def _schema(ctx: CommandContext) -> dict[str, Any]:
    tokens = ctx.args.command
    if tokens:
        tokens = [COMMAND_ALIASES.get(tokens[0], tokens[0]), *tokens[1:]]
    return build_cli_schema(ctx.parser, filter_tokens=tokens)


def _daemon_start(ctx: CommandContext) -> dict[str, Any]:
    return daemon_start(
        ctx.options,
        port=ctx.args.port,
        startup_timeout=ctx.args.startup_timeout,
        show_token=ctx.args.show_token,
    )


def _daemon_status(ctx: CommandContext) -> dict[str, Any]:
    return daemon_status(ctx.options, show_token=ctx.args.show_token)


def _daemon_stop(ctx: CommandContext) -> dict[str, Any]:
    return daemon_stop(ctx.options, timeout=ctx.args.stop_timeout)


def _daemon_run(ctx: CommandContext) -> CommandResult:
    run_daemon_foreground(
        build_app_config(ctx.options), port=ctx.args.port, enabled_plugins=ctx.options.plugins,
    )
    return CommandResult(data=None, raw_text="")


def _tasks_list(ctx: CommandContext) -> dict[str, Any]:
    data = _request(ctx, "GET", _TASKS)
    if ctx.args.status is None:
        return data
    return {**data, "tasks": [task for task in data["tasks"] if task.get("status") == ctx.args.status]}


def _tasks_get(ctx: CommandContext) -> dict[str, Any]:
    return {"task": fetch_task(ctx.require_transport(), ctx.args.task_id)}


def _tasks_wait(ctx: CommandContext) -> dict[str, Any]:
    task = wait_for_task(
        ctx.require_transport(),
        ctx.args.task_id,
        timeout=ctx.args.task_timeout,
        poll_interval=ctx.args.poll_interval,
        stream=ctx.args.stream,
        renderer=ctx.renderer,
        non_interactive=ctx.non_interactive,
    )
    return {"task": task}


def _tasks_cancel(ctx: CommandContext) -> Any:
    return _request(ctx, "POST", f"{_TASKS}/{ctx.args.task_id}/cancel")


def _plugin_enabled(ctx: CommandContext, *, enabled: bool) -> Any:
    return _request(ctx, "POST", f"{_PLUGINS}/{ctx.args.plugin_id}/enabled", json_body={"enabled": enabled})


def _plugin_remove(ctx: CommandContext) -> Any:
    require_confirm(ctx.args, "移除插件")
    return _request(ctx, "DELETE", f"{_PLUGINS}/{ctx.args.plugin_id}")


def _plugin_deps_install(ctx: CommandContext) -> Any:
    return run_task_command(ctx, "POST", f"{_PLUGINS}/{ctx.args.plugin_id}/dependencies/install")


def _registry_list(ctx: CommandContext) -> Any:
    return _request(
        ctx, "GET", _REGISTRY,
        query={"include_beta": ctx.args.include_beta, "refresh": ctx.args.refresh},
    )


def _registry_prefs(ctx: CommandContext) -> Any:
    return _request(ctx, "POST", f"{_REGISTRY}/preferences", json_body={"include_beta": ctx.args.include_beta == "true"})


def _registry_install(ctx: CommandContext) -> Any:
    return run_task_command(
        ctx, "POST", f"{_REGISTRY}/install",
        json_body={
            "plugin_id": ctx.args.plugin_id,
            "version": ctx.args.version,
            "include_beta": ctx.args.include_beta,
        },
    )


def _settings_get(ctx: CommandContext) -> Any:
    data = _request(ctx, "GET", _SETTINGS)
    key = ctx.args.key
    if key is None:
        return data
    if key not in data["values"]:
        raise CliError(f"设置项不存在：{key}", code="setting_not_found", exit_code=ExitCode.NOT_FOUND)
    return {"key": key, "value": data["values"][key]}


def _read_json_object(raw: str, *, label: str) -> dict[str, Any]:
    value = read_json_arg(raw, label=label)
    if not isinstance(value, dict):
        raise CliError(f"{label} 必须是 JSON 对象", code="invalid_json_object", exit_code=ExitCode.INVALID_USAGE)
    return value


def _coerce_setting(name: str, value: str, field_type: str | None) -> Any:
    if field_type == "boolean":
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
        raise CliError(f"{name} 需要布尔值（true 或 false）", code="invalid_setting_value", exit_code=ExitCode.INVALID_USAGE)
    if field_type == "number":
        try:
            return int(value)
        except ValueError as exc:
            raise CliError(f"{name} 需要整数", code="invalid_setting_value", exit_code=ExitCode.INVALID_USAGE) from exc
    if field_type == "string_list":
        return [item for part in value.replace("\n", ",").split(",") if (item := part.strip())]
    return value


def _settings_set(ctx: CommandContext) -> Any:
    args = ctx.args
    if not args.pairs and args.values_json is None:
        raise CliError(
            "请提供至少一个 key=value 或 --values-json",
            code="missing_settings_values",
            exit_code=ExitCode.INVALID_USAGE,
        )
    pairs = parse_key_value_pairs(args.pairs, label="设置项")
    values = _read_json_object(args.values_json, label="--values-json") if args.values_json is not None else {}
    pair_keys = pairs.keys() - values.keys()
    if pair_keys:
        data = _request(ctx, "GET", _SETTINGS)
        field_types = {
            field["name"]: field.get("type")
            for panel in data.get("schema", [])
            for field in panel.get("fields", [])
        }
        values.update({
            key: _coerce_setting(key, value, field_types.get(key))
            for key, value in pairs.items() if key in pair_keys
        })
    return _request(ctx, "PUT", _SETTINGS, json_body={"values": values})


def _accounts_set_credentials(ctx: CommandContext) -> Any:
    args = ctx.args
    password = read_secret_arg(
        value=args.password,
        from_stdin=args.password_stdin,
        env_var=args.password_env,
        non_interactive=ctx.non_interactive,
    )
    return _request(ctx, "PUT", _CREDENTIALS, json_body={"username": args.username, "password": password})


def _accounts_clear_credentials(ctx: CommandContext) -> Any:
    require_confirm(ctx.args, "清除登录凭据")
    return _request(ctx, "DELETE", _CREDENTIALS)


def _verification_code(code: str) -> str:
    if not re.fullmatch(r"[0-9]{6}", code):
        raise argparse.ArgumentTypeError("验证码必须为 6 位数字")
    return code


def _auth_challenge(ctx: CommandContext, *, action: str) -> Any:
    body = {"code": ctx.args.code} if action == "verify" else None
    return _request(ctx, "POST", f"{_CHALLENGE}/{ctx.args.challenge_id}/{action}", json_body=body)


def _migration_plan(ctx: CommandContext) -> Any:
    body = {"source_dir": ctx.args.source, "overwrite": ctx.args.overwrite}
    return _request(ctx, "POST", f"{_MIGRATION}/plan", json_body=body)


def _migration_run(ctx: CommandContext) -> Any:
    body = {"source_dir": ctx.args.source, "overwrite": ctx.args.overwrite}
    return run_task_command(ctx, "POST", f"{_MIGRATION}/run", json_body=body)


def _migration_rollback(ctx: CommandContext) -> Any:
    require_confirm(ctx.args, "回滚数据迁移")
    return _request(ctx, "POST", f"{_MIGRATION}/rollback", json_body={"receipt_path": ctx.args.receipt})


def _api(ctx: CommandContext) -> Any:
    args = ctx.args
    return _request(
        ctx, args.method, args.path,
        query=parse_key_value_pairs(args.query, label="查询参数"),
        json_body=read_json_arg(args.body, label="--body"),
        headers=parse_key_value_pairs(args.header, label="请求头"),
        ok_statuses=tuple(range(200, 300)),
    )


def _rpc(ctx: CommandContext) -> Any:
    args = ctx.args
    plugin_id = args.plugin_id if args.plugin_id is not None else args.method.split(".", 1)[0]
    params = _read_json_object(args.params, label="--params") if args.params is not None else {}
    return _request(ctx, "POST", f"{_PLUGINS}/{plugin_id}/_rpc", json_body={"method": args.method, "params": params})


def _register_daemon(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("daemon", help="管理后台守护进程")
    commands = group.add_subparsers(dest="daemon_command", required=True)
    start = commands.add_parser("start", help="启动后台守护进程")
    start.add_argument("--port", type=int, default=0, help="监听端口（0 表示自动选择）")
    start.add_argument("--startup-timeout", type=float, default=30.0, help="启动超时秒数")
    start.add_argument("--show-token", action="store_true", help="在输出中显示会话令牌")
    set_command_meta(start, _daemon_start, needs_transport=False)

    status = commands.add_parser("status", help="查看守护进程状态")
    status.add_argument("--show-token", action="store_true", help="在输出中显示会话令牌")
    set_command_meta(status, _daemon_status, needs_transport=False)

    stop = commands.add_parser("stop", help="停止守护进程")
    stop.add_argument("--stop-timeout", type=float, default=10.0, help="停止超时秒数")
    set_command_meta(stop, _daemon_stop, needs_transport=False)

    run = commands.add_parser("run", help="在前台运行守护进程")
    run.add_argument("--port", type=int, default=0, help="监听端口（0 表示自动选择）")
    set_command_meta(run, _daemon_run, needs_transport=False)


def _register_tasks(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("tasks", help="查询和管理后台任务")
    commands = group.add_subparsers(dest="tasks_command", required=True)
    listing = commands.add_parser("list", help="列出任务")
    listing.add_argument("--status", choices=("running", "succeeded", "failed", "cancelled"), help="按任务状态筛选")
    set_command_meta(listing, _tasks_list)

    get = commands.add_parser("get", help="查看单个任务")
    get.add_argument("task_id", help="任务 ID")
    set_command_meta(get, _tasks_get)

    wait = commands.add_parser("wait", help="等待任务完成")
    wait.add_argument("task_id", help="任务 ID")
    wait.add_argument("--task-timeout", type=float, default=600.0, help="任务等待超时秒数")
    wait.add_argument("--poll-interval", type=float, default=0.5, help="轮询间隔秒数")
    wait.add_argument("--stream", action="store_true", help="输出任务进度和日志")
    set_command_meta(wait, _tasks_wait, supports_wait=True)

    cancel = commands.add_parser("cancel", help="取消任务")
    cancel.add_argument("task_id", help="任务 ID")
    set_command_meta(cancel, _tasks_cancel)


def _register_plugins(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("plugins", help="管理插件和插件仓库")
    commands = group.add_subparsers(dest="plugins_command", required=True)
    listing = commands.add_parser("list", help="列出已安装的插件")
    set_command_meta(listing, partial(_request, method="GET", path=_PLUGINS))

    for name, enabled, help_text in (("enable", True, "启用插件"), ("disable", False, "停用插件")):
        change = commands.add_parser(name, help=help_text)
        change.add_argument("plugin_id", help="插件 ID")
        set_command_meta(change, partial(_plugin_enabled, enabled=enabled))

    remove = commands.add_parser("remove", help="移除插件")
    remove.add_argument("plugin_id", help="插件 ID")
    add_confirm_argument(remove)
    set_command_meta(remove, _plugin_remove)

    deps = commands.add_parser("deps-install", help="安装插件依赖")
    deps.add_argument("plugin_id", help="插件 ID")
    add_wait_arguments(deps)
    set_command_meta(deps, _plugin_deps_install, supports_wait=True)

    registry = commands.add_parser("registry", help="查询和管理插件仓库")
    registry_commands = registry.add_subparsers(dest="registry_command", required=True)
    catalog = registry_commands.add_parser("list", help="查看仓库中的插件")
    catalog.add_argument("--include-beta", action="store_true", default=None, help="包含测试版插件")
    catalog.add_argument("--refresh", action="store_true", help="刷新仓库缓存")
    set_command_meta(catalog, _registry_list)

    prefs = registry_commands.add_parser("prefs", help="保存仓库偏好")
    prefs.add_argument("--include-beta", choices=("true", "false"), required=True, help="是否包含测试版插件")
    set_command_meta(prefs, _registry_prefs)

    install = registry_commands.add_parser("install", help="从仓库安装或更新插件")
    install.add_argument("plugin_id", help="插件 ID")
    install.add_argument("--version", help="指定插件版本")
    install.add_argument("--include-beta", action="store_true", default=None, help="包含测试版插件")
    add_wait_arguments(install)
    set_command_meta(install, _registry_install, supports_wait=True)


def _register_settings(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("settings", help="读取和修改设置")
    commands = group.add_subparsers(dest="settings_command", required=True)
    get = commands.add_parser("get", help="读取设置")
    get.add_argument("--key", help="只读取指定设置项")
    set_command_meta(get, _settings_get)

    change = commands.add_parser("set", help="修改设置")
    change.add_argument("pairs", nargs="*", metavar="key=value", help="设置项，字符串列表用逗号分隔")
    change.add_argument("--values-json", help="JSON 对象、@文件路径或 -（标准输入），覆盖同名设置项")
    set_command_meta(change, _settings_set)


def _register_accounts(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("accounts", help="管理统一登录凭据")
    commands = group.add_subparsers(dest="accounts_command", required=True)
    status = commands.add_parser("status", help="查看账号状态")
    set_command_meta(status, partial(_request, method="GET", path=_ACCOUNTS))

    save = commands.add_parser("set-credentials", help="保存登录凭据")
    save.add_argument("--username", required=True, help="登录用户名")
    password = save.add_mutually_exclusive_group()
    password.add_argument("--password", help="传入密码")
    password.add_argument("--password-stdin", action="store_true", help="从标准输入读取密码")
    password.add_argument("--password-env", metavar="VAR", help="从指定环境变量读取密码")
    set_command_meta(save, _accounts_set_credentials)

    clear = commands.add_parser("clear-credentials", help="清除登录凭据")
    add_confirm_argument(clear)
    set_command_meta(clear, _accounts_clear_credentials)


def _register_auth(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("auth", help="处理登录验证")
    commands = group.add_subparsers(dest="auth_command", required=True)
    challenge = commands.add_parser("challenge", help="处理短信验证码请求")
    actions = challenge.add_subparsers(dest="challenge_command", required=True)
    status = actions.add_parser("status", help="查看当前验证码请求")
    set_command_meta(status, partial(_request, method="GET", path=_CHALLENGE))

    for action, help_text in (("send", "发送验证码"), ("verify", "提交验证码"), ("cancel", "取消验证")):
        command = actions.add_parser(action, help=help_text)
        command.add_argument("challenge_id", help="验证请求 ID")
        if action == "verify":
            command.add_argument("--code", type=_verification_code, required=True, help="6 位验证码")
        set_command_meta(command, partial(_auth_challenge, action=action))


def _register_migration(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser("migration", help="管理桌面数据迁移")
    commands = group.add_subparsers(dest="migration_command", required=True)
    status = commands.add_parser("status", help="查看迁移状态")
    set_command_meta(status, partial(_request, method="GET", path=f"{_MIGRATION}/status"))

    plan = commands.add_parser("plan", help="预览迁移计划")
    run = commands.add_parser("run", help="执行迁移")
    for command in (plan, run):
        command.add_argument("--source", required=True, help="旧数据目录")
        command.add_argument("--overwrite", action="store_true", help="覆盖冲突文件")
    set_command_meta(plan, _migration_plan)
    add_wait_arguments(run)
    set_command_meta(run, _migration_run, supports_wait=True)

    rollback = commands.add_parser("rollback", help="回滚迁移")
    rollback.add_argument("--receipt", help="指定迁移回执路径")
    add_confirm_argument(rollback)
    set_command_meta(rollback, _migration_rollback)


def _register_runtime_commands(subparsers: argparse._SubParsersAction) -> None:
    for name, method, path, help_text in (
        ("health", "GET", f"{_API}/health", "检查运行状态"),
        ("info", "GET", f"{_API}/runtime/info", "查看运行环境信息"),
        ("reload", "POST", f"{_API}/runtime/reload", "重新加载运行环境"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        set_command_meta(command, partial(_request, method=method, path=path))


def register_core_commands(subparsers: argparse._SubParsersAction) -> None:
    """Register commands for the core runtime and its API."""
    _register_runtime_commands(subparsers)
    core = subparsers.add_parser("core", help="运行环境命令的兼容入口")
    _register_runtime_commands(core.add_subparsers(dest="core_command", required=True))

    schema = subparsers.add_parser("schema", help="查看机器可读的 CLI 命令定义")
    schema.add_argument("command", nargs="*", help="按命令路径筛选")
    set_command_meta(schema, _schema, needs_transport=False)

    setup = subparsers.add_parser("setup", help="运行首次配置向导")
    set_command_meta(setup, run_setup)

    repl = subparsers.add_parser("repl", aliases=["shell"], help="打开交互控制台")
    repl.add_argument("--batch", action="store_true", help="从标准输入逐行读取命令，不显示提示符")
    set_command_meta(repl, run_repl, needs_transport=False)

    completion = subparsers.add_parser("completion", help="生成终端自动补全脚本")
    completion.add_argument("shell", choices=("powershell", "bash", "zsh"), help="终端类型")
    completion.add_argument("--raw", action="store_true", help="直接输出脚本")
    set_command_meta(completion, generate_completion, needs_transport=False)

    _register_daemon(subparsers)
    _register_tasks(subparsers)
    _register_plugins(subparsers)
    _register_settings(subparsers)
    _register_accounts(subparsers)
    _register_auth(subparsers)
    _register_migration(subparsers)

    api = subparsers.add_parser("api", help="直接发送 JSON API 请求")
    api.add_argument("method", type=str.upper, choices=("GET", "POST", "PUT", "DELETE", "PATCH"))
    api.add_argument("path", help="API 路径")
    api.add_argument("--query", nargs="+", action="extend", metavar="key=value", help="查询参数，可重复传入")
    api.add_argument("--body", help="JSON 请求体、@文件路径或 -（标准输入）")
    api.add_argument("--header", nargs="+", action="extend", metavar="key=value", help="请求头，可重复传入")
    set_command_meta(api, _api)

    rpc = subparsers.add_parser("rpc", help="调用插件 RPC 方法")
    rpc.add_argument("method", help="RPC 方法名")
    rpc.add_argument("--plugin-id", help="插件 ID（默认取方法名前缀）")
    rpc.add_argument("--params", help="JSON 对象、@文件路径或 -（标准输入）")
    set_command_meta(rpc, _rpc)
