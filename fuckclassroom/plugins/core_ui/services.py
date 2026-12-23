from __future__ import annotations

import asyncio
import threading
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.cache import JsonCache
from ...core.plugins import PluginContext, PluginRegistry, PluginRuntime, ServiceContainer
from ...core.settings import SettingsStore
from ...core.tasks import TaskManager
from ..manager import PluginManager
from .settings_context import build_storage_settings_context

if TYPE_CHECKING:
    from ...auth.credentials import SelectionCredentialStore


def _credential_path(config) -> Path:
    target = config.data_dir / "account" / "credentials.json"
    legacy = config.data_dir / "webvpn" / "credentials.json"
    if target.exists() or not legacy.exists():
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        legacy.replace(target)
        return target
    except OSError:
        return legacy


def setup_services(context: PluginContext) -> None:
    config = context.config
    services = context.services
    services.add("settings_store", SettingsStore(config.data_dir / "settings.json"))
    services.add("cache_store", JsonCache(config.cache_dir))
    if not services.has("task_manager"):
        services.add("task_manager", TaskManager())
    credential_path = _credential_path(config)

    def create_credential_store():
        from ...auth.credentials import SelectionCredentialStore

        return SelectionCredentialStore(credential_path)

    def create_verification_broker():
        from ...auth.cas import LoginVerificationBroker

        return LoginVerificationBroker()

    def create_webvpn_session():
        from ...auth.webvpn import WebVpnSessionService

        return WebVpnSessionService(
            config,
            credential_store=services.get("credential_store"),
            verification_broker=services.get("verification_broker"),
            login_lock=services.get("login_lock"),
        )

    services.add_factory("credential_store", create_credential_store)
    services.add_factory("verification_broker", create_verification_broker)
    services.add("login_lock", threading.RLock())
    services.add_factory("webvpn_session", create_webvpn_session)


def plugin_overview(manager: PluginManager, registry: PluginRegistry, services: ServiceContainer) -> dict[str, object]:
    rows = manager.status_rows(registry.plugin_ids)
    status = services.maybe("plugin_reload_status")
    return {
        "status_rows": rows,
        "selection_source": manager.selection_source,
        "mutable": manager.mutable,
        "api_version": manager.api_version,
        "app_version": manager.app_version,
        "hot_reload_available": callable(services.maybe("plugin_reload")),
        "reload_status": status() if callable(status) else {},
        "restart_required": any(row["restart_required"] for row in rows),
    }


def _field(name: str, label: str, type_: str = "text", **metadata: object) -> dict[str, Any]:
    return {"name": name, "label": label, "type": type_, "description": "", **metadata}


# Panel identity and order come from the active plugin registry. These fields
# describe settings already managed by AppSettings and the legacy forms.
_SETTINGS_FIELDS = {
    ("classroom", "courses"): (
        _field("default_term_id", "默认学期", description="留空显示全部课程"),
    ),
    ("course_selection", "auto-selection"): (
        _field("auto_selection_retry_seconds", "普通失败重试（秒）", "number", min=5, max=3600),
        _field("auto_selection_session_retry_seconds", "会话恢复重试（秒）", "number", min=15, max=3600),
        _field("auto_selection_capacity_retry_seconds", "满课人数监测（秒）", "number", min=15, max=3600),
        _field("catalog_lesson_name_targets", "目标教学班名称", "string_list",
               description="每行一个教学班名称，最多 20 个"),
    ),
    ("course_selection", "selection-network"): (
        _field("hy2_enabled", "启用 Hy2 教务代理", "boolean"),
    ),
    ("transcription", "transcription"): (
        _field("asr_model", "语音识别模型"),
        _field("asr_device", "推理设备", "select", options=["cpu", "cuda", "auto"]),
        _field("asr_compute_type", "计算精度"),
        _field("asr_cpu_threads", "每个模型 CPU 线程", "number", min=1, max=64),
        _field("asr_num_workers", "模型 Worker 数", "number", min=1, max=16),
        _field("asr_max_concurrent_tasks", "同时转写课次数", "number", min=1, max=8),
        _field("asr_batch_size", "单课批量大小", "number", min=1, max=32),
        _field("audio_prefetch_queue_size", "单课分段解码预取队列", "number", min=1, max=8),
        _field("asr_use_batched", "启用 BatchedInferencePipeline 批量推理", "boolean"),
        _field("asr_simplified_chinese", "中文转写自动转换为简体", "boolean"),
    ),
    ("ocr", "ocr"): (
        _field("ocr_engine", "OCR 引擎", "select", options=["auto", "rapidocr", "tesseract", "ai"]),
        _field("ocr_max_images", "最多识别图片", "number", min=1),
        _field("ocr_max_concurrent_tasks", "同时 OCR 课次数", "number", min=1, max=4,
               description="批量提取时与语音转写并行执行的课件 OCR 课次数"),
        _field("ocr_workers", "OCR 并发 Worker", "number", min=1, max=16),
        _field("ocr_onnx_threads", "每 Worker ONNX 线程", "number", min=1, max=16),
        _field("ocr_max_side", "OCR 图片最大边", "number", min=512, max=4096),
        _field("ocr_model", "视觉 OCR 模型", description="仅在 OCR 引擎选择 ai 时使用"),
        _field("ocr_cache_enabled", "启用 OCR 持久缓存", "boolean"),
        _field("ocr_use_angle_cls", "启用 180° 文字方向分类", "boolean"),
    ),
    ("ai_summary", "ai"): (
        _field("ai_base_url", "服务地址"),
        _field("ai_model", "总结模型"),
        _field("ai_api_key", "API Key", "password", secret=True, description="留空保留已保存的密钥"),
        _field("auto_summarize_after_extract", "文字提取完成后自动生成 AI 总结", "boolean"),
    ),
    ("processing", "processing"): (
        _field("auto_open_outputs_after_extract", "提取完成后自动打开结果页", "boolean"),
        _field(
            "batch_audio_prefetch_count",
            "最多提前下载录播课次数",
            "number",
            min=0,
            max=8,
            description="批量转写时提前下载缓存的课次数，0 表示不提前下载",
        ),
    ),
    ("core_ui", "storage"): (
        _field("cache_file_count", "缓存文件数", "number", read_only=True),
        _field("cache_total_bytes", "缓存大小（字节）", "number", read_only=True),
    ),
}
_FIELDS_BY_NAME = {
    field["name"]: field for fields in _SETTINGS_FIELDS.values() for field in fields
}
_JSON_SETTING_TYPES = {
    "text": str, "select": str, "password": str,
    "number": int, "boolean": bool, "string_list": list,
}


_CUSTOM_UI_PANELS = {
    ("core_ui", "appearance"),
    ("core_ui", "storage"),
}


def settings_snapshot(registry: PluginRegistry, services: ServiceContainer) -> dict[str, object]:
    values = services.get("settings_store").load().to_public_dict()
    cache = build_storage_settings_context(services, None)["cache_info"]
    values.update(cache_file_count=cache.file_count, cache_total_bytes=cache.total_bytes)
    panels = sorted(
        ((plugin.id, panel) for plugin in registry.plugins for panel in plugin.settings_panels
         if panel.show_in_nav),
        key=lambda item: (item[1].order, item[1].key),
    )
    groups = []
    for plugin_id, panel in panels:
        fields = []
        for field in _SETTINGS_FIELDS.get((plugin_id, panel.key), ()):
            metadata = dict(field, plugin_id=plugin_id)
            if "options" in field:
                metadata["options"] = field["options"].copy()
            if field.get("secret"):
                metadata["has_value"] = values["has_ai_api_key"]
            fields.append(metadata)
        if not fields and (plugin_id, panel.key) not in _CUSTOM_UI_PANELS:
            continue
        groups.append({"id": panel.key, "title": panel.label, "description": "", "fields": fields})
    return {"values": values, "schema": groups}


async def update_settings(runtime: PluginRuntime, values: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Apply a partial JSON form using the same store and hooks as the web form."""
    form = {}
    for name, value in values.items():
        if name == "has_ai_api_key":
            continue
        field = _FIELDS_BY_NAME.get(name)
        if field is None:
            raise ValueError("包含未知的设置字段")
        if field.get("read_only"):
            continue
        kind = field["type"]
        if field.get("secret") and value is None:
            continue
        if type(value) is not _JSON_SETTING_TYPES[kind]:
            raise ValueError(f"{name} 的类型无效")
        if kind == "number" and (value < field["min"] or value > field.get("max", value)):
            raise ValueError(f"{name} 超出允许范围")
        if kind == "select" and value not in field["options"]:
            raise ValueError(f"{name} 的选项无效")
        if kind == "string_list" and any(not isinstance(item, str) for item in value):
            raise ValueError(f"{name} 必须是字符串列表")
        form[name] = value

    store = runtime.services.get("settings_store")
    previous = await asyncio.to_thread(store.load)
    if not form:
        return previous.to_public_dict(), False
    updated = await asyncio.to_thread(store.update_from_form, form)
    if updated == previous:
        return updated.to_public_dict(), False

    # Provide web-style values to existing settings hooks.
    hook_form = {
        name: ("on" if value else "") if isinstance(value, bool)
        else "\n".join(value) if isinstance(value, list)
        else str(value)
        for name, value in form.items()
    }
    hook_errors = await runtime.notify_settings_saved(updated, hook_form)
    return updated.to_public_dict(), bool(hook_errors)


def _credential_summary(store: SelectionCredentialStore) -> dict[str, object]:
    status = store.public_status()
    return {
        "has_credentials": status["is_saved"],
        "can_clear_credentials": status["can_clear"],
        "username": status["username"],
        "credential_status": status["message"],
    }


def _session_summary(service: object | None, fields: tuple[str, ...]) -> dict[str, object] | None:
    if service is None:
        return None
    status = service.get_session_status()
    return {name: getattr(status, name) for name in fields}


def _webvpn_snapshot(services: ServiceContainer) -> dict[str, object]:
    from ...core.dev_source import is_mock_academic_active

    data_dir = services.get("plugin_manager").config.data_dir
    if is_mock_academic_active(data_dir):
        return {
            "state": "authenticated",
            "reason": "开发模拟源已启用（本地 Rust 模拟后端，无需 WebVPN）",
            "checked_at": None,
            "retry_after": 0,
        }
    service = services.initialized("webvpn_session")
    if service is None:
        webvpn_dir = data_dir / "webvpn"
        # With no service or saved state, there is no session to probe.
        # Check the directory on each request so external writes are visible.
        if not webvpn_dir.exists():
            return {
                "state": "login_required", "reason": "尚未保存 WebVPN 网关会话",
                "checked_at": None, "retry_after": 0,
            }
        service = services.get("webvpn_session")
    return asdict(service.get_status())


def accounts_snapshot(registry: PluginRegistry, services: ServiceContainer) -> dict[str, object]:
    selection_fields = ("is_saved", "is_valid", "saved_at", "checked_at", "message")
    classroom = _session_summary(
        services.maybe("auth_service"), ("is_logged_in", "saved_at", "message"),
    )
    selection_service = services.maybe("course_selection")
    selection = None
    if selection_service is not None:
        with selection_service.defer_hy2_start():
            selection = _session_summary(selection_service, selection_fields)
    plugin_sessions = {
        "classroom": classroom,
        "course_selection": selection,
        "attendance": _session_summary(
            services.maybe("ketangpai_client"),
            ("is_saved", "is_valid", "account", "login_method", "message"),
        ),
    }
    gateway_dict = _webvpn_snapshot(services)
    plugin_sessions = {panel.key: plugin_sessions.get(panel.key) for panel in registry.account_panels}
    if registry.is_enabled("lab_selection"):
        plugin_sessions["lab_selection"] = gateway_dict
    return {
        **_credential_summary(services.get("credential_store")),
        "sessions": {
            "classroom": classroom,
            "selection": selection,
            "webvpn": gateway_dict,
            "plugins": plugin_sessions,
        },
        "active_challenge": services.get("verification_broker").current(),
    }


def update_credentials(
    services: ServiceContainer, *, username: str = "", password: str = "", clear: bool = False,
) -> dict[str, object]:
    from ...auth.cas import LoginVerificationError
    from ...auth.credentials import CredentialStoreError

    store = services.get("credential_store")
    if not clear:
        username = username.strip()
        if not username or not password:
            raise CredentialStoreError("统一桂电账号和密码不能为空")
        try:
            current = store.load()
        except CredentialStoreError:
            current = None  # A new account can replace a corrupt credential file.
        if current is not None and (current.username, current.password) == (username, password):
            return _credential_summary(store)

    broker = services.get("verification_broker")
    challenge = broker.current()
    if challenge is not None:
        try:
            broker.request_cancel(challenge["id"])
        except LoginVerificationError:
            pass  # The login finished before it could be cancelled.

    services.get("webvpn_session").clear_session(account_switch=not clear)
    if clear:
        store.clear()
    else:
        store.save(username, password)
    return _credential_summary(store)


__all__ = [
    "accounts_snapshot",
    "plugin_overview",
    "settings_snapshot",
    "setup_services",
    "update_credentials",
    "update_settings",
]
