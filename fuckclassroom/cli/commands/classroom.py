"""Classroom plugin CLI commands."""

from __future__ import annotations

import argparse
from typing import Any
from urllib.parse import quote

from ..protocol import CliError, ExitCode
from ..transport import api_json
from ._common import (
    CommandContext,
    add_confirm_argument,
    add_wait_arguments,
    require_confirm,
    run_task_command,
    set_command_meta,
)

CLASSROOM_PREFIX = "/api/v1/plugins/classroom"
_DOWNLOAD_KINDS = ("video", "ppt", "transcript")


def _lesson_path(course_id: str, lesson_id: str, suffix: str) -> str:
    encoded_course = quote(course_id, safe="")
    encoded_lesson = quote(lesson_id, safe="")
    return f"{CLASSROOM_PREFIX}/courses/{encoded_course}/lessons/{encoded_lesson}{suffix}"


def _cmd_overview(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{CLASSROOM_PREFIX}/overview",
        query={
            "term_id": ctx.args.term,
            "refresh": bool(ctx.args.refresh),
        },
    )


def _cmd_terms(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{CLASSROOM_PREFIX}/terms",
        query={"refresh": bool(ctx.args.refresh)},
    )


def _cmd_courses(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{CLASSROOM_PREFIX}/courses",
        query={
            "term_id": ctx.args.term,
            "page": int(ctx.args.page),
            "page_size": int(ctx.args.page_size),
            "refresh": bool(ctx.args.refresh),
        },
    )


def _cmd_course(ctx: CommandContext) -> Any:
    encoded_course = quote(ctx.args.course_id, safe="")
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{CLASSROOM_PREFIX}/courses/{encoded_course}",
        query={"refresh": bool(ctx.args.refresh)},
    )


def _cmd_live(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        _lesson_path(ctx.args.course_id, ctx.args.lesson_id, "/live"),
        query={"after_id": int(ctx.args.after_id)},
    )


def _cmd_download(ctx: CommandContext) -> Any:
    kind: str | None = ctx.args.kind
    resource_id: str | None = ctx.args.resource_id
    download_all: bool = bool(ctx.args.download_all)

    if download_all and (kind is not None or resource_id is not None):
        raise CliError(
            "使用 --all 下载全部资源时不能同时指定 --kind 或 --resource-id",
            code="invalid_arguments",
            exit_code=ExitCode.INVALID_USAGE,
        )
    if resource_id is not None and (not resource_id.isascii() or not resource_id.isdecimal()):
        raise CliError(
            "--resource-id 必须由数字组成",
            code="invalid_arguments",
            exit_code=ExitCode.INVALID_USAGE,
        )

    body: dict[str, Any] = {
        "resource_kind": kind,
        "resource_id": resource_id,
        "download_all": download_all,
    }
    return run_task_command(
        ctx,
        "POST",
        _lesson_path(ctx.args.course_id, ctx.args.lesson_id, "/download"),
        json_body=body,
    )


def _cmd_downloads_list(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{CLASSROOM_PREFIX}/downloads",
    )


def _cmd_downloads_delete(ctx: CommandContext) -> Any:
    relative_path: str = ctx.args.relative_path
    require_confirm(ctx.args, f"删除下载文件 {relative_path}")
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{CLASSROOM_PREFIX}/downloads/delete",
        json_body={"relative_path": relative_path},
    )


def _cmd_login(ctx: CommandContext) -> Any:
    return run_task_command(ctx, "POST", f"{CLASSROOM_PREFIX}/auth/login")


def _cmd_verify(ctx: CommandContext) -> Any:
    return run_task_command(ctx, "POST", f"{CLASSROOM_PREFIX}/auth/verify")


def _cmd_logout(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "POST", f"{CLASSROOM_PREFIX}/auth/logout")


def register_classroom_commands(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Register the `classroom` command group and its subcommands."""
    p_classroom = subparsers.add_parser(
        "classroom",
        help="课程录播平台查询、下载与登录管理",
    )
    classroom_sub = p_classroom.add_subparsers(dest="classroom_command", required=True)

    # classroom overview
    p_overview = classroom_sub.add_parser("overview", help="获取课程录播总览数据")
    p_overview.add_argument("--term", default=None, help="指定学期 ID")
    p_overview.add_argument("--refresh", action="store_true", default=False, help="强制刷新缓存")
    set_command_meta(p_overview, _cmd_overview, plugin_dependency="classroom", supports_wait=False)

    # classroom terms
    p_terms = classroom_sub.add_parser("terms", help="列出可用学期")
    p_terms.add_argument("--refresh", action="store_true", default=False, help="强制刷新学期列表")
    set_command_meta(p_terms, _cmd_terms, plugin_dependency="classroom", supports_wait=False)

    # classroom courses
    p_courses = classroom_sub.add_parser("courses", help="列出指定学期的课程")
    p_courses.add_argument("--term", default=None, help="按学期 ID 筛选")
    p_courses.add_argument("--page", type=int, default=1, help="页码（默认 1）")
    p_courses.add_argument("--page-size", dest="page_size", type=int, default=100, help="每页数量（1-100，默认 100）")
    p_courses.add_argument("--refresh", action="store_true", default=False, help="强制刷新课程列表")
    set_command_meta(p_courses, _cmd_courses, plugin_dependency="classroom", supports_wait=False)

    # classroom course <course_id>
    p_course = classroom_sub.add_parser("course", help="查看课程详情与课次列表")
    p_course.add_argument("course_id", help="课程 ID")
    p_course.add_argument("--refresh", action="store_true", default=False, help="强制刷新课程详情")
    set_command_meta(p_course, _cmd_course, plugin_dependency="classroom", supports_wait=False)

    # classroom live <course_id> <lesson_id>
    p_live = classroom_sub.add_parser("live", help="查看课次直播状态与课件快照")
    p_live.add_argument("course_id", help="课程 ID")
    p_live.add_argument("lesson_id", help="课次 ID")
    p_live.add_argument("--after-id", dest="after_id", type=int, default=0, help="增量获取直播课件的起始 ID（默认 0）")
    set_command_meta(p_live, _cmd_live, plugin_dependency="classroom", supports_wait=False)

    # classroom download <course_id> <lesson_id>
    p_download = classroom_sub.add_parser("download", help="下载课次录播视频、PPT 或平台转写")
    p_download.add_argument("course_id", help="课程 ID")
    p_download.add_argument("lesson_id", help="课次 ID")
    p_download.add_argument("--kind", choices=_DOWNLOAD_KINDS, default=None, help="资源类型（video|ppt|transcript）")
    p_download.add_argument("--resource-id", dest="resource_id", default=None, help="指定单个资源 ID")
    p_download.add_argument("--all", dest="download_all", action="store_true", default=False, help="下载该课次全部可下载资源")
    add_wait_arguments(p_download, default_timeout=600.0)
    set_command_meta(p_download, _cmd_download, plugin_dependency="classroom", supports_wait=True)

    # classroom downloads (list | delete)
    p_downloads = classroom_sub.add_parser("downloads", help="管理已下载的本地课程文件")
    downloads_sub = p_downloads.add_subparsers(dest="downloads_command", required=True)

    p_dl_list = downloads_sub.add_parser("list", help="列出已下载的文件")
    set_command_meta(p_dl_list, _cmd_downloads_list, plugin_dependency="classroom", supports_wait=False)

    p_dl_delete = downloads_sub.add_parser("delete", help="删除指定的已下载文件")
    p_dl_delete.add_argument("relative_path", help="相对下载目录的文件路径")
    add_confirm_argument(p_dl_delete)
    set_command_meta(p_dl_delete, _cmd_downloads_delete, plugin_dependency="classroom", supports_wait=False)

    # classroom login / verify / logout
    p_login = classroom_sub.add_parser("login", help="登录课程录播平台")
    add_wait_arguments(p_login, default_timeout=600.0)
    set_command_meta(p_login, _cmd_login, plugin_dependency="classroom", supports_wait=True)

    p_verify = classroom_sub.add_parser("verify", help="验证或自动恢复课程录播会话")
    add_wait_arguments(p_verify, default_timeout=120.0)
    set_command_meta(p_verify, _cmd_verify, plugin_dependency="classroom", supports_wait=True)

    p_logout = classroom_sub.add_parser("logout", help="清除本地课程录播会话")
    set_command_meta(p_logout, _cmd_logout, plugin_dependency="classroom", supports_wait=False)


__all__ = ["register_classroom_commands"]
