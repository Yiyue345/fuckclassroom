from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Iterable, Mapping

from .. import __version__ as APP_VERSION
from ..core.config import PROJECT_ROOT, AppConfig
from ..core.plugins import PLUGIN_API_VERSION, PluginSpec
from .rpc import PLUGIN_RPC_API_VERSION

if TYPE_CHECKING:
    from .dependency_resolver import JointConstraints


logger = logging.getLogger(__name__)
_DEPENDENCY_INSTALL_LOCK = threading.Lock()
_SIDECAR_RESTART_REQUIRED: dict[Path, set[str]] = {}


_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_REMOVING_PLUGIN_DIR_RE = re.compile(
    r"^\.[a-z][a-z0-9_-]{1,63}\.removing-[0-9a-f]{32}$"
)
_MAX_PLUGIN_ZIP_FILES = 4096
_MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
_MAX_PLUGIN_ZIP_SINGLE_FILE_BYTES = 128 * 1024 * 1024
_MAX_PLUGIN_ZIP_COMPRESSION_RATIO = 200
_ZIP_RATIO_CHECK_MIN_BYTES = 1024 * 1024


class PluginManagerError(RuntimeError):
    pass


def read_ui_capabilities(
    payload: Mapping[str, object],
) -> tuple[int | None, tuple[str, ...] | None, bool]:
    ui_version = payload.get("ui_api_version")
    ui = payload.get("ui")
    if isinstance(ui, Mapping) and (nested_version := ui.get("api_version")) is not None:
        if ui_version is not None and ui_version != nested_version:
            raise PluginManagerError("ui_api_version 与 ui.api_version 不一致")
        ui_version = nested_version
    if ui_version is not None and (type(ui_version) is not int or ui_version < 1):
        raise PluginManagerError("ui_api_version 必须是正整数")

    modes = payload.get("ui_modes")
    if modes is not None and (
        not isinstance(modes, list)
        or any(mode not in ("web", "desktop") for mode in modes)
    ):
        raise PluginManagerError("ui_modes 必须是由 web 或 desktop 组成的数组")
    desktop_only = payload.get("desktop_only", False)
    if not isinstance(desktop_only, bool):
        raise PluginManagerError("desktop_only 必须是布尔值")
    return ui_version, tuple(sorted(set(modes))) if modes is not None else None, desktop_only


@dataclass(frozen=True, slots=True)
class DependencySpec:
    requirement: str
    import_name: str
    label: str = ""
    optional: bool = False
    install_target: str = ""
    post_install: tuple[tuple[str, ...], ...] = ()
    probe: str = ""

    @property
    def display_name(self) -> str:
        if self.label:
            return self.label
        if self.requirement:
            from packaging.requirements import InvalidRequirement, Requirement

            try:
                return Requirement(self.requirement).name
            except InvalidRequirement:
                return self.requirement
        return self.import_name


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    id: str
    name: str
    description: str
    version: str
    order: int
    requires: tuple[str, ...]
    builtin: bool
    module: str = ""
    root: Path | None = None
    entry: str = "plugin.py"
    python_requirements: tuple[DependencySpec, ...] = ()
    api_version: int = PLUGIN_API_VERSION
    app_requires: str = ""
    execution: str = "in_process"
    route_prefix: str = ""
    rpc_api_version: int = PLUGIN_RPC_API_VERSION
    rpc_permissions: tuple[str, ...] = ()
    ui_api_version: int | None = None
    ui_modes: tuple[str, ...] | None = None
    desktop_only: bool = False

    @property
    def source_label(self) -> str:
        if self.builtin:
            return "内置"
        return "外部 · 独立进程" if self.execution == "process" else "外部"


_BUILTINS: tuple[PluginDescriptor, ...] = (
    PluginDescriptor(
        "core_ui",
        "通用",
        "应用基础 UI、设置、任务与认证入口。",
        "builtin",
        0,
        (),
        True,
        "fuckclassroom.plugins.core_ui",
        python_requirements=(),
    ),
)


class PluginManager:
    _dependency_probe_cache_ttl_seconds = 30.0

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._dependency_probe_cache: dict[str, tuple[float, bool]] = {}
        self._dependency_probe_cache_lock = threading.Lock()
        self.plugin_dir = config.plugins_dir
        self.state_path = config.data_dir / "plugin_state.json"
        self._runtime_override: frozenset[str] | None = None

    @property
    def sidecar_restart_required_plugins(self) -> frozenset[str]:
        if not _SIDECAR_RESTART_REQUIRED:
            return frozenset()
        return frozenset(_SIDECAR_RESTART_REQUIRED.get(self.config.data_dir.resolve(), ()))

    @property
    def builtin_descriptors(self) -> tuple[PluginDescriptor, ...]:
        return _BUILTINS

    @property
    def api_version(self) -> int:
        return PLUGIN_API_VERSION

    @property
    def app_version(self) -> str:
        return APP_VERSION

    def set_runtime_override(self, enabled: Iterable[str] | None) -> None:
        self._runtime_override = None if enabled is None else frozenset(enabled)

    @property
    def selection_source(self) -> str:
        if self._runtime_override is not None:
            return "argument"
        if os.environ.get("FUCKCLASSROOM_PLUGINS") is not None:
            return "environment"
        if self.state_path.exists():
            return "state"
        return "default"

    @property
    def mutable(self) -> bool:
        return self.selection_source in {"state", "default"}

    def descriptors(self) -> tuple[PluginDescriptor, ...]:
        items = list(self.builtin_descriptors)
        items.extend(self._external_descriptors())
        seen: set[str] = set()
        for item in items:
            if item.id in seen:
                raise PluginManagerError(f"插件 ID 重复：{item.id}")
            seen.add(item.id)
        return tuple(sorted(items, key=lambda item: (item.order, item.id)))

    def descriptor_map(self) -> dict[str, PluginDescriptor]:
        return {item.id: item for item in self.descriptors()}

    def desired_enabled(self) -> set[str]:
        return self._desired_enabled(self.descriptor_map())

    def _desired_enabled(self, descriptors: dict[str, PluginDescriptor]) -> set[str]:
        strict = False
        if self._runtime_override is not None:
            selected = set(self._runtime_override)
            strict = True
        else:
            raw_env = os.environ.get("FUCKCLASSROOM_PLUGINS")
            if raw_env is not None:
                selected = {
                    value.strip()
                    for value in raw_env.replace(";", ",").split(",")
                    if value.strip()
                }
                strict = True
            else:
                raw_selected = self._load_selected()
                selected = self._normalize_selected(raw_selected, descriptors)
                if selected != raw_selected:
                    self._save_selected(selected)
        return self._expand_dependencies(selected, descriptors, allow_missing=not strict)

    def configured_selected(self) -> set[str]:
        descriptors = self.descriptor_map()
        raw_selected = self._load_selected()
        selected = self._normalize_selected(raw_selected, descriptors)
        if selected != raw_selected and self.mutable:
            self._save_selected(selected)
        return selected

    def enable(self, plugin_id: str) -> set[str]:
        self._ensure_mutable()
        descriptors = self.descriptor_map()
        if plugin_id not in descriptors:
            raise PluginManagerError(f"插件不存在：{plugin_id}")
        selected = self._normalize_selected(self._load_selected(), descriptors)
        selected.add(plugin_id)
        desired = self._expand_dependencies(selected, descriptors, allow_missing=True)
        # Only validate the plugin requested by this operation and its actual
        # dependency chain. Unrelated configured plugins may be unavailable
        # because of their own missing dependencies and must not block this
        # enable request.
        validation_ids = self._expand_dependencies({plugin_id}, descriptors)
        self._validate_descriptor_dependency_graph(
            {
                enabled_id: descriptors[enabled_id]
                for enabled_id in validation_ids
            }
        )
        for enabled_id in sorted(validation_ids):
            descriptor = descriptors[enabled_id]
            compatibility = self.compatibility_status(descriptor)
            if not compatibility["compatible"]:
                raise PluginManagerError(
                    f"插件 {descriptor.name} 不兼容：{compatibility['message']}"
                )
            missing = [
                item["label"]
                for item in self.dependency_status(enabled_id)
                if not item["installed"] and not item["optional"]
            ]
            if missing:
                raise PluginManagerError(
                    f"插件 {descriptor.name} 缺少依赖："
                    + "、".join(str(item) for item in missing)
                    + "；请先安装依赖"
                )
            self.load_spec(descriptor)
        self._save_selected(selected)
        return desired

    def disable(self, plugin_id: str) -> set[str]:
        self._ensure_mutable()
        if plugin_id == "core_ui":
            raise PluginManagerError("core_ui 是应用基础插件，不能禁用")
        descriptors = self.descriptor_map()
        if plugin_id not in descriptors:
            raise PluginManagerError(f"插件不存在：{plugin_id}")
        selected = self._normalize_selected(self._load_selected(), descriptors)
        selected.difference_update(self._dependent_closure(plugin_id, descriptors))
        desired = self._expand_dependencies(selected, descriptors, allow_missing=True)
        self._save_selected(selected)
        return desired

    def install_from_path(
        self,
        raw_path: str,
        *,
        replace: bool = False,
        expected_id: str = "",
        expected_version: str = "",
        expected_runtime: Mapping[str, object] | None = None,
        allow_stopped_runtime_replace: bool = False,
    ) -> PluginDescriptor:
        self._ensure_mutable()
        value = raw_path.strip().strip('"')
        if not value:
            raise PluginManagerError("请输入插件目录或 ZIP 文件路径")
        source = Path(value).expanduser()
        if not source.exists():
            raise PluginManagerError("插件路径不存在")

        self.plugin_dir.mkdir(parents=True, exist_ok=True)
        from tempfile import TemporaryDirectory

        with TemporaryDirectory(prefix="fuckclassroom-plugin-") as temp_dir:
            temporary = Path(temp_dir)
            if source.is_dir():
                root = self._locate_manifest_root(source)
            elif source.is_file() and source.suffix.lower() == ".zip":
                self._safe_extract_zip(source, temporary)
                root = self._locate_manifest_root(temporary)
            else:
                raise PluginManagerError("只支持插件目录或 .zip 插件包")

            descriptor = self._read_external_manifest(root)
            self._validate_registry_expectations(
                descriptor,
                expected_id=expected_id,
                expected_version=expected_version,
                expected_runtime=expected_runtime,
            )
            if descriptor.id in {item.id for item in self.builtin_descriptors}:
                raise PluginManagerError("不能覆盖内置插件")

            candidate_descriptors = self.descriptor_map()
            candidate_descriptors[descriptor.id] = descriptor
            self._validate_descriptor_dependency_graph(candidate_descriptors)

            destination = self.plugin_dir / descriptor.id
            if destination.exists() and not replace:
                raise PluginManagerError(f"插件已存在：{descriptor.id}")
            if replace and destination.exists():
                if descriptor.id in self.desired_enabled() and not allow_stopped_runtime_replace:
                    raise PluginManagerError(
                        "插件正在运行，须通过更新器的安全 Runtime 切换流程更新"
                    )

            incoming = self.plugin_dir / f".{descriptor.id}.incoming-{uuid.uuid4().hex}"
            backup = self.plugin_dir / f".{descriptor.id}.backup-{uuid.uuid4().hex}"
            try:
                shutil.copytree(root, incoming)
                prepared = self._read_external_manifest(incoming)
                self._validate_registry_expectations(
                    prepared,
                    expected_id=expected_id,
                    expected_version=expected_version,
                    expected_runtime=expected_runtime,
                )

                if destination.exists():
                    destination.replace(backup)
                    try:
                        incoming.replace(destination)
                    except OSError:
                        if backup.exists() and not destination.exists():
                            backup.replace(destination)
                        raise
                    shutil.rmtree(backup, ignore_errors=True)
                else:
                    incoming.replace(destination)
            except PluginManagerError:
                raise
            except OSError as exc:
                if backup.exists() and not destination.exists():
                    try:
                        backup.replace(destination)
                    except OSError:
                        pass
                raise PluginManagerError(f"写入插件文件失败：{exc}") from exc
            finally:
                shutil.rmtree(incoming, ignore_errors=True)
                if backup.exists() and destination.exists():
                    shutil.rmtree(backup, ignore_errors=True)

        return self._read_external_manifest(self.plugin_dir / descriptor.id)

    @staticmethod
    def _validate_descriptor_dependency_graph(
        descriptors: Mapping[str, PluginDescriptor],
    ) -> None:
        visiting: list[str] = []
        visiting_set: set[str] = set()
        visited: set[str] = set()

        def visit(plugin_id: str) -> None:
            if plugin_id in visited:
                return
            if plugin_id in visiting_set:
                start = visiting.index(plugin_id)
                cycle = visiting[start:] + [plugin_id]
                raise PluginManagerError(
                    "插件依赖存在循环：" + " -> ".join(cycle)
                )
            visiting.append(plugin_id)
            visiting_set.add(plugin_id)
            for dependency in descriptors[plugin_id].requires:
                if dependency in descriptors:
                    visit(dependency)
            visiting.pop()
            visiting_set.remove(plugin_id)
            visited.add(plugin_id)

        for plugin_id in sorted(descriptors):
            visit(plugin_id)

    @staticmethod
    def _validate_registry_expectations(
        descriptor: PluginDescriptor,
        *,
        expected_id: str = "",
        expected_version: str = "",
        expected_runtime: Mapping[str, object] | None = None,
    ) -> None:
        if expected_id and descriptor.id != expected_id:
            raise PluginManagerError(
                f"插件包 ID {descriptor.id} 与 Registry 声明 {expected_id} 不一致"
            )
        if expected_version and descriptor.version != expected_version:
            raise PluginManagerError(
                f"插件包版本 {descriptor.version} 与 Registry 声明 {expected_version} 不一致"
            )
        if expected_runtime is None:
            return

        def mismatch(field: str, actual: object, expected: object) -> None:
            if actual != expected:
                raise PluginManagerError(
                    f"插件包与 Registry 运行时声明不一致：{field} "
                    f"(package={actual!r}, registry={expected!r})"
                )

        try:
            expected_api = int(expected_runtime.get("api_version"))
        except (TypeError, ValueError) as exc:
            raise PluginManagerError("Registry api_version 无效") from exc
        mismatch("api_version", int(descriptor.api_version), expected_api)
        mismatch(
            "app_requires",
            descriptor.app_requires,
            str(expected_runtime.get("app_requires") or ""),
        )
        mismatch(
            "execution",
            descriptor.execution,
            str(expected_runtime.get("execution") or ""),
        )
        mismatch("entry", descriptor.entry, str(expected_runtime.get("entry") or ""))

        raw_requires = expected_runtime.get("requires", [])
        if not isinstance(raw_requires, list):
            raise PluginManagerError("Registry requires 必须是数组")
        mismatch("requires", tuple(descriptor.requires), tuple(str(item) for item in raw_requires))

        raw_python = expected_runtime.get("python_requires", [])
        if not isinstance(raw_python, list):
            raise PluginManagerError("Registry python_requires 必须是数组")
        expected_python: list[tuple[str, str, bool]] = []
        for item in raw_python:
            if not isinstance(item, Mapping):
                raise PluginManagerError("Registry python_requires 项格式无效")
            expected_python.append(
                (
                    str(item.get("requirement") or ""),
                    str(item.get("import") or ""),
                    bool(item.get("optional")),
                )
            )
        actual_python = [
            (item.requirement, item.import_name, bool(item.optional))
            for item in descriptor.python_requirements
        ]
        mismatch("python_requires", tuple(actual_python), tuple(expected_python))

        ui_api_version, ui_modes, desktop_only = read_ui_capabilities(expected_runtime)
        if descriptor.ui_api_version is not None and ui_api_version is not None:
            mismatch("ui_api_version", descriptor.ui_api_version, ui_api_version)
        if descriptor.ui_modes is not None and ui_modes is not None:
            mismatch("ui_modes", descriptor.ui_modes, ui_modes)
        if descriptor.desktop_only and "desktop_only" in expected_runtime:
            mismatch("desktop_only", descriptor.desktop_only, desktop_only)

        if descriptor.execution == "process":
            mismatch(
                "route_prefix",
                descriptor.route_prefix,
                str(expected_runtime.get("route_prefix") or ""),
            )
            try:
                expected_rpc_api = int(expected_runtime.get("rpc_api_version"))
            except (TypeError, ValueError) as exc:
                raise PluginManagerError("Registry rpc_api_version 无效") from exc
            mismatch("rpc_api_version", int(descriptor.rpc_api_version), expected_rpc_api)
            raw_permissions = expected_runtime.get("rpc_permissions", [])
            if not isinstance(raw_permissions, list):
                raise PluginManagerError("Registry rpc_permissions 必须是数组")
            mismatch(
                "rpc_permissions",
                tuple(descriptor.rpc_permissions),
                tuple(str(item) for item in raw_permissions),
            )

    def remove(
        self,
        plugin_id: str,
        *,
        current_enabled: Iterable[str] = (),
    ) -> str:
        self._ensure_mutable()
        descriptors = self.descriptor_map()
        descriptor = descriptors.get(plugin_id)
        if descriptor is None:
            raise PluginManagerError(f"插件不存在：{plugin_id}")
        if descriptor.builtin:
            raise PluginManagerError("内置插件不能删除")
        if plugin_id in set(current_enabled):
            raise PluginManagerError("插件当前仍在运行，请先禁用并等待 Runtime 卸载后再删除")

        installed_dependents = sorted(
            item.id
            for item in descriptors.values()
            if item.id != plugin_id and plugin_id in item.requires
        )
        if installed_dependents:
            raise PluginManagerError(
                f"插件 {plugin_id} 仍被已安装插件依赖："
                + "、".join(installed_dependents)
                + "；请先移除依赖者"
            )

        selected = self._normalize_selected(self._load_selected(), descriptors)
        if plugin_id in self._expand_dependencies(selected, descriptors, allow_missing=True):
            raise PluginManagerError("插件仍被配置为启用，请先禁用")

        destination = self.plugin_dir / plugin_id
        if not destination.exists():
            return ""

        removing = self.plugin_dir / f".{plugin_id}.removing-{uuid.uuid4().hex}"
        try:
            destination.replace(removing)
        except OSError as exc:
            raise PluginManagerError(
                f"无法移除插件 {plugin_id}：插件目录可能仍被占用或无写入权限；{exc}"
            ) from exc

        try:
            shutil.rmtree(removing)
        except OSError as exc:
            warning = (
                f"插件 {plugin_id} 已从插件列表移除，但残留目录暂时无法清理："
                f"{removing.name}；{exc}"
            )
            logger.warning(warning)
            return warning
        return ""

    def load_spec(self, descriptor: PluginDescriptor) -> PluginSpec:
        compatibility = self.compatibility_status(descriptor)
        if not compatibility["compatible"]:
            raise PluginManagerError(
                f"插件 {descriptor.name} 不兼容：{compatibility['message']}"
            )
        if not descriptor.builtin and descriptor.execution == "process":
            from .process_runtime import build_process_plugin_spec

            return build_process_plugin_spec(descriptor)
        if descriptor.builtin:
            module = importlib.import_module(descriptor.module)
        else:
            module = self._load_external_module(descriptor)
        builder = getattr(module, "build_plugin", None)
        if not callable(builder):
            raise PluginManagerError(f"插件 {descriptor.id} 未提供 build_plugin()")
        spec = builder()
        if not isinstance(spec, PluginSpec):
            raise PluginManagerError(f"插件 {descriptor.id} 的 build_plugin() 未返回 PluginSpec")
        if spec.id != descriptor.id:
            raise PluginManagerError(
                f"插件清单 ID {descriptor.id} 与 PluginSpec ID {spec.id} 不一致"
            )
        if tuple(spec.requires) != tuple(descriptor.requires):
            raise PluginManagerError(
                f"插件 {descriptor.id} 的 requires 与 plugin.json 不一致"
                if not descriptor.builtin
                else f"内置插件 {descriptor.id} 的依赖声明不一致"
            )
        if int(spec.api_version) != int(descriptor.api_version):
            raise PluginManagerError(
                f"插件 {descriptor.id} 的 PluginSpec.api_version="
                f"{spec.api_version} 与清单 api_version={descriptor.api_version} 不一致"
            )
        return spec

    def compatibility_status(
        self,
        descriptor: PluginDescriptor,
    ) -> dict[str, object]:
        plugin_api_compatible = int(descriptor.api_version) == PLUGIN_API_VERSION
        rpc_api_compatible = (
            descriptor.execution != "process"
            or int(descriptor.rpc_api_version) == PLUGIN_RPC_API_VERSION
        )

        app_version_satisfied = True
        app_version_message = ""
        if descriptor.app_requires:
            from packaging.specifiers import InvalidSpecifier, SpecifierSet
            from packaging.version import InvalidVersion, Version

            try:
                app_spec = SpecifierSet(descriptor.app_requires)
                current_version = Version(APP_VERSION)
            except (InvalidSpecifier, InvalidVersion):
                app_version_satisfied = False
                app_version_message = f"主程序版本约束无效：{descriptor.app_requires}"
            else:
                if not app_spec.contains(
                    current_version,
                    prereleases=current_version.is_prerelease,
                ):
                    app_version_satisfied = False
                    app_version_message = (
                        f"需要 FuckClassroom {descriptor.app_requires}，当前为 {APP_VERSION}"
                    )

        # Whether a plugin can be loaded is determined by the stable API contracts.
        # app_requires is advisory: it warns users that the plugin has not declared
        # support for this host version, but a normal app release must not disable
        # otherwise API-compatible plugins.
        loadable = plugin_api_compatible and rpc_api_compatible

        if not plugin_api_compatible:
            state = "plugin_api_incompatible"
            label = "✕ Plugin API 不兼容"
            severity = "error"
            message = (
                f"插件 API {descriptor.api_version}，当前支持 API {PLUGIN_API_VERSION}"
            )
        elif not rpc_api_compatible:
            state = "rpc_api_incompatible"
            label = "✕ RPC API 不兼容"
            severity = "error"
            message = (
                f"Plugin RPC API {descriptor.rpc_api_version}，"
                f"当前支持 RPC API {PLUGIN_RPC_API_VERSION}"
            )
        elif not app_version_satisfied:
            state = "app_version_mismatch"
            label = "⚠ 主程序版本不满足"
            severity = "warning"
            message = app_version_message
        else:
            state = "compatible"
            label = "✓ 兼容"
            severity = "success"
            message = "Plugin API、RPC API 与主程序版本声明均兼容"

        return {
            # Backward-compatible field used by enable/load/runtime gating.
            # It intentionally means "API-loadable", not "all advisory checks pass".
            "compatible": loadable,
            "state": state,
            "label": label,
            "severity": severity,
            "message": message,
            "plugin_api_compatible": plugin_api_compatible,
            "rpc_api_compatible": rpc_api_compatible,
            "app_version_satisfied": app_version_satisfied,
            "api_version": descriptor.api_version,
            "current_api_version": PLUGIN_API_VERSION,
            "rpc_api_version": descriptor.rpc_api_version,
            "current_rpc_api_version": PLUGIN_RPC_API_VERSION,
            "app_requires": descriptor.app_requires,
            "app_version": APP_VERSION,
        }

    def dependency_status(self, plugin_id: str) -> list[dict[str, object]]:
        descriptor = self.descriptor_map().get(plugin_id)
        if descriptor is None:
            raise PluginManagerError(f"插件不存在：{plugin_id}")
        return [self._dependency_status(item) for item in descriptor.python_requirements]

    def install_dependencies(self, plugin_id: str, progress=None) -> None:
        check_cancelled = getattr(progress, "raise_if_cancelled", None)
        while not _DEPENDENCY_INSTALL_LOCK.acquire(timeout=0.2):
            if callable(check_cancelled):
                check_cancelled()
        try:
            if callable(check_cancelled):
                check_cancelled()
            self._install_dependencies(plugin_id, progress)
        finally:
            _DEPENDENCY_INSTALL_LOCK.release()

    def _install_dependencies(self, plugin_id: str, progress) -> None:
        descriptors = self.descriptor_map()
        descriptor = descriptors.get(plugin_id)
        if descriptor is None:
            raise PluginManagerError(f"插件不存在：{plugin_id}")
        dependencies = descriptor.python_requirements
        probe_names = {item.probe for item in dependencies if item.probe}
        self.invalidate_dependency_probe_cache(probe_names)
        if not dependencies:
            if progress:
                progress(100, "该插件没有额外依赖")
            return

        statuses = self.dependency_status(plugin_id)
        pending = [
            dependency
            for dependency, status in zip(dependencies, statuses, strict=True)
            if not status["installed"]
        ]
        if not pending:
            if progress:
                progress(100, "插件依赖均已满足")
            return

        required = [
            item for item in pending
            if not item.optional and (item.install_target or item.requirement)
        ]
        optional = [
            item for item in pending
            if item.optional and (item.install_target or item.requirement)
        ]
        installed_now = self._install_python_packages(
            descriptor, descriptors.values(), required, optional, progress
        )

        post_commands: list[tuple[str, ...]] = []
        seen_commands: set[tuple[str, ...]] = set()
        for dependency in installed_now:
            for command in dependency.post_install:
                resolved = tuple(
                    sys.executable if part == "{python}" else part
                    for part in command
                )
                if resolved not in seen_commands:
                    seen_commands.add(resolved)
                    post_commands.append(resolved)

        if post_commands:
            span = max(1, 18 // len(post_commands))
            for index, command in enumerate(post_commands):
                if self._skip_playwright_download(command, progress):
                    continue
                self._run_install_command(
                    list(command), progress,
                    81 + index * span,
                    min(99, 81 + (index + 1) * span),
                    "正在安装运行时组件",
                )

        self.invalidate_dependency_probe_cache(probe_names)
        remaining = [
            item["label"]
            for item in self.dependency_status(plugin_id)
            if not item["installed"] and not item["optional"]
        ]
        if remaining:
            raise PluginManagerError(
                "依赖安装完成后仍缺少：" + "、".join(str(item) for item in remaining)
            )
        if progress:
            progress(100, "插件依赖安装完成")

    def _install_python_packages(
        self,
        descriptor: PluginDescriptor,
        descriptors: Iterable[PluginDescriptor],
        required: list[DependencySpec],
        optional: list[DependencySpec],
        progress,
    ) -> list[DependencySpec]:
        if not required and not optional:
            return []
        from tempfile import TemporaryDirectory

        from .dependency_resolver import (
            add_constraint,
            check_joint_constraints,
            collect_joint_constraints,
            detect_loaded_native_extensions,
            loaded_native_files_changed,
            native_distribution_state,
            snapshot_loaded_native_files,
            write_joint_constraints,
        )
        from .installer import PackageInstallerStrategy

        try:
            constraints = collect_joint_constraints(
                PROJECT_ROOT / "requirements" / "core.txt",
                descriptors,
                target_plugin_id=descriptor.id,
                target_requirements=descriptor.python_requirements,
            )
        except (OSError, ValueError) as exc:
            raise PluginManagerError(f"无法读取 Python 依赖约束：{exc}") from exc
        for dependency in required:
            self._add_install_target_constraint(constraints, descriptor.id, dependency)
        if conflicts := check_joint_constraints(constraints):
            raise PluginManagerError("\n".join(conflict.message for conflict in conflicts))

        optional_start = 61 if required else 5
        optional_span = max(1, 20 // max(1, len(optional)))
        installer = PackageInstallerStrategy(self.config)
        installed_now: list[DependencySpec] = []
        restart_logged = False
        with TemporaryDirectory(prefix="fuckclassroom-constraints-") as temp:
            directory = Path(temp)
            joint_file = write_joint_constraints(directory / "joint.txt", constraints)
            batches = []
            if required:
                batches.append((required, joint_file, 5, 60, "正在安装必需依赖"))
            for index, dependency in enumerate(optional):
                optional_constraints = {name: entries.copy() for name, entries in constraints.items()}
                if dependency.requirement:
                    add_constraint(optional_constraints, descriptor.id, dependency.requirement)
                self._add_install_target_constraint(optional_constraints, descriptor.id, dependency)
                if conflicts := check_joint_constraints(optional_constraints):
                    self._dependency_log(
                        progress, "可选依赖存在版本冲突，已跳过："
                        + "；".join(conflict.message for conflict in conflicts), "warning",
                    )
                    continue
                constraints_file = joint_file
                if dependency.install_target and dependency.install_target != dependency.requirement:
                    constraints_file = write_joint_constraints(
                        directory / f"optional-{index}.txt", optional_constraints
                    )
                start = optional_start + index * optional_span
                batches.append((
                    [dependency], constraints_file, start,
                    min(80, start + optional_span), "正在安装可选增强",
                ))

            if installer.mode == "uv" and os.getenv("FC_SKIP_UV_DRY_RUN") != "1":
                # Resolve every batch before the first command can change the venv.
                for dependencies, constraints_file, _, _, _ in batches:
                    targets = [item.install_target or item.requirement for item in dependencies]
                    try:
                        self._run_install_command(
                            installer.build_install_command(
                                targets, constraints_file=constraints_file, dry_run=True
                            ),
                            progress, 1, 4, "正在预检 Python 依赖",
                        )
                    except PluginManagerError as exc:
                        raise PluginManagerError(
                            f"Python 依赖预检失败，未修改共享环境：{exc}"
                        ) from exc

            for dependencies, constraints_file, start, end, message in batches:
                targets = [item.install_target or item.requirement for item in dependencies]
                loaded_native = {
                    package: native_distribution_state(package)
                    for package in detect_loaded_native_extensions(dependencies)
                }
                native_files_before = snapshot_loaded_native_files()
                try:
                    self._run_install_command(
                        installer.build_install_command(targets, constraints_file=constraints_file),
                        progress, start, end, message,
                    )
                except PluginManagerError as exc:
                    if not dependencies[0].optional:
                        raise
                    self._dependency_log(
                        progress, f"可选依赖安装失败，可稍后重试：{exc}", "warning"
                    )
                    continue
                installed_now.extend(dependencies)
                if loaded_native_files_changed(native_files_before) or any(
                    before is None or native_distribution_state(package) != before
                    for package, before in loaded_native.items()
                ):
                    # A runtime reload can replace PluginManager within the same sidecar.
                    _SIDECAR_RESTART_REQUIRED.setdefault(
                        self.config.data_dir.resolve(), set()
                    ).add(descriptor.id)
                    if not restart_logged:
                        self._dependency_log(
                            progress, "检测到已加载的原生扩展被更新，建议重启后台服务以生效",
                            "warning",
                        )
                        restart_logged = True
        return installed_now

    @staticmethod
    def _add_install_target_constraint(
        constraints: JointConstraints, plugin_id: str, dependency: DependencySpec,
    ) -> None:
        from packaging.requirements import InvalidRequirement

        from .dependency_resolver import add_constraint

        if dependency.install_target and dependency.install_target != dependency.requirement:
            try:
                add_constraint(constraints, plugin_id, dependency.install_target)
            except InvalidRequirement:
                # Local paths and other installer-specific targets are resolved by pip/uv.
                pass

    @staticmethod
    def _dependency_log(progress, message: str, level: str) -> None:
        log = getattr(progress, "log", None)
        if callable(log):
            log(message, level)
        else:
            logger.log(logging.WARNING if level == "warning" else logging.INFO, message)

    @classmethod
    def _skip_playwright_download(cls, command: tuple[str, ...], progress) -> bool:
        is_module_install = command[1:] == ("-m", "playwright", "install", "chromium")
        is_cli_install = (
            command[1:] == ("install", "chromium")
            and Path(command[0]).stem.lower() == "playwright"
        )
        if not (is_module_install or is_cli_install):
            return False
        if (
            os.getenv("FC_FORCE_PLAYWRIGHT_DOWNLOAD") == "1"
            or os.getenv("FC_BROWSER_CHANNEL", "auto").strip().lower() == "chromium"
        ):
            return False
        from ..auth import browser_launcher

        detected = browser_launcher.detect_system_chromium_browser()
        if detected is None:
            return False
        channel, path = detected
        cls._dependency_log(
            progress, f"检测到系统已安装浏览器（{channel}: {path}），跳过下载内置 Chromium", "info"
        )
        return True

    def _run_install_command(
        self,
        command: list[str],
        progress,
        start_percent: int,
        end_percent: int,
        message: str,
    ) -> None:
        is_uv_install = command[1:4] == ["pip", "install", "--python"]
        if progress:
            progress(start_percent, message)
            logger = getattr(progress, "log", None)
            if callable(logger):
                logged_command = command.copy()
                if is_uv_install:
                    for index, option in enumerate(command[:-1]):
                        if option in ("--index-url", "--find-links"):
                            logged_command[index + 1] = "<redacted>"
                logger("$ " + " ".join(logged_command), "info")
        try:
            self.config.data_dir.mkdir(parents=True, exist_ok=True)
            if is_uv_install:
                self.config.uv_cache_dir.mkdir(parents=True, exist_ok=True)
            process = subprocess.Popen(
                command,
                cwd=str(self.config.data_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            raise PluginManagerError(f"无法启动依赖安装命令：{exc}") from exc

        while True:
            try:
                output, _ = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if progress:
                    raise_if_cancelled = getattr(progress, "raise_if_cancelled", None)
                    if callable(raise_if_cancelled):
                        try:
                            raise_if_cancelled()
                        except BaseException:
                            process.terminate()
                            try:
                                process.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                process.kill()
                            raise
                    current = min(end_percent - 1, start_percent + 1)
                    progress(current, message)

        if progress:
            logger = getattr(progress, "log", None)
            if callable(logger) and output:
                for line in output.splitlines():
                    if line.strip():
                        logger(line, "info")
        if process.returncode != 0:
            tail = "\n".join(output.splitlines()[-12:]) if output else ""
            raise PluginManagerError(
                f"依赖安装命令失败（exit {process.returncode}）"
                + (f"：{tail}" if tail else "")
            )
        if progress:
            progress(end_percent, message + "完成")

    def _dependency_status(self, dependency: DependencySpec) -> dict[str, object]:
        try:
            module_available = importlib.util.find_spec(dependency.import_name) is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            module_available = False

        installed = module_available
        version = ""
        version_ok = True
        if dependency.requirement:
            from importlib import metadata

            from packaging.requirements import InvalidRequirement, Requirement
            from packaging.version import InvalidVersion, Version

            try:
                parsed = Requirement(dependency.requirement)
                if parsed.marker is not None and not parsed.marker.evaluate():
                    return {
                        "label": dependency.display_name,
                        "requirement": dependency.requirement,
                        "import_name": dependency.import_name,
                        "installed": True,
                        "version": "",
                        "optional": dependency.optional,
                        "skipped": True,
                    }
                try:
                    version = metadata.version(parsed.name)
                except metadata.PackageNotFoundError:
                    version = ""
                if module_available and version and parsed.specifier:
                    try:
                        version_ok = Version(version) in parsed.specifier
                    except InvalidVersion:
                        version_ok = False
            except InvalidRequirement:
                installed = False
                version_ok = False

        installed = bool(installed and version_ok)
        if installed and dependency.probe:
            installed = self._probe_dependency(dependency.probe)
        return {
            "label": dependency.display_name,
            "requirement": dependency.requirement or dependency.install_target,
            "import_name": dependency.import_name,
            "installed": installed,
            "version": version,
            "optional": dependency.optional,
            "skipped": False,
        }

    def status_rows(self, current_enabled: Iterable[str]) -> list[dict[str, object]]:
        current = set(current_enabled)
        descriptor_map = self.descriptor_map()
        desired = self._desired_enabled(descriptor_map)
        sidecar_restart_required = self.sidecar_restart_required_plugins
        rows: list[dict[str, object]] = []
        dependents_by_id: dict[str, set[str]] = {}
        for descriptor in descriptor_map.values():
            for dependency in descriptor.requires:
                dependents_by_id.setdefault(dependency, set()).add(descriptor.id)
        for item in descriptor_map.values():
            missing_plugin_dependencies = sorted(
                dependency for dependency in item.requires if dependency not in descriptor_map
            )
            dependencies = [self._dependency_status(dependency) for dependency in item.python_requirements]
            compatibility = self.compatibility_status(item)
            missing_required = [
                dependency for dependency in dependencies
                if not dependency["installed"] and not dependency["optional"]
            ]
            missing_optional = [
                dependency for dependency in dependencies
                if not dependency["installed"] and dependency["optional"]
            ]
            rows.append(
                {
                    "id": item.id,
                    "name": item.name,
                    "description": item.description,
                    "version": item.version,
                    "requires": item.requires,
                    "dependents": sorted(dependents_by_id.get(item.id, ())),
                    "missing_plugin_dependencies": missing_plugin_dependencies,
                    "plugin_dependency_issue": bool(missing_plugin_dependencies),
                    "builtin": item.builtin,
                    "source_label": item.source_label,
                    "execution": item.execution,
                    "isolated": item.execution == "process",
                    "route_prefix": item.route_prefix,
                    "rpc_api_version": item.rpc_api_version,
                    "rpc_permissions": item.rpc_permissions,
                    "current_enabled": item.id in current,
                    "desired_enabled": item.id in desired,
                    "restart_required": (item.id in current) != (item.id in desired),
                    "sidecar_restart_required": item.id in sidecar_restart_required,
                    "locked": item.id == "core_ui",
                    "dependencies": dependencies,
                    "missing_required_dependencies": missing_required,
                    "missing_optional_dependencies": missing_optional,
                    "dependency_issue": bool(missing_required or missing_plugin_dependencies),
                    "compatible": compatibility["compatible"],
                    "compatibility_state": compatibility["state"],
                    "compatibility_label": compatibility["label"],
                    "compatibility_severity": compatibility["severity"],
                    "compatibility_message": compatibility["message"],
                    "plugin_api_compatible": compatibility["plugin_api_compatible"],
                    "rpc_api_compatible": compatibility["rpc_api_compatible"],
                    "app_version_satisfied": compatibility["app_version_satisfied"],
                    "api_version": compatibility["api_version"],
                    "current_api_version": compatibility["current_api_version"],
                    "rpc_api_version": compatibility["rpc_api_version"],
                    "current_rpc_api_version": compatibility["current_rpc_api_version"],
                    "app_requires": compatibility["app_requires"],
                    "app_version": compatibility["app_version"],
                }
            )
        return rows

    def _load_selected(self) -> set[str]:
        if not self.state_path.exists():
            return {item.id for item in self.builtin_descriptors}
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PluginManagerError(f"读取插件状态失败：{exc}") from exc
        values = payload.get("selected", [])
        if not isinstance(values, list):
            raise PluginManagerError("plugin_state.json 中 selected 必须是数组")
        selected = {str(item).strip() for item in values if str(item).strip()}
        selected.add("core_ui")
        return selected

    @staticmethod
    def _normalize_selected(
        selected: Iterable[str],
        descriptors: dict[str, PluginDescriptor],
    ) -> set[str]:
        normalized = set(selected).intersection(descriptors)
        if "core_ui" in descriptors:
            normalized.add("core_ui")
        return normalized

    def _save_selected(self, selected: Iterable[str]) -> None:
        values = sorted(set(selected) | {"core_ui"})
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"selected": values}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.state_path)

    def _expand_dependencies(
        self,
        selected: Iterable[str],
        descriptors: dict[str, PluginDescriptor],
        *,
        allow_missing: bool = False,
    ) -> set[str]:
        enabled = set(selected)
        enabled.add("core_ui")
        unknown = enabled.difference(descriptors)
        if unknown:
            if not allow_missing:
                raise PluginManagerError(f"未知插件：{', '.join(sorted(unknown))}")
            enabled.intersection_update(descriptors)
        pending = list(enabled)
        while pending:
            plugin_id = pending.pop()
            for dependency in descriptors[plugin_id].requires:
                if dependency not in descriptors:
                    if allow_missing:
                        continue
                    raise PluginManagerError(
                        f"插件 {plugin_id} 缺少依赖：{dependency}"
                    )
                if dependency not in enabled:
                    enabled.add(dependency)
                    pending.append(dependency)
        return enabled

    def _dependent_closure(
        self,
        plugin_id: str,
        descriptors: dict[str, PluginDescriptor],
    ) -> set[str]:
        removed = {plugin_id}
        changed = True
        while changed:
            changed = False
            for item in descriptors.values():
                if item.id in removed:
                    continue
                if any(dependency in removed for dependency in item.requires):
                    removed.add(item.id)
                    changed = True
        return removed

    def _ensure_mutable(self) -> None:
        if self.selection_source == "environment":
            raise PluginManagerError(
                "当前由 FUCKCLASSROOM_PLUGINS 环境变量控制插件，网页不能修改"
            )
        if self.selection_source == "argument":
            raise PluginManagerError("当前由 create_app(enabled_plugins=...) 控制插件，网页不能修改")

    def _external_descriptors(self) -> list[PluginDescriptor]:
        try:
            children = sorted(self.plugin_dir.iterdir())
        except FileNotFoundError:
            return []
        except OSError:
            if not self.plugin_dir.exists():
                return []
            raise
        self._cleanup_removing_plugin_dirs(children)
        items: list[PluginDescriptor] = []
        for child in children:
            if child.name.startswith("."):
                continue
            if not child.is_dir() or not (child / "plugin.json").is_file():
                continue
            items.append(self._read_external_manifest(child))
        return items

    def _cleanup_removing_plugin_dirs(self, children: Iterable[Path]) -> None:
        for child in children:
            if not _REMOVING_PLUGIN_DIR_RE.fullmatch(child.name):
                continue
            if not child.is_dir():
                continue
            try:
                shutil.rmtree(child)
            except OSError as exc:
                logger.warning("清理插件残留目录失败 %s：%s", child, exc)

    def _read_external_manifest(self, root: Path) -> PluginDescriptor:
        manifest_path = root / "plugin.json"
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise PluginManagerError("插件缺少 plugin.json") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise PluginManagerError(f"读取 plugin.json 失败：{exc}") from exc

        plugin_id = str(payload.get("id") or "").strip()
        if not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise PluginManagerError(
                "插件 ID 必须以小写字母开头，只能包含小写字母、数字、_、-，长度 2-64"
            )
        name = str(payload.get("name") or plugin_id).strip() or plugin_id
        description = str(payload.get("description") or "").strip()
        version = str(payload.get("version") or "unknown").strip() or "unknown"
        entry = str(payload.get("entry") or "plugin.py").strip()
        entry_path = Path(entry)
        if entry_path.is_absolute() or ".." in entry_path.parts or entry_path.suffix != ".py":
            raise PluginManagerError("plugin.json 的 entry 必须是插件目录内的 .py 文件")
        if not (root / entry_path).is_file():
            raise PluginManagerError(f"插件入口不存在：{entry}")

        requires_payload = payload.get("requires", [])
        if not isinstance(requires_payload, list):
            raise PluginManagerError("plugin.json 的 requires 必须是数组")
        requires = tuple(str(item).strip() for item in requires_payload if str(item).strip())
        for dependency in requires:
            if not _PLUGIN_ID_RE.fullmatch(dependency):
                raise PluginManagerError(f"非法依赖插件 ID：{dependency}")

        try:
            order = int(payload.get("order", 100))
        except (TypeError, ValueError):
            order = 100

        try:
            api_version = int(payload.get("api_version", PLUGIN_API_VERSION))
        except (TypeError, ValueError) as exc:
            raise PluginManagerError("plugin.json 的 api_version 必须是整数") from exc
        if api_version < 1:
            raise PluginManagerError("plugin.json 的 api_version 必须大于等于 1")

        app_requires = str(payload.get("app_requires") or "").strip()
        if app_requires:
            from packaging.specifiers import InvalidSpecifier, SpecifierSet

            try:
                SpecifierSet(app_requires)
            except InvalidSpecifier as exc:
                raise PluginManagerError(
                    f"plugin.json 的 app_requires 无效：{app_requires}"
                ) from exc

        python_requirements = self._parse_external_requirements(
            payload.get("python_requires", [])
        )
        ui_api_version, ui_modes, desktop_only = read_ui_capabilities(payload)

        execution = str(payload.get("execution") or "in_process").strip().lower()
        if execution not in {"in_process", "process"}:
            raise PluginManagerError("plugin.json 的 execution 只支持 in_process 或 process")
        route_prefix = str(payload.get("route_prefix") or "").strip()
        if execution == "process":
            route_prefix = route_prefix or f"/plugins-runtime/{plugin_id}"
            if (
                not route_prefix.startswith("/plugins-runtime/")
                or "{" in route_prefix
                or "}" in route_prefix
                or "//" in route_prefix
                or ".." in Path(route_prefix).parts
            ):
                raise PluginManagerError(
                    "进程隔离插件 route_prefix 必须位于 /plugins-runtime/ 下且不能包含动态路径"
                )
            route_prefix = route_prefix.rstrip("/")
        elif route_prefix:
            raise PluginManagerError("route_prefix 仅适用于 execution=process 的插件")

        raw_rpc_api_version = payload.get("rpc_api_version")
        if execution == "process":
            if raw_rpc_api_version is None:
                raw_rpc_api_version = PLUGIN_RPC_API_VERSION
            try:
                rpc_api_version = int(raw_rpc_api_version)
            except (TypeError, ValueError) as exc:
                raise PluginManagerError("plugin.json 的 rpc_api_version 必须是整数") from exc
            if rpc_api_version < 1:
                raise PluginManagerError("plugin.json 的 rpc_api_version 必须大于等于 1")
        else:
            if raw_rpc_api_version is not None:
                raise PluginManagerError(
                    "rpc_api_version 仅适用于 execution=process 的插件；"
                    "in_process 插件应省略该字段或设为 null"
                )
            # Keep the descriptor field concrete for backward-compatible status/UI code.
            # The value is ignored for in-process plugins.
            rpc_api_version = PLUGIN_RPC_API_VERSION

        rpc_permissions_payload = payload.get("rpc_permissions", [])
        if not isinstance(rpc_permissions_payload, list):
            raise PluginManagerError("plugin.json 的 rpc_permissions 必须是数组")
        rpc_permissions: list[str] = []
        rpc_method_re = re.compile(r"^[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+$")
        for raw_permission in rpc_permissions_payload:
            permission = str(raw_permission or "").strip()
            if not rpc_method_re.fullmatch(permission):
                raise PluginManagerError(f"非法 RPC 权限：{permission or raw_permission}")
            if permission.startswith("internal."):
                raise PluginManagerError(
                    f"RPC 权限 {permission} 为 FuckClassroom 内部 Worker 保留能力"
                )
            if permission not in rpc_permissions:
                rpc_permissions.append(permission)
        if execution != "process" and rpc_permissions:
            raise PluginManagerError(
                "rpc_permissions 仅适用于 execution=process 的插件"
            )

        return PluginDescriptor(
            id=plugin_id,
            name=name,
            description=description,
            version=version,
            order=order,
            requires=requires,
            builtin=False,
            root=root,
            entry=entry,
            python_requirements=python_requirements,
            api_version=api_version,
            app_requires=app_requires,
            execution=execution,
            route_prefix=route_prefix,
            rpc_api_version=rpc_api_version,
            rpc_permissions=tuple(rpc_permissions),
            ui_api_version=ui_api_version,
            ui_modes=ui_modes,
            desktop_only=desktop_only,
        )

    def invalidate_dependency_probe_cache(
        self,
        probes: Iterable[str] | None = None,
    ) -> None:
        with self._dependency_probe_cache_lock:
            if probes is None:
                self._dependency_probe_cache.clear()
                return
            for probe in probes:
                self._dependency_probe_cache.pop(str(probe), None)

    def _probe_dependency(self, probe: str) -> bool:
        now = time.monotonic()
        with self._dependency_probe_cache_lock:
            cached = self._dependency_probe_cache.get(probe)
            if cached is not None:
                cached_at, cached_result = cached
                if now - cached_at < self._dependency_probe_cache_ttl_seconds:
                    return cached_result
                self._dependency_probe_cache.pop(probe, None)

        if probe == "playwright_chromium":
            script = (
                "from fuckclassroom.auth.browser_launcher import (\n"
                "    launch_chromium, resolve_browser_channel,\n"
                ")\n"
                "from playwright.sync_api import sync_playwright\n"
                "with sync_playwright() as p:\n"
                "    channel = resolve_browser_channel()\n"
                "    if channel is None:\n"
                "        browser = p.chromium.launch(headless=True)\n"
                "    else:\n"
                "        browser = launch_chromium(p, headless=True, browser_preference=channel)\n"
                "    browser.close()\n"
            )
            try:
                result = subprocess.run(
                    [sys.executable, "-c", script],
                    cwd=str(PROJECT_ROOT),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                    check=False,
                )
                available = result.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                available = False

            with self._dependency_probe_cache_lock:
                self._dependency_probe_cache[probe] = (time.monotonic(), available)
            return available
        return True

    @staticmethod
    def _parse_external_requirements(payload) -> tuple[DependencySpec, ...]:
        from packaging.requirements import InvalidRequirement, Requirement

        if payload in (None, []):
            return ()
        if not isinstance(payload, list):
            raise PluginManagerError("plugin.json 的 python_requires 必须是数组")

        items: list[DependencySpec] = []
        for raw in payload:
            if isinstance(raw, str):
                requirement_text = raw.strip()
                import_name = ""
                label = ""
                optional = False
            elif isinstance(raw, dict):
                requirement_text = str(raw.get("requirement") or "").strip()
                import_name = str(raw.get("import") or "").strip()
                label = str(raw.get("label") or "").strip()
                optional = bool(raw.get("optional", False))
            else:
                raise PluginManagerError("python_requires 项必须是字符串或对象")

            try:
                parsed = Requirement(requirement_text)
            except InvalidRequirement as exc:
                raise PluginManagerError(
                    f"非法 Python 依赖：{requirement_text or raw}"
                ) from exc
            if parsed.url is not None:
                raise PluginManagerError("外部插件 python_requires 不允许 URL/本地路径依赖")
            guessed_import = parsed.name.replace("-", "_").replace(".", "_")
            import_value = import_name or guessed_import
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", import_value):
                raise PluginManagerError(f"非法依赖 import 名称：{import_value}")
            items.append(
                DependencySpec(
                    requirement=requirement_text,
                    import_name=import_value,
                    label=label or parsed.name,
                    optional=optional,
                )
            )
        return tuple(items)

    @staticmethod
    def _locate_manifest_root(source: Path) -> Path:
        if (source / "plugin.json").is_file():
            return source
        children = [
            child for child in source.iterdir()
            if child.is_dir() and (child / "plugin.json").is_file()
        ]
        if len(children) == 1:
            return children[0]
        raise PluginManagerError("未找到唯一的 plugin.json 插件根目录")

    @staticmethod
    def _safe_extract_zip(source: Path, destination: Path) -> None:
        import zipfile

        try:
            with zipfile.ZipFile(source) as archive:
                file_count = 0
                total_uncompressed = 0
                for item in archive.infolist():
                    normalized = item.filename.replace("\\", "/")
                    path = Path(normalized)
                    first_part = path.parts[0] if path.parts else ""
                    if path.is_absolute() or ".." in path.parts or ":" in first_part:
                        raise PluginManagerError("ZIP 中包含不安全路径")
                    mode = (item.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        raise PluginManagerError("ZIP 插件包不允许包含符号链接")
                    if item.flag_bits & 0x1:
                        raise PluginManagerError("ZIP 插件包不允许包含加密文件")
                    if item.is_dir():
                        continue
                    file_count += 1
                    if file_count > _MAX_PLUGIN_ZIP_FILES:
                        raise PluginManagerError(
                            f"ZIP 插件包文件数量超过 {_MAX_PLUGIN_ZIP_FILES} 个限制"
                        )
                    if item.file_size > _MAX_PLUGIN_ZIP_SINGLE_FILE_BYTES:
                        raise PluginManagerError("ZIP 插件包包含过大的单个文件")
                    total_uncompressed += item.file_size
                    if total_uncompressed > _MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES:
                        raise PluginManagerError("ZIP 插件包解压后总体积过大")
                    if item.file_size >= _ZIP_RATIO_CHECK_MIN_BYTES:
                        compression_ratio = item.file_size / max(1, item.compress_size)
                        if compression_ratio > _MAX_PLUGIN_ZIP_COMPRESSION_RATIO:
                            raise PluginManagerError("ZIP 插件包包含异常压缩比文件")
                archive.extractall(destination)
        except zipfile.BadZipFile as exc:
            raise PluginManagerError("插件 ZIP 文件损坏") from exc

    @staticmethod
    def _load_external_module(descriptor: PluginDescriptor) -> ModuleType:
        if descriptor.root is None:
            raise PluginManagerError(f"外部插件 {descriptor.id} 缺少安装目录")
        entry = descriptor.root / descriptor.entry
        # Every generation needs an isolated Python package namespace.
        # Reloading only plugin.py under a stable name would reuse cached
        # .services/.routes submodules from the previous plugin release.
        module_suffix = uuid.uuid4().hex
        safe_id = descriptor.id.replace("-", "_")
        module_name = f"fuckclassroom_external_{safe_id}_{module_suffix}"
        # Timestamp-based .pyc validation can falsely accept stale bytecode
        # when two releases are written within one second at equal file size.
        # Only remove this plugin's caches; do not touch other packages.
        for cache_dir in descriptor.root.rglob("__pycache__"):
            if cache_dir.is_dir() and not cache_dir.is_symlink():
                try:
                    shutil.rmtree(cache_dir)
                except OSError as exc:
                    raise PluginManagerError(
                        f"无法清理插件 {descriptor.id} 的旧 Python 字节码缓存：{exc}"
                    ) from exc
        importlib.invalidate_caches()
        spec = importlib.util.spec_from_file_location(
            module_name,
            entry,
            submodule_search_locations=[str(descriptor.root)],
        )
        if spec is None or spec.loader is None:
            raise PluginManagerError(f"无法加载插件入口：{entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            for name in tuple(sys.modules):
                if name == module_name or name.startswith(module_name + "."):
                    sys.modules.pop(name, None)
            raise
        return module


def build_registry(
    manager: PluginManager,
    enabled: Iterable[str] | None = None,
):
    if enabled is not None:
        manager.set_runtime_override(enabled)
    descriptors = manager.descriptor_map()
    desired = manager._desired_enabled(descriptors)

    blocked = {
        plugin_id
        for plugin_id in desired
        if (
            any(
                dependency not in descriptors
                for dependency in descriptors[plugin_id].requires
            )
            or not manager.compatibility_status(descriptors[plugin_id])["compatible"]
            or any(
                not item["installed"] and not item["optional"]
                for item in manager.dependency_status(plugin_id)
            )
        )
    }
    changed = True
    while changed:
        changed = False
        for plugin_id in desired:
            if plugin_id in blocked:
                continue
            if any(dependency in blocked for dependency in descriptors[plugin_id].requires):
                blocked.add(plugin_id)
                changed = True

    active = desired.difference(blocked)
    specs = [manager.load_spec(descriptors[plugin_id]) for plugin_id in active]
    from ..core.plugins import PluginRegistry

    return PluginRegistry(specs)


__all__ = [
    "DependencySpec",
    "PluginDescriptor",
    "PluginManager",
    "PluginManagerError",
    "build_registry",
]
