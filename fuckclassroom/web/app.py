from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from ..core.config import PROJECT_ROOT, AppConfig
from ..core.plugins import PluginRuntime
from ..core.tasks import TaskManager
from ..plugins import PluginManager, build_plugin_registry
from ..plugins.rpc import PluginRpcRegistry, register_builtin_rpc_methods


logger = logging.getLogger(__name__)


class _LegacyCoreRoutes:
    def __init__(self, app: ASGIApp, mount_routes: Callable[[], None]) -> None:
        self.app = app
        self.mount_routes: Callable[[], None] | None = mount_routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan" and self.mount_routes is not None:
            self.mount_routes()
            self.mount_routes = None
        await self.app(scope, receive, send)


def _unified_credential_path(config: AppConfig):
    target = config.data_dir / "account" / "credentials.json"
    legacy = config.data_dir / "webvpn" / "credentials.json"
    if target.exists() or not legacy.exists():
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        legacy.replace(target)
        return target
    except OSError as exc:
        logger.warning("统一登录凭据迁移失败，暂时沿用旧文件：%s", exc)
        return legacy


def create_app(
    config: AppConfig | None = None,
    enabled_plugins: Iterable[str] | None = None,
    *,
    reload_callback: Callable[[], object] | None = None,
    reload_background_callback: Callable[[], object] | None = None,
    reload_wait_callback: Callable[[], bool] | None = None,
    plugin_update_callback: Callable[[str, Callable[[], object]], object] | None = None,
    reload_status: Callable[[], dict[str, object]] | None = None,
    shared_task_manager: TaskManager | None = None,
    headless: bool = False,
) -> FastAPI:
    app_config = config or AppConfig()
    plugin_manager = PluginManager(app_config)
    if app_config.plugins_dir_override is not None:
        plugin_manager.plugin_dir = app_config.plugins_dir
    plugin_registry = build_plugin_registry(
        enabled_plugins,
        config=app_config,
        manager=plugin_manager,
    )
    plugin_runtime = PluginRuntime(plugin_registry, app_config, logger)
    plugin_rpc = PluginRpcRegistry()
    plugin_runtime.services.add("plugin_manager", plugin_manager)
    plugin_runtime.services.add("plugin_rpc", plugin_rpc)
    if shared_task_manager is not None:
        plugin_runtime.services.add("task_manager", shared_task_manager)
    if reload_callback is not None:
        plugin_runtime.services.add("plugin_reload", reload_callback)
    if reload_background_callback is not None:
        plugin_runtime.services.add("plugin_reload_background", reload_background_callback)
    if reload_wait_callback is not None:
        plugin_runtime.services.add("plugin_reload_wait", reload_wait_callback)
    if plugin_update_callback is not None:
        plugin_runtime.services.add("plugin_update_transaction", plugin_update_callback)
    if reload_status is not None:
        plugin_runtime.services.add("plugin_reload_status", reload_status)
    plugin_runtime.initialize_services()
    services = plugin_runtime.services
    register_builtin_rpc_methods(
        plugin_rpc,
        services=services,
        plugin_registry=plugin_registry,
        data_dir=app_config.data_dir,
    )

    def create_templates():
        from fastapi.templating import Jinja2Templates

        template_dirs = plugin_registry.template_directories(PROJECT_ROOT / "templates")
        if headless:
            template_dirs = [directory for directory in template_dirs if Path(directory).is_dir()]
            if not template_dirs:
                from jinja2 import Environment, FileSystemLoader, select_autoescape

                env = Environment(loader=FileSystemLoader([]), autoescape=select_autoescape())
                return Jinja2Templates(env=env)
        return Jinja2Templates(directory=template_dirs)

    if headless:
        services.add_factory("templates", create_templates)
        plugin_runtime.initialize_routes(defer="core_ui")
    else:
        services.add("templates", create_templates())
        plugin_runtime.initialize_routes()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await plugin_runtime.start()
        try:
            yield
        finally:
            await plugin_runtime.stop()

    app = FastAPI(title="Fuck Classroom", lifespan=lifespan)
    classroom_client = services.maybe("classroom_client")
    ketangpai_client = services.maybe("ketangpai_client")
    auth_service = services.maybe("auth_service")
    course_selection = services.maybe("course_selection")

    app.state.classroom_client = classroom_client
    app.state.ketangpai_client = ketangpai_client
    app.state.get_classroom_session_status = (
        auth_service.get_session_status
        if auth_service is not None
        else lambda: {"is_logged_in": False, "saved_at": ""}
    )
    app.state.get_selection_session_status = (
        course_selection.get_session_status
        if course_selection is not None
        else lambda: {"is_saved": False, "is_valid": False, "checked_at": ""}
    )
    app.state.semester_sync = services.maybe("semester_sync")
    app.state.plugin_registry = plugin_registry
    app.state.plugin_runtime = plugin_runtime
    app.state.plugin_manager = plugin_manager
    app.state.plugin_rpc = plugin_rpc

    static_dir = PROJECT_ROOT / "static"
    if not headless or static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    for mount in plugin_registry.static_mounts:
        app.mount(mount.path, StaticFiles(directory=str(mount.directory)), name=mount.name)

    if headless and plugin_registry.is_enabled("core_ui"):
        # Core's legacy router uses both templates and the Registry. Build it
        # only when a request actually reaches the legacy app. Keep the same
        # route order, including precedence relative to other plugins.
        def mount_routes() -> None:
            plugin_runtime.initialize_plugin_routes(plugin_registry.get("core_ui"))
            plugin_runtime.include_routes(app)

        app.add_middleware(_LegacyCoreRoutes, mount_routes=mount_routes)
    else:
        plugin_runtime.include_routes(app)
    return app
