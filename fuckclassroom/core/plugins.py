from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Iterable


PLUGIN_API_VERSION = 1


class PluginServiceError(RuntimeError):
    """Stable cross-plugin service failure exposed by Plugin API v1."""


@dataclass(frozen=True, slots=True)
class NavigationItem:
    key: str
    label: str
    href: str
    icon: str
    active_keys: tuple[str, ...]
    badge_template: str | None = None


@dataclass(frozen=True, slots=True)
class NavigationGroup:
    key: str
    label: str
    aria_label: str
    system: str
    order: int
    items: tuple[NavigationItem, ...]
    status_template: str | None = None


@dataclass(frozen=True, slots=True)
class SettingsPanel:
    key: str
    label: str
    template: str
    order: int
    in_form: bool = True
    show_in_nav: bool = True
    checkbox_fields: tuple[str, ...] = ()
    context_factory: Callable[["ServiceContainer", Any], dict[str, object]] | None = None


@dataclass(frozen=True, slots=True)
class AccountPanel:
    key: str
    template: str
    order: int
    context_factory: Callable[["ServiceContainer", Any], dict[str, object]] | None = None
    shortcut_label: str = ""
    shortcut_href: str = ""
    shortcut_icon: str = "shield-check"
    shortcut_primary: bool = False


@dataclass(frozen=True)
class _ServiceFactory:
    build: Callable[[], object]


class ServiceContainer:
    """Small explicit service container shared by enabled plugins."""

    def __init__(self) -> None:
        self._services: dict[str, object] = {}
        self._factory_lock = RLock()

    def add(self, key: str, service: object) -> object:
        if key in self._services:
            raise ValueError(f"duplicate service: {key}")
        self._services[key] = service
        return service

    def get(self, key: str) -> Any:
        try:
            service = self._services[key]
        except KeyError as exc:
            raise KeyError(f"service is not available: {key}") from exc
        if isinstance(service, _ServiceFactory):
            with self._factory_lock:
                service = self._services[key]
                if isinstance(service, _ServiceFactory):
                    self._services[key] = service = service.build()
        return service

    def add_factory(self, key: str, factory: Callable[[], object]) -> None:
        """Build a shared service on first access, including from worker threads."""
        self.add(key, _ServiceFactory(factory))

    def maybe(self, key: str, default: Any = None) -> Any:
        return self.get(key) if self.has(key) else default

    def initialized(self, key: str) -> Any:
        """Return a service if it is already available without building it."""
        service = self._services.get(key)
        return None if isinstance(service, _ServiceFactory) else service

    def has(self, key: str) -> bool:
        return key in self._services

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self._services)


@dataclass(slots=True)
class PluginContext:
    plugin_id: str
    config: object
    services: ServiceContainer
    logger: Any
    _runtime: "PluginRuntime"

    @property
    def registry(self) -> "PluginRegistry":
        return self._runtime.registry

    def create_task(self, awaitable: Any) -> asyncio.Task[Any]:
        return self._runtime.create_background_task(self.plugin_id, awaitable)

    async def notify_settings_saved(
        self,
        settings: object,
        form: dict[str, str],
    ) -> tuple[str, ...]:
        return await self._runtime.notify_settings_saved(settings, form)

    async def clear_plugin_sessions(self) -> tuple[str, ...]:
        return await self._runtime.clear_plugin_sessions()


PluginHook = Callable[[PluginContext], object]
SettingsSavedHook = Callable[[PluginContext, object, dict[str, str]], object]


@dataclass(frozen=True, slots=True)
class UIAsset:
    """Page-scoped local resource; paths are relative to the owning plugin."""

    path: str
    kind: str = "script"
    pages: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in {"script", "style"}:
            raise ValueError(f"unsupported UI asset kind: {self.kind}")
        if not self.path or self.path.startswith("//") or ":" in self.path or "\\" in self.path or ".." in self.path.split("?")[0].split("/"):
            raise ValueError("UI assets must use local application paths")


@dataclass(frozen=True, slots=True)
class UISlot:
    """A template contributed to an extension point in another plugin's page."""

    name: str
    template: str
    order: int = 100


@dataclass(frozen=True, slots=True)
class PluginSpec:
    id: str
    name: str
    order: int = 100
    api_version: int = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ()
    navigation_groups: tuple[NavigationGroup, ...] = ()
    settings_panels: tuple[SettingsPanel, ...] = ()
    account_panels: tuple[AccountPanel, ...] = ()
    sidebar_templates: tuple[str, ...] = ()
    topbar_status_templates: tuple[str, ...] = ()
    system_labels: tuple[tuple[str, str], ...] = ()
    stylesheets: tuple[str, ...] = ()
    scripts: tuple[str, ...] = ()
    template_dir: Path | None = None
    static_dir: Path | None = None
    service_factory: PluginHook | None = None
    route_factory: PluginHook | None = None
    startup: PluginHook | None = None
    shutdown: PluginHook | None = None
    settings_saved: SettingsSavedHook | None = None
    clear_session: PluginHook | None = None
    ui_assets: tuple[UIAsset, ...] = ()
    ui_slots: tuple[UISlot, ...] = ()


@dataclass(frozen=True, slots=True)
class StaticMount:
    plugin_id: str
    path: str
    name: str
    directory: Path


class PluginRegistry:
    def __init__(self, plugins: Iterable[PluginSpec] = ()) -> None:
        self._plugins: dict[str, PluginSpec] = {}
        self._ordered_plugins: tuple[PluginSpec, ...] | None = None
        for plugin in plugins:
            self.register(plugin)
        self.validate_dependencies()

    def register(self, plugin: PluginSpec) -> None:
        if plugin.id in self._plugins:
            raise ValueError(f"duplicate plugin id: {plugin.id}")
        if int(plugin.api_version) != PLUGIN_API_VERSION:
            raise ValueError(
                f"plugin {plugin.id} uses API {plugin.api_version}; "
                f"runtime supports API {PLUGIN_API_VERSION}"
            )
        self._plugins[plugin.id] = plugin
        self._ordered_plugins = None

    def validate_dependencies(self) -> None:
        for plugin in self._plugins.values():
            missing = [item for item in plugin.requires if item not in self._plugins]
            if missing:
                raise ValueError(
                    f"plugin {plugin.id} requires disabled plugins: {', '.join(missing)}"
                )
        self._ordered_plugins = self._dependency_order()

    def _dependency_order(self) -> tuple[PluginSpec, ...]:
        indegree = {
            plugin_id: len(plugin.requires)
            for plugin_id, plugin in self._plugins.items()
        }
        dependents: dict[str, list[str]] = {
            plugin_id: [] for plugin_id in self._plugins
        }
        for plugin in self._plugins.values():
            for dependency in plugin.requires:
                dependents[dependency].append(plugin.id)

        ordered: list[PluginSpec] = []
        processed: set[str] = set()
        ready = [
            plugin_id
            for plugin_id, degree in indegree.items()
            if degree == 0
        ]
        while ready:
            layer = sorted(
                ready,
                key=lambda plugin_id: (
                    self._plugins[plugin_id].order,
                    plugin_id,
                ),
            )
            ready = []
            for plugin_id in layer:
                if plugin_id in processed:
                    continue
                processed.add(plugin_id)
                ordered.append(self._plugins[plugin_id])
            for plugin_id in layer:
                for dependent in dependents[plugin_id]:
                    indegree[dependent] -= 1
                    if indegree[dependent] == 0:
                        ready.append(dependent)

        if len(ordered) != len(self._plugins):
            cycle_nodes = sorted(set(self._plugins).difference(processed))
            raise ValueError(
                "plugin dependency cycle detected: " + " -> ".join(cycle_nodes)
            )
        return tuple(ordered)

    def is_enabled(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def get(self, plugin_id: str) -> PluginSpec:
        try:
            return self._plugins[plugin_id]
        except KeyError as exc:
            raise KeyError(f"plugin is not enabled: {plugin_id}") from exc

    @property
    def plugins(self) -> tuple[PluginSpec, ...]:
        if self._ordered_plugins is None:
            self.validate_dependencies()
        return self._ordered_plugins or ()

    @property
    def plugin_ids(self) -> tuple[str, ...]:
        return tuple(plugin.id for plugin in self.plugins)

    @property
    def navigation_groups(self) -> tuple[NavigationGroup, ...]:
        groups = [group for plugin in self.plugins for group in plugin.navigation_groups]
        return tuple(sorted(groups, key=lambda item: (item.order, item.key)))

    @property
    def settings_panels(self) -> tuple[SettingsPanel, ...]:
        panels = [panel for plugin in self.plugins for panel in plugin.settings_panels]
        return tuple(sorted(panels, key=lambda item: (item.order, item.key)))

    @property
    def account_panels(self) -> tuple[AccountPanel, ...]:
        panels = [panel for plugin in self.plugins for panel in plugin.account_panels]
        return tuple(sorted(panels, key=lambda item: (item.order, item.key)))

    @property
    def sidebar_templates(self) -> tuple[str, ...]:
        return tuple(template for plugin in self.plugins for template in plugin.sidebar_templates)

    @property
    def topbar_status_templates(self) -> tuple[str, ...]:
        return tuple(
            template
            for plugin in self.plugins
            for template in plugin.topbar_status_templates
        )

    @property
    def stylesheets(self) -> tuple[str, ...]:
        return tuple(
            stylesheet
            for plugin in self.plugins
            for stylesheet in plugin.stylesheets
        )

    @property
    def scripts(self) -> tuple[str, ...]:
        return tuple(
            script
            for plugin in self.plugins
            for script in plugin.scripts
        )

    @property
    def active_checkbox_fields(self) -> frozenset[str]:
        return frozenset(
            field
            for panel in self.settings_panels
            if panel.in_form
            for field in panel.checkbox_fields
        )

    def template_directories(self, core_directory: Path) -> list[str]:
        directories = [str(core_directory)]
        directories.extend(
            str(plugin.template_dir)
            for plugin in self.plugins
            if plugin.template_dir is not None and plugin.template_dir.exists()
        )
        return directories

    @property
    def static_mounts(self) -> tuple[StaticMount, ...]:
        mounts: list[StaticMount] = []
        for plugin in self.plugins:
            if plugin.static_dir is None or not plugin.static_dir.exists():
                continue
            mounts.append(
                StaticMount(
                    plugin_id=plugin.id,
                    path=f"/plugins/{plugin.id}/static",
                    name=f"plugin-{plugin.id}-static",
                    directory=plugin.static_dir,
                )
            )
        return tuple(mounts)

    def system_label(self, system: str) -> str:
        labels = {
            key: label
            for plugin in self.plugins
            for key, label in plugin.system_labels
        }
        return labels.get(system, system)

    def page_assets(self, page: str, kind: str) -> tuple[str, ...]:
        """Keep API v1 global assets, then append matching assets in plugin order."""
        result = list(self.stylesheets if kind == "style" else self.scripts)
        for plugin in self.plugins:
            for asset in plugin.ui_assets:
                if asset.kind != kind or (asset.pages and page not in asset.pages):
                    continue
                result.append(asset.path if asset.path.startswith("/") else f"/plugins/{plugin.id}/static/{asset.path}")
        return tuple(dict.fromkeys(result))

    def slot_templates(self, name: str) -> tuple[str, ...]:
        slots = [slot for plugin in self.plugins for slot in plugin.ui_slots if slot.name == name]
        return tuple(slot.template for slot in sorted(slots, key=lambda slot: slot.order))


class PluginRuntime:
    """Owns enabled plugin services, routes and lifecycle hooks."""

    def __init__(self, registry: PluginRegistry, config: object, logger: Any) -> None:
        self.registry = registry
        self.config = config
        self.logger = logger
        self.services = ServiceContainer()
        self._routers: dict[str, object] = {}
        self._background_tasks: dict[str, list[asyncio.Task[Any]]] = {}

    def _context(self, plugin_id: str) -> PluginContext:
        return PluginContext(
            plugin_id=plugin_id,
            config=self.config,
            services=self.services,
            logger=self.logger,
            _runtime=self,
        )

    def initialize_services(self) -> None:
        for plugin in self.registry.plugins:
            if plugin.service_factory is not None:
                plugin.service_factory(self._context(plugin.id))

    def initialize_routes(self, *, defer: str | None = None) -> None:
        for plugin in self.registry.plugins:
            if plugin.id != defer:
                self.initialize_plugin_routes(plugin)

    def initialize_plugin_routes(self, plugin: PluginSpec) -> None:
        if plugin.route_factory is not None:
            router = plugin.route_factory(self._context(plugin.id))
            if router is not None:
                self.attach_router(plugin.id, router)

    def attach_router(self, plugin_id: str, router: object) -> None:
        if not self.registry.is_enabled(plugin_id):
            return
        if plugin_id in self._routers:
            raise ValueError(f"router already attached for plugin: {plugin_id}")
        self._routers[plugin_id] = router

    def include_routes(self, app: Any) -> None:
        for plugin in self.registry.plugins:
            router = self._routers.get(plugin.id)
            if router is None:
                continue
            for route in tuple(getattr(router, "routes", ())):
                app.router.routes.append(route)

    def create_background_task(self, plugin_id: str, awaitable: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(awaitable)
        self._background_tasks.setdefault(plugin_id, []).append(task)
        return task

    async def notify_settings_saved(
        self,
        settings: object,
        form: dict[str, str],
    ) -> tuple[str, ...]:
        errors: list[str] = []
        for plugin in self.registry.plugins:
            if plugin.settings_saved is None:
                continue
            try:
                result = plugin.settings_saved(self._context(plugin.id), settings, form)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - one plugin must not block persistence.
                self.logger.warning("插件 %s 应用设置失败：%s", plugin.id, exc)
                errors.append(f"{plugin.name}: {exc}")
        return tuple(errors)

    async def clear_plugin_sessions(self) -> tuple[str, ...]:
        errors: list[str] = []
        for plugin in self.registry.plugins:
            if plugin.clear_session is None:
                continue
            try:
                if inspect.iscoroutinefunction(plugin.clear_session):
                    await plugin.clear_session(self._context(plugin.id))
                else:
                    # A sync plugin hook may wait for CAS/login locks. Never
                    # block the ASGI event loop while clearing sessions.
                    result = await asyncio.to_thread(
                        plugin.clear_session, self._context(plugin.id)
                    )
                    if inspect.isawaitable(result):
                        await result
            except Exception as exc:  # noqa: BLE001 - continue clearing other sessions.
                self.logger.warning("插件 %s 清除会话失败：%s", plugin.id, exc)
                errors.append(f"{plugin.name}: {exc}")
        return tuple(errors)

    async def start(self) -> None:
        for plugin in self.registry.plugins:
            if plugin.startup is None:
                continue
            result = plugin.startup(self._context(plugin.id))
            if inspect.isawaitable(result):
                await result

    async def stop(self) -> None:
        tasks = [
            task
            for plugin_tasks in self._background_tasks.values()
            for task in plugin_tasks
            if not task.done()
        ]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001 - lifecycle cleanup must continue.
                self.logger.warning("插件后台任务退出异常：%s", exc)

        for plugin in reversed(self.registry.plugins):
            if plugin.shutdown is None:
                continue
            try:
                result = plugin.shutdown(self._context(plugin.id))
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - one plugin must not block shutdown.
                self.logger.warning("插件 %s 停止失败：%s", plugin.id, exc)


__all__ = [
    "PLUGIN_API_VERSION",
    "AccountPanel",
    "NavigationGroup",
    "NavigationItem",
    "PluginContext",
    "PluginRegistry",
    "PluginRuntime",
    "PluginServiceError",
    "PluginSpec",
    "ServiceContainer",
    "SettingsPanel",
    "SettingsSavedHook",
    "StaticMount",
    "UIAsset",
    "UISlot",
]
