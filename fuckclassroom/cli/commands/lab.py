"""Lab Selection (`lab`) CLI commands."""

from __future__ import annotations

import argparse
from typing import Any
from urllib.parse import quote

from ..transport import api_json
from ._common import (
    CommandContext,
    add_wait_arguments,
    run_task_command,
    set_command_meta,
)

PLUGIN_ID = "lab_selection"
API_PREFIX = f"/api/v1/plugins/{PLUGIN_ID}"


def _handle_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/status")


def _handle_login(ctx: CommandContext) -> Any:
    return run_task_command(ctx, "POST", f"{API_PREFIX}/auth/login")


def _handle_courses(ctx: CommandContext) -> Any:
    query: dict[str, Any] = {"page": ctx.args.page}
    if ctx.args.semester:
        query["semester"] = ctx.args.semester
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/courses", query=query)


def _handle_subjects(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{API_PREFIX}/subjects",
        query={"task_id": ctx.args.task_id},
    )


def _handle_slots(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "GET",
        f"{API_PREFIX}/slots",
        query={
            "task_id": ctx.args.task_id,
            "subject_id": ctx.args.subject_id,
        },
    )


def _handle_select(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/select",
        json_body={
            "task_id": ctx.args.task_id,
            "group_id": ctx.args.group_id,
            "subject_id": ctx.args.subject_id,
            "item_ids": ctx.args.item_ids,
        },
    )


def _handle_drop(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/drop",
        json_body={
            "task_id": ctx.args.task_id,
            "group_id": ctx.args.group_id,
            "subject_id": ctx.args.subject_id,
        },
    )


def _handle_waitlist_list(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/waitlist")


def _handle_waitlist_add(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/waitlist",
        json_body={
            "task_id": ctx.args.task_id,
            "group_id": ctx.args.group_id,
            "subject_id": ctx.args.subject_id,
            "item_ids": ctx.args.item_ids,
            "label": ctx.args.label,
            "interval": ctx.args.interval,
        },
    )


def _handle_waitlist_cancel(ctx: CommandContext) -> Any:
    entry_id = quote(str(ctx.args.entry_id), safe="")
    return api_json(ctx.require_transport(), "DELETE", f"{API_PREFIX}/waitlist/{entry_id}")


def register_lab_commands(subparsers: argparse._SubParsersAction) -> None:
    """Register the `lab` command group."""
    lab_parser = subparsers.add_parser(
        "lab",
        help="实验课查询、选课、退选与候补队列管理",
    )
    lab_sub = lab_parser.add_subparsers(dest="lab_command", required=True)

    p_status = lab_sub.add_parser("status", help="查看实验课会话与候补状态")
    set_command_meta(p_status, _handle_status, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_login = lab_sub.add_parser("login", help="登录实验教学选课系统")
    add_wait_arguments(p_login, default_timeout=600.0)
    set_command_meta(p_login, _handle_login, plugin_dependency=PLUGIN_ID, supports_wait=True)

    p_courses = lab_sub.add_parser("courses", help="列出可选实验课程")
    p_courses.add_argument("--semester", default="", help="可选的学期标识")
    p_courses.add_argument("--page", type=int, default=1, help="页码（默认 1）")
    set_command_meta(p_courses, _handle_courses, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_subjects = lab_sub.add_parser("subjects", help="列出实验课程下的实验项目")
    p_subjects.add_argument("--task-id", required=True, help="实验教学任务 ID")
    set_command_meta(p_subjects, _handle_subjects, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_slots = lab_sub.add_parser("slots", help="列出实验项目的可选时段/分组")
    p_slots.add_argument("--task-id", required=True, help="实验教学任务 ID")
    p_slots.add_argument("--subject-id", required=True, help="实验项目 ID")
    set_command_meta(p_slots, _handle_slots, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_select = lab_sub.add_parser("select", help="提交实验课选课")
    p_select.add_argument("--task-id", required=True, help="实验教学任务 ID")
    p_select.add_argument("--group-id", default="", help="实验分组 ID")
    p_select.add_argument("--subject-id", default="", help="实验项目 ID")
    p_select.add_argument("--item-ids", default="", help="逗号分隔的实验时段/条目 ID")
    set_command_meta(p_select, _handle_select, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_drop = lab_sub.add_parser("drop", help="退选实验课")
    p_drop.add_argument("--task-id", required=True, help="实验教学任务 ID")
    p_drop.add_argument("--group-id", default="", help="实验分组 ID")
    p_drop.add_argument("--subject-id", default="", help="实验项目 ID")
    set_command_meta(p_drop, _handle_drop, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_waitlist = lab_sub.add_parser("waitlist", help="管理实验课候补队列")
    waitlist_sub = p_waitlist.add_subparsers(dest="lab_waitlist_command", required=True)

    p_wl_list = waitlist_sub.add_parser("list", help="列出所有实验课候补任务")
    set_command_meta(p_wl_list, _handle_waitlist_list, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_wl_add = waitlist_sub.add_parser("add", help="添加实验课候补任务")
    p_wl_add.add_argument("--task-id", required=True, help="实验教学任务 ID")
    p_wl_add.add_argument("--group-id", default="", help="实验分组 ID")
    p_wl_add.add_argument("--subject-id", default="", help="实验项目 ID")
    p_wl_add.add_argument("--item-ids", default="", help="逗号分隔的实验时段/条目 ID")
    p_wl_add.add_argument("--label", default="", help="可选的候补任务标签")
    p_wl_add.add_argument(
        "--interval",
        type=int,
        default=30,
        help="轮询间隔秒数（15-3600，默认 30）",
    )
    set_command_meta(p_wl_add, _handle_waitlist_add, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_wl_cancel = waitlist_sub.add_parser("cancel", help="取消指定实验课候补任务")
    p_wl_cancel.add_argument("entry_id", help="候补任务 ID")
    set_command_meta(p_wl_cancel, _handle_waitlist_cancel, plugin_dependency=PLUGIN_ID, supports_wait=False)


__all__ = ["register_lab_commands"]
