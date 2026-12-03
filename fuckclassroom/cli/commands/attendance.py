"""Attendance & Ketangpai (`attendance`) CLI commands."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..protocol import CliError, ExitCode, classify_http_error
from ..transport import CliTransport, _discover_enabled_plugins, api_json
from ._common import (
    CommandContext,
    read_secret_arg,
    set_command_meta,
)

PLUGIN_ID = "attendance"
API_PREFIX = f"/api/v1/plugins/{PLUGIN_ID}"


def _fetch_and_save_captcha(
    transport: CliTransport,
    session_id: str,
    output_path: Path,
) -> tuple[Path, int, str]:
    captcha_path = f"{API_PREFIX}/ketangpai/sms/captcha"
    response = transport.request(
        "GET",
        captcha_path,
        query={"session_id": session_id},
        headers={"Accept": "image/*"},
    )
    if response.status != 200:
        enabled = _discover_enabled_plugins(transport) if response.status == 404 else None
        raise classify_http_error(
            response.status,
            response.detail(),
            path=captcha_path,
            enabled_plugins=enabled,
        )
    content_type = response.header("content-type")
    if not response.body or not content_type.lower().startswith("image/"):
        raise CliError(
            "接口未返回图形验证码图片",
            code="invalid_response",
            exit_code=ExitCode.RUNTIME_ERROR,
        )

    try:
        dest = output_path.resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(response.body)
    except OSError as exc:
        raise CliError(
            f"无法保存图形验证码到 {output_path}：{exc}",
            code="io_error",
            exit_code=ExitCode.RUNTIME_ERROR,
        ) from exc
    return dest, len(response.body), content_type


def _handle_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/status")


def _handle_qr_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{API_PREFIX}/qr/status")


def _handle_ketangpai_login(ctx: CommandContext) -> Any:
    password = read_secret_arg(
        value=ctx.args.password,
        from_stdin=ctx.args.password_stdin,
        env_var=ctx.args.password_env,
        prompt="课堂派密码: ",
        non_interactive=ctx.non_interactive,
    )
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/ketangpai/login",
        json_body={
            "account": ctx.args.account,
            "password": password,
        },
    )


def _handle_ketangpai_verify(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "POST", f"{API_PREFIX}/ketangpai/verify")


def _handle_ketangpai_logout(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "POST", f"{API_PREFIX}/ketangpai/logout")


def _handle_ketangpai_sms_start(ctx: CommandContext) -> Any:
    mobile = ctx.args.mobile.strip()
    if len(mobile) != 11 or not mobile.startswith("1") or not mobile.isdecimal():
        raise CliError(
            "--mobile 必须是以 1 开头的 11 位手机号",
            code="invalid_arguments",
            exit_code=ExitCode.INVALID_USAGE,
        )
    transport = ctx.require_transport()
    payload = api_json(
        transport,
        "POST",
        f"{API_PREFIX}/ketangpai/sms/start",
        json_body={"mobile": mobile},
    )
    if ctx.args.save_captcha:
        session_id = payload.get("session_id") if isinstance(payload, dict) else None
        if not isinstance(session_id, str) or not session_id:
            raise CliError(
                "短信登录会话启动成功但未返回 session_id",
                code="invalid_response",
                exit_code=ExitCode.RUNTIME_ERROR,
            )
        saved_path, size_bytes, content_type = _fetch_and_save_captcha(
            transport,
            session_id,
            Path(ctx.args.save_captcha),
        )
        payload = {
            **payload,
            "captcha_file": str(saved_path),
            "captcha_size_bytes": size_bytes,
            "captcha_content_type": content_type,
        }
    return payload


def _handle_ketangpai_sms_captcha(ctx: CommandContext) -> Any:
    saved_path, size_bytes, content_type = _fetch_and_save_captcha(
        ctx.require_transport(),
        ctx.args.session_id,
        Path(ctx.args.output),
    )
    return {
        "ok": True,
        "session_id": ctx.args.session_id,
        "output_file": str(saved_path),
        "size_bytes": size_bytes,
        "content_type": content_type,
    }


def _handle_ketangpai_sms_send(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/ketangpai/sms/send",
        json_body={
            "session_id": ctx.args.session_id,
            "captcha": ctx.args.captcha,
        },
    )


def _handle_ketangpai_sms_verify(ctx: CommandContext) -> Any:
    return api_json(
        ctx.require_transport(),
        "POST",
        f"{API_PREFIX}/ketangpai/sms/verify",
        json_body={
            "session_id": ctx.args.session_id,
            "code": ctx.args.code,
        },
    )


def register_attendance_commands(subparsers: argparse._SubParsersAction) -> None:
    """Register the `attendance` command group."""
    attendance_parser = subparsers.add_parser(
        "attendance",
        help="考勤状态、二维码扫描器状态与课堂派账号管理",
    )
    attendance_sub = attendance_parser.add_subparsers(
        dest="attendance_command",
        required=True,
    )

    p_status = attendance_sub.add_parser("status", help="查看考勤插件整体状态")
    set_command_meta(p_status, _handle_status, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_qr_status = attendance_sub.add_parser("qr-status", help="查看二维码扫描器状态")
    set_command_meta(p_qr_status, _handle_qr_status, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_ktp = attendance_sub.add_parser("ketangpai", help="课堂派账号登录与会话管理")
    ktp_sub = p_ktp.add_subparsers(dest="attendance_ketangpai_command", required=True)

    p_ktp_login = ktp_sub.add_parser("login", help="使用账号和密码登录课堂派")
    p_ktp_login.add_argument("--account", required=True, help="课堂派账号（手机号/邮箱）")
    pw_group = p_ktp_login.add_mutually_exclusive_group()
    pw_group.add_argument("--password", default=None, help="直接传入密码（不推荐）")
    pw_group.add_argument(
        "--password-stdin",
        action="store_true",
        default=False,
        help="从标准输入读取密码",
    )
    pw_group.add_argument(
        "--password-env",
        default=None,
        help="从指定环境变量读取密码",
    )
    set_command_meta(p_ktp_login, _handle_ketangpai_login, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_ktp_verify = ktp_sub.add_parser("verify", help="验证已保存的课堂派会话")
    set_command_meta(p_ktp_verify, _handle_ketangpai_verify, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_ktp_logout = ktp_sub.add_parser("logout", help="清除本地课堂派会话")
    set_command_meta(p_ktp_logout, _handle_ketangpai_logout, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_sms_start = ktp_sub.add_parser("sms-start", help="发起课堂派短信验证码登录会话")
    p_sms_start.add_argument("--mobile", required=True, help="11 位中国大陆手机号")
    p_sms_start.add_argument(
        "--save-captcha",
        default=None,
        help="可选：立即拉取图形验证码并保存到指定路径",
    )
    set_command_meta(p_sms_start, _handle_ketangpai_sms_start, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_sms_captcha = ktp_sub.add_parser("sms-captcha", help="下载课堂派短信登录图形验证码")
    p_sms_captcha.add_argument("--session-id", required=True, help="短信登录会话 ID")
    p_sms_captcha.add_argument("--output", required=True, help="验证码图片保存路径")
    set_command_meta(p_sms_captcha, _handle_ketangpai_sms_captcha, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_sms_send = ktp_sub.add_parser("sms-send", help="提交图形验证码并发送短信动态码")
    p_sms_send.add_argument("--session-id", required=True, help="短信登录会话 ID")
    p_sms_send.add_argument("--captcha", required=True, help="图形验证码识别结果")
    set_command_meta(p_sms_send, _handle_ketangpai_sms_send, plugin_dependency=PLUGIN_ID, supports_wait=False)

    p_sms_verify = ktp_sub.add_parser("sms-verify", help="验证短信动态码并完成课堂派登录")
    p_sms_verify.add_argument("--session-id", required=True, help="短信登录会话 ID")
    p_sms_verify.add_argument("--code", required=True, help="收到的短信验证码")
    set_command_meta(p_sms_verify, _handle_ketangpai_sms_verify, plugin_dependency=PLUGIN_ID, supports_wait=False)


__all__ = ["register_attendance_commands"]
