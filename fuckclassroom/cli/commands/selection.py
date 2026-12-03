"""Course Selection (`selection`) CLI commands."""

from __future__ import annotations

import argparse
import sys
from typing import Any, Mapping
from urllib.parse import quote

from ...course_selection import SELECTION_INFO_VIEWS
from ..protocol import CliError, ExitCode, classify_http_error
from ..tasks import handle_task_response
from ..transport import ApiResponse, CliTransport, _discover_enabled_plugins, api_json
from ._common import (
    CommandContext,
    add_confirm_argument,
    add_wait_arguments,
    ensure_wait_allowed,
    require_confirm,
    run_task_command,
    set_command_meta,
)

PLUGIN_ID = "course_selection"
API_PREFIX = f"/api/v1/plugins/{PLUGIN_ID}"
SELECTION_VIEWS = tuple(SELECTION_INFO_VIEWS)
WEEKDAY_CHOICES: tuple[str, ...] = ("1", "2", "3", "4", "5", "6", "7")


def _parse_json_response(response: ApiResponse, method: str, path: str) -> Any:
    if response.status == 204 or not response.body:
        return {"ok": True}
    try:
        return response.json()
    except (ValueError, UnicodeDecodeError) as exc:
        raise CliError(
            f"接口返回了非 JSON 内容：{method.upper()} {path}",
            code="invalid_response",
            exit_code=ExitCode.RUNTIME_ERROR,
            http_status=response.status,
            details={"body_preview": response.text()[:300]},
        ) from exc


def _request_with_legacy_fallback(
    transport: CliTransport,
    method: str,
    v1_path: str,
    legacy_path: str,
    *,
    v1_json_body: Any = None,
    legacy_form_body: Mapping[str, Any] | None = None,
    ok_statuses: tuple[int, ...] = (200, 201, 204),
) -> Any:
    response = transport.request(method, v1_path, json_body=v1_json_body)
    if response.status in ok_statuses:
        return _parse_json_response(response, method, v1_path)
    if response.status != 404:
        raise classify_http_error(response.status, response.detail(), path=v1_path)

    fallback = transport.request(
        method,
        legacy_path,
        form_body=legacy_form_body,
        headers={"Accept": "application/json"},
    )
    if fallback.status in ok_statuses:
        return _parse_json_response(fallback, method, legacy_path)
    if fallback.status == 404:
        enabled = _discover_enabled_plugins(transport)
        raise classify_http_error(
            fallback.status,
            fallback.detail(),
            path=v1_path,
            enabled_plugins=enabled,
        )
    raise classify_http_error(fallback.status, fallback.detail(), path=legacy_path)


def _validate_lesson_id(lesson_id: int) -> int:
    if lesson_id <= 0:
        raise CliError(
            f"课程编号必须为正整数：{lesson_id}",
            code="invalid_lesson_id",
            exit_code=ExitCode.INVALID_USAGE,
        )
    return lesson_id


def _handle_overview(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/overview")


def _handle_login(ctx: CommandContext) -> Any:
    explicit = ctx.args.force_interactive
    if explicit is None:
        is_tty = bool(getattr(sys.stdin, "isatty", lambda: False)())
        force_interactive = (not ctx.non_interactive) and is_tty
    else:
        force_interactive = bool(explicit)
    return run_task_command(
        ctx,
        "POST",
        f"{API_PREFIX}/auth/login",
        json_body={"force_interactive": force_interactive},
    )


def _handle_verify(ctx: CommandContext) -> Any:
    return run_task_command(ctx, "POST", f"{API_PREFIX}/auth/verify")


def _handle_logout(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "POST", f"{API_PREFIX}/auth/logout")


def _handle_refresh(ctx: CommandContext) -> Any:
    return run_task_command(
        ctx,
        "POST",
        f"{API_PREFIX}/info/refresh",
        json_body={"view": ctx.args.view, "batch_key": ctx.args.batch},
    )


def _handle_info(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/info/{ctx.args.view}")


def _handle_counts(ctx: CommandContext) -> Any:
    return _request_with_legacy_fallback(
        ctx.require_transport(),
        "GET",
        f"{API_PREFIX}/counts",
        "/api/selection/counts",
    )


def _run_lesson_action(ctx: CommandContext, *, action: str) -> Any:
    lesson_id = _validate_lesson_id(int(ctx.args.lesson_id))
    view = str(ctx.args.view)
    transport = ctx.require_transport()
    wait = bool(getattr(ctx.args, "wait", True))
    ensure_wait_allowed(transport, wait)

    payload = _request_with_legacy_fallback(
        transport,
        "POST",
        f"{API_PREFIX}/info/{action}",
        f"/selection/info/{action}",
        v1_json_body={"lesson_id": lesson_id, "view": view},
        legacy_form_body={"lesson_id": str(lesson_id), "view": view},
    )
    return handle_task_response(
        transport,
        payload,
        wait=wait,
        timeout=float(getattr(ctx.args, "task_timeout", 120.0)),
        poll_interval=float(getattr(ctx.args, "poll_interval", 0.5)),
        stream=bool(getattr(ctx.args, "stream", False)),
        renderer=ctx.renderer,
        non_interactive=ctx.non_interactive,
    )


def _handle_select(ctx: CommandContext) -> Any:
    return _run_lesson_action(ctx, action="select")


def _handle_drop(ctx: CommandContext) -> Any:
    return _run_lesson_action(ctx, action="drop")


def _handle_catalog(ctx: CommandContext) -> Any:
    query: dict[str, Any] = {
        "sort_dir": ctx.args.sort_dir,
        "page": ctx.args.page,
        "page_size": ctx.args.page_size,
    }
    if ctx.args.q:
        query["q"] = ctx.args.q
    if ctx.args.department:
        query["department"] = ctx.args.department
    if ctx.args.campus:
        query["campus"] = ctx.args.campus
    if ctx.args.weekday:
        query["weekday"] = ctx.args.weekday
    if ctx.args.only_available:
        query["only_available"] = True
    if ctx.args.sort_by:
        query["sort_by"] = ctx.args.sort_by
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/catalog", query=query)


def _handle_catalog_refresh(ctx: CommandContext) -> Any:
    return run_task_command(
        ctx,
        "POST",
        f"{API_PREFIX}/catalog/refresh",
        json_body={"semester_id": ctx.args.semester},
    )


def _handle_auto_list(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/auto-selection")


def _handle_auto_add(ctx: CommandContext) -> Any:
    lesson_id = _validate_lesson_id(int(ctx.args.lesson_id))
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/auto-selection",
        json_body={"lesson_id": lesson_id, "batch_key": ctx.args.batch},
    )


def _handle_auto_start(ctx: CommandContext) -> Any:
    job_id = quote(str(ctx.args.job_id), safe="")
    return api_json(ctx.require_transport(), "POST", f"{API_PREFIX}/auto-selection/{job_id}/start")


def _handle_auto_stop(ctx: CommandContext) -> Any:
    job_id = quote(str(ctx.args.job_id), safe="")
    return api_json(ctx.require_transport(), "POST", f"{API_PREFIX}/auto-selection/{job_id}/stop")


def _handle_auto_delete(ctx: CommandContext) -> Any:
    raw_job_id = str(ctx.args.job_id)
    require_confirm(ctx.args, f"删除定时选课任务 {raw_job_id}")
    job_id = quote(raw_job_id, safe="")
    return api_json(ctx.require_transport(), "DELETE", f"{API_PREFIX}/auto-selection/{job_id}")


def _handle_hy2_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/hy2/status")


def _handle_hy2_check(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "POST", f"{API_PREFIX}/hy2/check")


def register_selection_commands(subparsers: argparse._SubParsersAction) -> None:
    """Register the `selection` command group."""
    selection_parser = subparsers.add_parser(
        "selection",
        help="本科选课、全校开课查询、定时选课与 Hy2 代理管理",
    )
    selection_sub = selection_parser.add_subparsers(
        dest="selection_command",
        required=True,
    )

    p_overview = selection_sub.add_parser("overview", help="查看选课会话、批次与定时选课概览")
    set_command_meta(p_overview, _handle_overview, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_login = selection_sub.add_parser("login", help="登录本科教务选课系统")
    login_mode = p_login.add_mutually_exclusive_group()
    login_mode.add_argument(
        "--interactive",
        "--force-interactive",
        dest="force_interactive",
        action="store_true",
        default=None,
        help="强制使用交互式浏览器登录",
    )
    login_mode.add_argument(
        "--auto-only",
        "--no-force-interactive",
        dest="force_interactive",
        action="store_false",
        help="仅尝试自动登录，不弹出交互式浏览器",
    )
    add_wait_arguments(p_login, default_timeout=600.0)
    set_command_meta(p_login, _handle_login, plugin_dependency=PLUGIN_ID, supports_wait=True)

    p_verify = selection_sub.add_parser("verify", help="验证已保存的本科教务会话")
    add_wait_arguments(p_verify, default_timeout=120.0)
    set_command_meta(p_verify, _handle_verify, plugin_dependency=PLUGIN_ID, supports_wait=True)

    p_logout = selection_sub.add_parser("logout", help="清除本地本科教务会话")
    set_command_meta(p_logout, _handle_logout, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_refresh = selection_sub.add_parser("refresh", help="刷新选课视图缓存")
    p_refresh.add_argument(
        "--view",
        choices=SELECTION_VIEWS,
        default="major-plan",
        help="要刷新的选课视图（默认 major-plan）",
    )
    p_refresh.add_argument(
        "--batch",
        default="",
        help="可选的选课批次 key",
    )
    add_wait_arguments(p_refresh, default_timeout=180.0)
    set_command_meta(p_refresh, _handle_refresh, plugin_dependency=PLUGIN_ID, supports_wait=True)

    p_info = selection_sub.add_parser("info", help="查看已缓存的选课课程信息")
    p_info.add_argument(
        "view",
        nargs="?",
        choices=SELECTION_VIEWS,
        default="major-plan",
        help="选课视图（默认 major-plan）",
    )
    set_command_meta(p_info, _handle_info, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_counts = selection_sub.add_parser("counts", help="获取实时课程选课人数与余量")
    set_command_meta(p_counts, _handle_counts, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_select = selection_sub.add_parser("select", help="选择指定课程编号的缓存课程")
    p_select.add_argument("lesson_id", type=int, help="课程编号（lesson_id）")
    p_select.add_argument(
        "--view",
        choices=SELECTION_VIEWS,
        default="major-plan",
        help="关联的选课视图（默认 major-plan）",
    )
    add_wait_arguments(p_select, default_timeout=120.0)
    set_command_meta(p_select, _handle_select, plugin_dependency=PLUGIN_ID, supports_wait=True)

    p_drop = selection_sub.add_parser("drop", help="退选指定课程编号的已选课程")
    p_drop.add_argument("lesson_id", type=int, help="课程编号（lesson_id）")
    p_drop.add_argument(
        "--view",
        choices=SELECTION_VIEWS,
        default="selected",
        help="关联的选课视图（默认 selected）",
    )
    add_wait_arguments(p_drop, default_timeout=120.0)
    set_command_meta(p_drop, _handle_drop, plugin_dependency=PLUGIN_ID, supports_wait=True)

    p_catalog = selection_sub.add_parser("catalog", help="查询全校开课目录")
    p_catalog.add_argument("--q", default="", help="搜索关键词")
    p_catalog.add_argument("--department", default="", help="开课院系")
    p_catalog.add_argument("--campus", default="", help="校区")
    p_catalog.add_argument("--weekday", choices=WEEKDAY_CHOICES, default="", help="上课星期（1-7）")
    p_catalog.add_argument(
        "--only-available",
        action="store_true",
        default=False,
        help="仅显示有余量课程",
    )
    p_catalog.add_argument("--sort-by", default="", help="排序字段")
    p_catalog.add_argument(
        "--sort-dir",
        choices=("asc", "desc"),
        default="asc",
        help="排序方向（asc 或 desc，默认 asc）",
    )
    p_catalog.add_argument("--page", type=int, default=1, help="页码（默认 1）")
    p_catalog.add_argument("--page-size", type=int, default=50, help="每页条数（默认 50）")
    set_command_meta(p_catalog, _handle_catalog, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_catalog_refresh = selection_sub.add_parser("catalog-refresh", help="刷新全校开课目录快照")
    p_catalog_refresh.add_argument("--semester", default="", help="可选的学期 ID")
    add_wait_arguments(p_catalog_refresh, default_timeout=300.0)
    set_command_meta(
        p_catalog_refresh,
        _handle_catalog_refresh,
        plugin_dependency=PLUGIN_ID,
        supports_wait=True,
    )

    p_auto = selection_sub.add_parser("auto", help="管理定时自动选课任务")
    auto_sub = p_auto.add_subparsers(dest="selection_auto_command", required=True)

    p_auto_list = auto_sub.add_parser("list", help="列出定时选课任务与调度器状态")
    set_command_meta(p_auto_list, _handle_auto_list, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_auto_add = auto_sub.add_parser("add", help="将课程加入定时选课队列")
    p_auto_add.add_argument("lesson_id", type=int, help="课程编号（lesson_id）")
    p_auto_add.add_argument(
        "--batch",
        default=None,
        help="可选的选课批次 key（指定时从全校开课目录入队）",
    )
    set_command_meta(p_auto_add, _handle_auto_add, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_auto_start = auto_sub.add_parser("start", help="启动/恢复定时选课任务")
    p_auto_start.add_argument("job_id", help="定时选课任务 ID")
    set_command_meta(p_auto_start, _handle_auto_start, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_auto_stop = auto_sub.add_parser("stop", help="停止定时选课任务")
    p_auto_stop.add_argument("job_id", help="定时选课任务 ID")
    set_command_meta(p_auto_stop, _handle_auto_stop, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_auto_delete = auto_sub.add_parser("delete", help="删除定时选课任务（需 --yes 确认）")
    p_auto_delete.add_argument("job_id", help="定时选课任务 ID")
    add_confirm_argument(p_auto_delete)
    set_command_meta(p_auto_delete, _handle_auto_delete, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_hy2 = selection_sub.add_parser("hy2", help="查看或检查 Hy2 内网代理状态")
    hy2_sub = p_hy2.add_subparsers(dest="selection_hy2_command", required=True)

    p_hy2_status = hy2_sub.add_parser("status", help="查看 Hy2 本地代理状态")
    set_command_meta(p_hy2_status, _handle_hy2_status, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_hy2_check = hy2_sub.add_parser("check", help="启动并检测 Hy2 到本科教务连通性")
    set_command_meta(p_hy2_check, _handle_hy2_check, plugin_dependency=PLUGIN_ID, supports_wait=False)


__all__ = ["register_selection_commands"]
