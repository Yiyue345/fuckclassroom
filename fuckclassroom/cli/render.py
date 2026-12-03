"""Output rendering, stdout/stderr isolation, and CLI logging configuration."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any, TextIO

from .protocol import CliError, error_envelope, success_envelope


_ANSI_ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[ -/]*[@-_]"
)
_RESET = "\x1b[0m"
_EMPTY = "—"
_TASK_STATUS = {
    "pending": "等待中", "queued": "排队中", "running": "运行中",
    "succeeded": "已成功", "failed": "已失败", "cancelled": "已取消",
}


def ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetStdHandle.argtypes = (wintypes.DWORD,)
            kernel.GetStdHandle.restype = wintypes.HANDLE
            kernel.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            kernel.SetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            for stream_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
                handle = kernel.GetStdHandle(stream_id)
                mode = wintypes.DWORD()
                if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                    kernel.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except (AttributeError, OSError):
            pass


def configure_cli_logging(*, verbose: bool = False) -> None:
    """Route all Python logging strictly to stderr so stdout stays machine-clean."""
    level = logging.DEBUG if verbose else logging.WARNING
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("uvicorn", "uvicorn.access", "uvicorn.error", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.INFO if verbose else logging.ERROR)


def _is_tty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def resolve_format(requested: str, stdout: TextIO) -> str:
    if requested != "auto":
        return requested
    return "text" if _is_tty(stdout) else "json"


def _char_width(char: str) -> int:
    if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def display_width(text: str) -> int:
    return sum(_char_width(char) for char in _ANSI_ESCAPE.sub("", text))


def truncate_display(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    parts = []
    width = 0
    index = 0
    styled = False
    while index < len(text):
        escape = _ANSI_ESCAPE.match(text, index)
        if escape:
            # Keep SGR colors without leaving an open link or another terminal control.
            sequence = escape.group()
            if sequence.startswith("\x1b[") and sequence.endswith("m"):
                parts.append(sequence)
                styled = True
            index = escape.end()
            continue
        char = text[index]
        width += _char_width(char)
        if width >= max_width:
            break
        parts.append(char)
        index += 1
    parts.append("…")
    if styled:
        parts.append(_RESET)
    return "".join(parts)


def pad_display(text: str, width: int) -> str:
    return text + " " * max(0, width - display_width(text))


def _paint(text: str, code: int, color: bool) -> str:
    return f"\x1b[{code}m{text}{_RESET}" if color else text


def _format_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    cells = [[_one_line(cell) for cell in row] for row in rows]
    if not cells:
        return "暂无记录"
    widths = [display_width(header) for header in headers]
    for row in cells:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], display_width(cell))
    lines = [headers, ["-" * width for width in widths], *cells]
    return "\n".join(
        "  ".join(pad_display(cell, width) for cell, width in zip(row, widths)).rstrip()
        for row in lines
    )


def _scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _one_line(value: Any) -> str:
    return " ".join(_scalar(value).replace("\t", " ").splitlines())


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _records(value: Any) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _pick(row: dict, *keys: str) -> Any:
    return next((row[key] for key in keys if row.get(key) not in (None, "")), "")


def _card(title: str, *fields: tuple[str, Any]) -> str:
    lines = [title]
    lines.extend(f"{label}：{_one_line(value)}" for label, value in fields if value not in (None, ""))
    return "\n".join(lines)


def _flag(value: Any, yes: str, no: str, unknown: str = _EMPTY) -> str:
    return yes if value is True else no if value is False else unknown


def _ratio(numerator: Any, denominator: Any) -> str:
    return _EMPTY if numerator is None and denominator is None else (
        f"{_scalar(numerator) or _EMPTY}/{_scalar(denominator) or _EMPTY}"
    )


def _number(value: Any, unit: str) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}{unit}"
    return f"{value:g}{unit}" if isinstance(value, float) else _scalar(value)


def _time_range(start: Any, end: Any) -> str:
    return " 至 ".join(filter(None, (_scalar(start), _scalar(end))))


def _runtime_info(data: dict) -> str:
    plugins = _dict(data.get("plugins_summary"))
    tasks = _dict(data.get("tasks_summary"))
    counts = "  ".join(
        f"{label} {tasks.get(key, _EMPTY)}"
        for key, label in (("running", "运行"), ("succeeded", "成功"), ("failed", "失败"), ("cancelled", "取消"))
    )
    paths = _dict(data.get("paths"))
    return _card(
        "运行环境",
        ("版本", data.get("app_version")),
        ("Python", _pick(data, "python_version", "python")),
        ("Python 路径", data.get("python_executable")),
        ("Runtime 代数", data.get("runtime_generation")),
        ("插件（已启用/总数）", _ratio(plugins.get("enabled"), plugins.get("total"))),
        ("任务", counts),
        ("数据目录", paths.get("data_dir", data.get("data_dir"))),
        ("插件目录", paths.get("plugins_dir", data.get("plugins_dir"))),
        ("模型目录", paths.get("models_dir", data.get("models_dir"))),
        ("日志目录", paths.get("logs_dir", data.get("logs_dir"))),
        ("uv 缓存目录", paths.get("uv_cache_dir")),
        ("重新加载", "进行中" if data.get("reloading") else ""),
        ("加载错误", data.get("last_reload_error")),
    )


def _health(data: dict) -> str:
    state = _flag(data.get("ok"), "正常", "异常")
    uptime = data.get("uptime_seconds")
    duration = f"{uptime:.1f} 秒" if isinstance(uptime, (int, float)) else _scalar(uptime)
    return _card(
        f"运行状态：{state}",
        ("模式", data.get("mode")), ("PID", data.get("pid")), ("已运行", duration),
    )


def _daemon(data: dict) -> str:
    if "stopped" in data:
        state = "已停止" if data["stopped"] and data["was_running"] else (
            "未运行" if data["stopped"] else "停止失败"
        )
    elif data.get("already_running") is False and data.get("running"):
        state = "已启动"
    else:
        state = _flag(data.get("running"), "运行中", "未运行")
    address = data.get("url")
    if not address and data.get("host") and data.get("port") is not None:
        address = f"{data['host']}:{data['port']}"
    return _card(
        f"守护进程：{state}",
        ("PID", data.get("pid")), ("地址", address), ("状态文件", data.get("state_file")),
        ("日志路径", data.get("log_file")), ("启动日志", data.get("daemon_log_file")),
        ("数据目录", data.get("data_dir")), ("会话令牌", data.get("token")),
        ("已清理失效记录（PID）", data.get("stale_pid") if data.get("stale_cleaned") else None),
    )


_SYSTEM_NAMES = {
    "classroom": "课堂", "selection": "本科教务", "course_selection": "本科教务",
    "attendance": "课堂派", "ketangpai": "课堂派", "lab_selection": "实验选课", "webvpn": "WebVPN",
}


def _session_state(session: dict) -> str:
    if "is_logged_in" in session or "logged_in" in session:
        return _flag(_pick(session, "is_logged_in", "logged_in"), "已登录", "未登录")
    if session.get("is_saved") is False:
        return "未登录"
    if isinstance(session.get("is_valid"), bool):
        return _flag(session["is_valid"], "有效", "已失效")
    state = session.get("state")
    if isinstance(state, str) and state:
        return {
            "valid": "有效", "logged_in": "已登录", "ready": "有效", "authenticated": "有效",
            "login_required": "需要登录", "verification_required": "需要验证",
            "checking": "检查中", "error": "异常", "unavailable": "不可用",
            "unknown": "待验证", "expired": "已失效", "unreachable": "无法连接",
            "recovering": "恢复中", "failed": "失败", "logged_out": "已退出",
        }.get(state, state)
    return _flag(session.get("is_saved"), "待验证", "未登录")


def _accounts(data: dict) -> str:
    credentials = _dict(data.get("credentials"))
    saved = credentials.get("is_saved", credentials.get("has_credentials", data.get("has_credentials")))
    header = _card(
        f"统一登录凭据：{_flag(saved, '已保存', '未保存', '未知')}",
        ("账号", credentials.get("username", data.get("username"))),
        ("说明", credentials.get("message", data.get("credential_status"))),
    )
    sessions = _dict(data.get("sessions"))
    rows_by_name = {}
    for source in (sessions, _dict(sessions.get("plugins")), data.get("systems"), data.get("panels")):
        if isinstance(source, dict):
            entries = source.items()
        else:
            entries = (
                (_pick(row, "id", "key", "system", "name"), row) for row in _records(source)
            )
        for key, value in entries:
            if key == "plugins" or not isinstance(value, dict):
                continue
            system = _dict(value.get("session")) or value
            name = _pick(value, "label", "name", "title") or _SYSTEM_NAMES.get(key, key)
            rows_by_name[name] = (name, _session_state(system), _pick(system, "message", "reason"))
    return header + "\n\n" + _format_table(("系统", "会话状态", "说明"), rows_by_name.values())


def _plugins(data: dict, color: bool) -> str:
    rows = []
    for plugin in _records(data["status_rows"]):
        # The current registry reports current_enabled. Older payloads may use loaded.
        if plugin.get("current_enabled", plugin.get("loaded")):
            badge = _paint("已加载", 32, color)
        elif plugin.get("desired_enabled", plugin.get("enabled")):
            badge = _paint("已启用", 36, color)
        else:
            badge = _paint("未启用", 33, color)
        rows.append([plugin.get("id"), plugin.get("name"), plugin.get("version"), badge, plugin.get("description")])
    return _format_table(("插件 ID", "名称", "版本", "状态", "说明"), rows)


def _task_status(status: Any) -> str:
    return _TASK_STATUS.get(_scalar(status), _scalar(status) or _EMPTY)


def _task_list(data: dict) -> str:
    table = _format_table(
        ("任务 ID", "标题", "状态", "进度", "消息"),
        (
            (row.get("id"), row.get("title"), _task_status(row.get("status")),
             _number(row.get("progress"), "%"), truncate_display(_one_line(row.get("message")), 50))
            for row in _records(data.get("tasks"))
        ),
    )
    activities = _records(data.get("background_activities"))
    if activities:
        table += "\n\n后台活动\n" + _format_table(
            ("活动 ID", "状态", "说明"),
            ((row.get("id"), _task_status(row.get("status")), _pick(row, "label", "title", "kind"))
             for row in activities),
        )
    return table


def _task(task: dict) -> str:
    card = _card(
        _scalar(task.get("title")) or "任务",
        ("任务 ID", task.get("id")), ("状态", _task_status(task.get("status"))),
        ("进度", _number(task.get("progress"), "%")), ("消息", task.get("message")),
        ("当前步骤", task.get("detail_message")), ("步骤进度", _number(task.get("detail_progress"), "%")),
        ("错误", task.get("error")), ("结果", task.get("result_url")),
    )
    logs = task.get("logs")
    if isinstance(logs, list) and logs:
        lines = (
            "  ".join(_one_line(entry.get(key)) for key in ("timestamp", "level", "message")).strip()
            if isinstance(entry, dict) else _one_line(entry)
            for entry in logs[-8:]
        )
        card += "\n\n最近日志\n" + "\n".join(lines)
    return card


def _course_title(course: dict) -> str:
    return _scalar(_pick(course, "title", "course_name", "name"))


def _classroom_courses(data: dict) -> str:
    header = _card("课堂课程", ("学期", _pick(data, "term_id", "selected_term_id")), ("页码", data.get("page")))
    rows = (
        (_pick(course, "id", "course_id"), _course_title(course), _pick(course, "teacher", "teachers"),
         _pick(course, "term_name", "term_id"), course.get("lesson_count"))
        for course in _records(data["courses"])
    )
    return header + "\n" + _format_table(("课程 ID", "课程名称", "教师", "学期", "课次数"), rows)


def _collection_size(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return len(value)
    return _EMPTY if value is None else value


def _classroom_course(data: dict) -> str:
    course = data["course"]
    header = _card(
        _course_title(course) or "课程",
        ("课程 ID", _pick(course, "id", "course_id")), ("教师", _pick(course, "teacher", "teachers")),
        ("授课时间", _time_range(course.get("start_at"), course.get("end_at"))),
    )
    rows = (
        (_pick(lesson, "id", "lesson_id"), _pick(lesson, "title", "name"), _pick(lesson, "status_label", "status"),
         _collection_size(lesson.get("resources")), _collection_size(lesson.get("outputs")))
        for lesson in _records(data["lessons"])
    )
    return header + "\n\n" + _format_table(("课次 ID", "标题", "状态", "资源", "产物"), rows)


def _processing_outputs(data: dict) -> str:
    header = _card(
        "处理产物",
        ("课程", _pick(data, "course_title", "course_id")),
        ("课次", _pick(data, "lesson_title", "lesson_id")),
    )
    rows = []
    for name, record in data["outputs"].items():
        file = _dict(record)
        rows.append((name, _number(file.get("size_bytes"), " B"),
                     _pick(file, "modified_at", "updated_at"), _pick(file, "path", "relative_path")))
    table = _format_table(("文件名", "大小", "更新时间", "路径"), rows)
    tip = (
        f"打印 Markdown：python cli.py processing outputs {data['course_id']} {data['lesson_id']}"
        " --file combined.md --raw"
    )
    return "\n\n".join((header, table, tip))


def _selection_courses(rows: Any) -> str:
    return _format_table(
        ("课次 ID", "课程名称", "教师", "时间", "已选/容量"),
        (
            (_pick(course, "lesson_id", "id"), _course_title(course), _pick(course, "teachers", "teacher"),
             course.get("time"), _ratio(course.get("selected_count"), course.get("max_count")))
            for course in _records(rows)
        ),
    )


def _selection_batches(data: dict) -> str:
    batches = _records(data.get("batches"))
    current = _dict(data.get("current_batch"))
    current_id = _pick(current, "turn_id", "id")
    if not batches and current:
        batches = [current]
    rows = []
    for batch in batches:
        batch_id = _pick(batch, "turn_id", "id")
        state = _flag(batch.get("is_open"), "开放", "关闭", _pick(batch, "status_label", "status") or _EMPTY)
        if current_id != "" and current_id == batch_id:
            state += "（当前）"
        rows.append((batch_id, _pick(batch, "label", "name"), state,
                     _time_range(batch.get("start_at"), batch.get("end_at"))))
    return _format_table(("批次 ID", "批次", "状态", "选课时间"), rows)


def _hy2(data: dict) -> str:
    return _card(
        "Hy2 代理",
        ("配置", _flag(data.get("enabled"), "已启用", "未启用")),
        ("进程", _flag(data.get("running"), "运行中", "未运行")),
        ("连通性", _flag(data.get("healthy"), "可用", "不可用")),
        ("端口", data.get("port")), ("说明", data.get("message")),
    )


def _scheduler(data: dict) -> str:
    state = _flag(data.get("running"), "运行中", "未运行")
    return f"自动选课：{state}  进行中/总数 {_ratio(data.get('active'), data.get('total'))}"


def _selection_overview(data: dict) -> str:
    info = _dict(data.get("info"))
    session = _dict(data.get("session"))
    header = _card(
        "本科教务",
        ("会话", _session_state(session)), ("说明", session.get("message")), ("更新时间", info.get("updated_at")),
    )
    sections = [header, "选课批次\n" + _selection_batches(data)]
    if views := _records(info.get("views")):
        sections.append(_format_table(("选课信息", "课程数"), ((row.get("label"), row.get("count")) for row in views)))
    if isinstance(data.get("auto_selection"), dict):
        sections.append(_scheduler(data["auto_selection"]))
    if isinstance(data.get("hy2"), dict):
        sections.append(_hy2(data["hy2"]))
    return "\n\n".join(sections)


def _selection_info(info: dict) -> str:
    header = _card(
        _scalar(info.get("title")) or "选课信息",
        ("更新时间", info.get("updated_at")),
    )
    sections = [header, _selection_courses(info.get("courses", info.get("items")))]
    if info.get("batches") or info.get("current_batch"):
        sections.append("选课批次\n" + _selection_batches(info))
    return "\n\n".join(sections)


def _selection_catalog(data: dict) -> str:
    header = _card(
        "全校开课",
        ("页码", data.get("page")), ("匹配课程", data.get("total")), ("更新时间", data.get("updated_at")),
    )
    return header + "\n\n" + _selection_courses(data.get("items"))


def _selection_jobs(data: dict) -> str:
    rows = []
    for job in _records(data.get("jobs")):
        course = _dict(job.get("course"))
        rows.append((
            job.get("id"), job.get("lesson_id", course.get("lesson_id")),
            _course_title(course) or _course_title(job), job.get("batch_label"),
            _pick(job, "status_label", "status"), job.get("attempts"), job.get("message"),
        ))
    table = _format_table(("任务 ID", "课次 ID", "课程名称", "批次", "状态", "尝试次数", "消息"), rows)
    scheduler = data.get("scheduler")
    return _scheduler(scheduler) + "\n\n" + table if isinstance(scheduler, dict) else table


def _lab_courses(data: dict) -> str:
    header = _card("实验课程", ("学期", data.get("semester")), ("页码", data.get("page")), ("总数", data.get("total")))
    rows = (
        (_pick(course, "id", "taskId", "task_id", "course_id"),
         _pick(course, "courseName", "taskName", "name", "course_name", "title"),
         _pick(course, "teacherName", "teacher", "teachers"), _pick(course, "className", "gradeName"))
        for course in _records(data["courses"])
    )
    return header + "\n" + _format_table(("任务 ID", "实验课程", "教师", "班级"), rows)


def _lab_subjects(data: list) -> str:
    rows = []
    for group in _records(data):
        if info := _dict(group.get("groupInfo")):
            rows.append((
                info.get("id"), _pick(info, "name", "groupName"), _pick(group, "unavailable_reason") or "可选",
                _time_range(info.get("selectBeginTime"), info.get("selectEndTime")),
                _ratio(group.get("selectCount"), group.get("maxCount")),
            ))
            continue
        for subject in _records(group.get("list", [group])):
            selected = _pick(subject, "selectItemString", "selected_time")
            rows.append((
                _pick(subject, "id", "subject_id"), _pick(subject, "name", "subjectName", "title"),
                "已选" if selected else "未选", selected,
                _ratio(group.get("selectCount"), group.get("needComplete")),
            ))
    return _format_table(("项目/分组 ID", "实验项目", "状态", "时间", "已选/名额"), rows)


def _lab_slots(data: list) -> str:
    rows = []
    for slot in _records(data):
        items = _records(slot.get("list"))
        times = "；".join(
            f"第{item.get('weekNum') or _EMPTY}周 {item.get('weekAndDate') or ''} "
            f"{item.get('lessonBegin') or _EMPTY}～{item.get('lessonEnd') or _EMPTY}节"
            for item in items
        )
        teachers = "、".join(dict.fromkeys(_scalar(item["tecName"]) for item in items if item.get("tecName")))
        rows.append((
            _pick(slot, "item_ids", "id"), times or slot.get("time"), teachers or slot.get("teacher"),
            slot.get("unavailable_reason") or "可选",
        ))
    return _format_table(("时段 ID", "实验时间", "教师", "状态"), rows)


def _lab_waitlist(data: list) -> str:
    rows = []
    for job in _records(data):
        target = _dict(job.get("target"))
        rows.append((
            job.get("id"), target.get("task_id", job.get("task_id")),
            _pick(job, "label") or _pick(target, "group_id", "subject_id"),
            _pick(job, "status_label", "status"), job.get("message"),
        ))
    return _format_table(("候补 ID", "任务 ID", "实验项目", "状态", "消息"), rows)


_LAB_LIST_VIEWS = {
    "subjects": _lab_subjects,
    "slots": _lab_slots,
    "waitlist": _lab_waitlist,
}


def _qr_status(qr: dict) -> str:
    return _card(
        f"二维码识别：{_flag(qr.get('available'), '可用', '不可用')}",
        ("识别引擎", qr.get("engine")),
        ("初始化", _flag(qr.get("initialized"), "已初始化", "未初始化")),
        ("说明", qr.get("message")),
    )


def _attendance(data: dict) -> str:
    session = _dict(data.get("ketangpai"))
    status = _card(
        f"课堂派：{_session_state(session)}",
        ("账号", session.get("account")), ("检查时间", session.get("checked_at")),
        ("说明", session.get("message")),
    )
    return status + "\n\n" + _qr_status(_dict(data.get("qr")))


def _render_mapping(data: dict, color: bool) -> str:
    if {"app_version", "plugins_summary", "tasks_summary"} <= data.keys():
        return _runtime_info(data)
    if {"ok", "mode", "pid", "uptime_seconds"} <= data.keys():
        return _health(data)
    if {"running", "state_file"} <= data.keys() or {"stopped", "was_running"} <= data.keys():
        return _daemon(data)
    if any(key in data for key in ("has_credentials", "credentials", "panels", "systems", "sessions")):
        return _accounts(data)
    if isinstance(data.get("status_rows"), list):
        return _plugins(data, color)
    if isinstance(data.get("task"), dict) and "id" in data["task"]:
        return _task(data["task"])
    if isinstance(data.get("tasks"), list) and "background_activities" in data:
        return _task_list(data)
    if isinstance(data.get("course"), dict) and isinstance(data.get("lessons"), list):
        return _classroom_course(data)
    if {"course_id", "lesson_id"} <= data.keys() and isinstance(data.get("outputs"), dict):
        return _processing_outputs(data)
    if {"ketangpai", "qr"} <= data.keys():
        return _attendance(data)
    for key, view in _LAB_LIST_VIEWS.items():
        if isinstance(data.get(key), list):
            return view(data[key])
    if isinstance(data.get("courses"), list):
        if "semester" in data or "semesters" in data:
            return _lab_courses(data)
        return _classroom_courses(data)
    if isinstance(data.get("overview"), dict):
        return _selection_overview(data["overview"])
    if "hy2" in data and ("batches" in data or "auto_selection" in data):
        return _selection_overview(data)
    info = _dict(data.get("info"))
    if isinstance(info.get("courses", info.get("items")), list):
        return _selection_info(info)
    catalog = _dict(data.get("catalog")) or data
    if isinstance(catalog.get("items"), list):
        return _selection_catalog(catalog)
    jobs = _dict(data.get("auto-selection")) or _dict(data.get("auto_selection")) or data
    if isinstance(jobs.get("jobs"), list):
        return _selection_jobs(jobs)
    hy2 = _dict(data.get("hy2")) or data
    if {"enabled", "running", "healthy"} <= hy2.keys():
        return _hy2(hy2)
    if {"available", "engine", "initialized"} <= data.keys():
        return _qr_status(data)
    lines = []
    for key, value in data.items():
        if isinstance(value, (dict, list)):
            lines.append(f"{key}:\n{json.dumps(value, ensure_ascii=False, indent=2)}")
        else:
            lines.append(f"{key}: {_scalar(value)}")
    return "\n".join(lines)


def render_text(data: Any, *, color: bool = False) -> str:
    """Render common response shapes into concise human-readable text."""
    if data is None:
        return "ok"
    if isinstance(data, dict):
        return _render_mapping(data, color)
    if isinstance(data, list):
        if not data:
            return "(empty)"
        if all(isinstance(item, dict) for item in data):
            if all("target" in item and "status" in item for item in data):
                return _lab_waitlist(data)
            if all("item_ids" in item and "list" in item for item in data):
                return _lab_slots(data)
            if all(any(key in item for key in ("groupInfo", "needComplete", "subjectName")) for item in data):
                return _lab_subjects(data)
            keys = list(data[0])[:6]
            return _format_table(
                keys, ([truncate_display(_one_line(item.get(key)), 60) for key in keys] for item in data)
            )
        return "\n".join(_scalar(item) for item in data)
    return str(data)


class OutputRenderer:
    def __init__(
        self,
        *,
        fmt: str = "auto",
        compact: bool = False,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        color: bool | None = None,
    ) -> None:
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr
        self.format = resolve_format(fmt, self.stdout)
        self.compact = compact
        self.color_enabled: bool = False
        if self.format == "text":
            self.color_enabled = color if color is not None else (
                _is_tty(self.stdout) and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
            )

    def _dump_json(self, payload: Any, *, single_line: bool = False) -> str:
        if single_line or self.compact:
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def emit_raw(self, content: str) -> None:
        self.stdout.write(content)
        if content and not content.endswith("\n"):
            self.stdout.write("\n")
        self.stdout.flush()

    def emit_event(self, event: dict[str, Any], *, to_stdout: bool = False) -> None:
        target = self.stdout if to_stdout else self.stderr
        target.write(self._dump_json(event, single_line=True) + "\n")
        target.flush()

    def emit_success(self, command: str, data: Any, meta: dict[str, Any] | None = None) -> None:
        if self.format == "json":
            self.stdout.write(self._dump_json(success_envelope(command, data, meta)) + "\n")
        elif self.format == "jsonl":
            self.stdout.write(self._dump_json(success_envelope(command, data, meta), single_line=True) + "\n")
        else:
            lab_view = {
                "lab subjects": "subjects", "lab slots": "slots", "lab waitlist list": "waitlist",
            }.get(command)
            if lab_view and isinstance(data, list):
                data = {lab_view: data}
            if command == "lab courses" and isinstance(data, dict) and isinstance(data.get("courses"), list):
                text = _lab_courses(data)
            else:
                text = render_text(data, color=self.color_enabled)
            self.stdout.write(text + "\n")
        self.stdout.flush()

    def emit_error(self, command: str, error: CliError, meta: dict[str, Any] | None = None) -> None:
        if self.format in ("json", "jsonl"):
            self.stdout.write(
                self._dump_json(error_envelope(command, error, meta), single_line=(self.format == "jsonl")) + "\n"
            )
            self.stdout.flush()
            return
        code = _paint(error.code, 31, self.color_enabled)
        self.stderr.write(f"error [{code}]: {error.message}\n")
        if error.hint:
            self.stderr.write(_paint(f"hint: {error.hint}", 36, self.color_enabled) + "\n")
        self.stderr.flush()
