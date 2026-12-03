"""Processing, AI summary, OCR, and ASR/transcription CLI commands."""

from __future__ import annotations

import argparse
from typing import Any
from urllib.parse import quote

from ..protocol import CliError, ExitCode
from ..transport import api_json
from ._common import (
    CommandContext,
    CommandResult,
    add_confirm_argument,
    add_wait_arguments,
    require_confirm,
    run_task_command,
    set_command_meta,
)

PROCESSING_PREFIX = "/api/v1/plugins/processing"
AI_PREFIX = "/api/v1/plugins/ai_summary"
OCR_PREFIX = "/api/v1/plugins/ocr"
ASR_PREFIX = "/api/v1/plugins/transcription"


def _lesson_path(prefix: str, course_id: str, lesson_id: str, suffix: str) -> str:
    encoded_course = quote(course_id, safe="")
    encoded_lesson = quote(lesson_id, safe="")
    return f"{prefix}/courses/{encoded_course}/lessons/{encoded_lesson}{suffix}"


def _extract_raw_text(record: Any) -> str:
    if isinstance(record, dict):
        for key in ("markdown", "text"):
            content = record.get(key)
            if isinstance(content, str):
                return content
    raise CliError(
        "接口返回的产物缺少文本内容",
        code="invalid_response",
        exit_code=ExitCode.RUNTIME_ERROR,
    )


# ---------------------------------------------------------------------------
# processing
# ---------------------------------------------------------------------------


def _cmd_extract(ctx: CommandContext) -> Any:
    run_ocr: bool | None = ctx.args.run_ocr
    return run_task_command(
        ctx,
        "POST",
        _lesson_path(PROCESSING_PREFIX, ctx.args.course_id, ctx.args.lesson_id, "/extract"),
        json_body={"run_ocr": run_ocr},
    )


def _cmd_outputs(ctx: CommandContext) -> Any:
    file_name: str | None = ctx.args.file
    raw: bool = bool(ctx.args.raw)

    if raw and file_name is None:
        raise CliError(
            "使用 --raw 输出原始内容时必须通过 --file 指定产物文件名",
            code="invalid_arguments",
            exit_code=ExitCode.INVALID_USAGE,
            hint="例如：--file combined.md --raw",
        )

    data = api_json(
        ctx.require_transport(),
        "GET",
        _lesson_path(PROCESSING_PREFIX, ctx.args.course_id, ctx.args.lesson_id, "/outputs"),
    )
    if file_name is None:
        return data

    outputs_map = data.get("outputs") if isinstance(data, dict) else None
    record = outputs_map.get(file_name) if isinstance(outputs_map, dict) else None
    if record is None:
        available = sorted(outputs_map.keys()) if isinstance(outputs_map, dict) else []
        hint = (
            f"可用产物：{', '.join(available)}"
            if available
            else "该课次暂无产物，请先执行 `processing extract`"
        )
        raise CliError(
            f"课次产物不存在：{file_name}",
            code="output_not_found",
            exit_code=ExitCode.NOT_FOUND,
            hint=hint,
        )

    if raw:
        return CommandResult(data=record, raw_text=_extract_raw_text(record))

    meta_without_outputs = (
        {key: value for key, value in data.items() if key != "outputs"}
        if isinstance(data, dict)
        else {}
    )
    return {
        **meta_without_outputs,
        "file": file_name,
        "output": record,
    }


# ---------------------------------------------------------------------------
# ai (ai_summary)
# ---------------------------------------------------------------------------


def _cmd_ai_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{AI_PREFIX}/status")


def _cmd_ai_summarize(ctx: CommandContext) -> Any:
    return run_task_command(
        ctx,
        "POST",
        _lesson_path(AI_PREFIX, ctx.args.course_id, ctx.args.lesson_id, "/summarize"),
    )


def _cmd_ai_summary(ctx: CommandContext) -> Any:
    data = api_json(
        ctx.require_transport(),
        "GET",
        _lesson_path(AI_PREFIX, ctx.args.course_id, ctx.args.lesson_id, "/summary"),
    )
    if ctx.args.raw:
        return CommandResult(data=data, raw_text=_extract_raw_text(data))
    return data


# ---------------------------------------------------------------------------
# ocr
# ---------------------------------------------------------------------------


def _cmd_ocr_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{OCR_PREFIX}/status")


def _cmd_ocr_clear_cache(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "POST", f"{OCR_PREFIX}/cache/clear")


# ---------------------------------------------------------------------------
# asr (transcription)
# ---------------------------------------------------------------------------


def _cmd_asr_status(ctx: CommandContext) -> Any:
    return api_json(ctx.require_transport(), "GET", f"{ASR_PREFIX}/status")


def _cmd_asr_download(ctx: CommandContext) -> Any:
    model_name: str | None = ctx.args.model
    return run_task_command(
        ctx,
        "POST",
        f"{ASR_PREFIX}/models/download",
        json_body={"model": model_name},
    )


def _cmd_asr_delete(ctx: CommandContext) -> Any:
    model_name: str = ctx.args.model_name
    require_confirm(ctx.args, f"删除本地语音模型 {model_name}")
    encoded_model = quote(model_name, safe="/")
    return api_json(
        ctx.require_transport(),
        "DELETE",
        f"{ASR_PREFIX}/models/{encoded_model}",
    )


def register_processing_commands(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Register `processing`, `ai`, `ocr`, and `asr` command groups."""
    # --- processing ---
    p_processing = subparsers.add_parser(
        "processing",
        help="课次文本提取与产物读取",
    )
    processing_sub = p_processing.add_subparsers(dest="processing_command", required=True)

    p_extract = processing_sub.add_parser("extract", help="提取课次转写、PPT 文本与合并稿")
    p_extract.add_argument("course_id", help="课程 ID")
    p_extract.add_argument("lesson_id", help="课次 ID")
    ocr_group = p_extract.add_mutually_exclusive_group()
    ocr_group.add_argument(
        "--ocr",
        dest="run_ocr",
        action="store_true",
        default=argparse.SUPPRESS,
        help="强制启用课件 OCR",
    )
    ocr_group.add_argument(
        "--no-ocr",
        dest="run_ocr",
        action="store_false",
        default=argparse.SUPPRESS,
        help="禁用课件 OCR",
    )
    p_extract.set_defaults(run_ocr=None)
    add_wait_arguments(p_extract, default_timeout=1800.0)
    set_command_meta(p_extract, _cmd_extract, plugin_dependency="processing", supports_wait=True)

    p_outputs = processing_sub.add_parser("outputs", help="查看课次提取产物")
    p_outputs.add_argument("course_id", help="课程 ID")
    p_outputs.add_argument("lesson_id", help="课次 ID")
    p_outputs.add_argument(
        "--file",
        default=None,
        help="指定产物文件名（如 combined.md、transcript.md、ppt_ocr.md、summary.md）",
    )
    p_outputs.add_argument(
        "--raw",
        action="store_true",
        default=False,
        help="直接输出原始文本内容（需配合 --file 使用）",
    )
    set_command_meta(p_outputs, _cmd_outputs, plugin_dependency="processing", supports_wait=False)

    # --- ai ---
    p_ai = subparsers.add_parser("ai", help="AI 课程总结服务与产物查询")
    ai_sub = p_ai.add_subparsers(dest="ai_command", required=True)

    p_ai_status = ai_sub.add_parser("status", help="查看 AI 服务配置状态")
    set_command_meta(p_ai_status, _cmd_ai_status, plugin_dependency="ai_summary", supports_wait=False)

    p_ai_summarize = ai_sub.add_parser("summarize", help="为指定课次生成 AI 总结")
    p_ai_summarize.add_argument("course_id", help="课程 ID")
    p_ai_summarize.add_argument("lesson_id", help="课次 ID")
    add_wait_arguments(p_ai_summarize, default_timeout=600.0)
    set_command_meta(p_ai_summarize, _cmd_ai_summarize, plugin_dependency="ai_summary", supports_wait=True)

    p_ai_summary = ai_sub.add_parser("summary", help="获取指定课次已生成的 AI 总结")
    p_ai_summary.add_argument("course_id", help="课程 ID")
    p_ai_summary.add_argument("lesson_id", help="课次 ID")
    p_ai_summary.add_argument("--raw", action="store_true", default=False, help="直接输出原始 Markdown 文本")
    set_command_meta(p_ai_summary, _cmd_ai_summary, plugin_dependency="ai_summary", supports_wait=False)

    # --- ocr ---
    p_ocr = subparsers.add_parser("ocr", help="本地课件 OCR 状态与缓存管理")
    ocr_sub = p_ocr.add_subparsers(dest="ocr_command", required=True)

    p_ocr_status = ocr_sub.add_parser("status", help="查看 OCR 插件运行状态")
    set_command_meta(p_ocr_status, _cmd_ocr_status, plugin_dependency="ocr", supports_wait=False)

    p_ocr_clear = ocr_sub.add_parser("clear-cache", help="清理本地 OCR 结果缓存")
    set_command_meta(p_ocr_clear, _cmd_ocr_clear_cache, plugin_dependency="ocr", supports_wait=False)

    # --- asr (alias: transcription) ---
    p_asr = subparsers.add_parser(
        "asr",
        aliases=["transcription"],
        help="本地语音转写（Whisper/ASR）模型管理",
    )
    asr_sub = p_asr.add_subparsers(dest="asr_command", required=True)

    p_asr_status = asr_sub.add_parser("status", help="查看本地语音转写服务与模型状态")
    set_command_meta(p_asr_status, _cmd_asr_status, plugin_dependency="transcription", supports_wait=False)

    p_asr_download = asr_sub.add_parser("download", help="下载本地语音转写模型")
    p_asr_download.add_argument("--model", default=None, help="模型名称（默认下载当前配置的模型）")
    add_wait_arguments(p_asr_download, default_timeout=1800.0)
    set_command_meta(p_asr_download, _cmd_asr_download, plugin_dependency="transcription", supports_wait=True)

    p_asr_delete = asr_sub.add_parser("delete", help="删除已下载的本地语音模型")
    p_asr_delete.add_argument("model_name", help="模型名称（例如 small 或 Systran/faster-whisper-small）")
    add_confirm_argument(p_asr_delete)
    set_command_meta(p_asr_delete, _cmd_asr_delete, plugin_dependency="transcription", supports_wait=False)


__all__ = ["register_processing_commands"]
