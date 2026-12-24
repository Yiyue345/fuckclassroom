"""Plugin UI v1 discovery, assets, and per-view credentials for the desktop."""

from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field, StrictStr, StringConstraints, TypeAdapter
from starlette.datastructures import State
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Match
from starlette.types import Receive, Scope, Send
from typing_extensions import NotRequired, TypedDict

from .desktop_api import _generation_state
from .plugins.manager import PluginDescriptor
from .plugins.rpc import (
    PluginRpcError, PluginRpcInvalidParams, PluginRpcMethodNotFound, PluginRpcPermissionError,
)
from .web.reloadable import ReloadableApplication


logger = logging.getLogger(__name__)
_PLUGIN_ID = re.compile(r"[a-z][a-z0-9_-]{1,63}")
_PAGE_ENTRY = r"^ui/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*$"
ASSET_PREFIX = "/plugin-ui/"
BRIDGE_PREFIX = "/desktop-bridge/plugins/"
_PLUGIN_API_PREFIX = "/api/v1/plugins/"

_NonEmpty = Annotated[str, StringConstraints(min_length=1)]


class _NavItem(TypedDict):
    id: _NonEmpty
    label: _NonEmpty
    icon: NotRequired[str]
    route: NotRequired[str]


class _MicroSlot(TypedDict):
    id: _NonEmpty
    slot: _NonEmpty
    label: _NonEmpty
    rpc_method: _NonEmpty
    icon: NotRequired[str]
    confirm: NotRequired[str]


class _SettingsSection(TypedDict):
    id: _NonEmpty
    label: _NonEmpty
    fields: NotRequired[list[dict]]


class _Page(TypedDict):
    entry: Annotated[str, StringConstraints(pattern=_PAGE_ENTRY)]
    keep_alive: NotRequired[bool]
    media_capabilities: NotRequired[list[_NonEmpty]]


class _UiSpec(TypedDict):
    api_version: Annotated[int, Field(ge=1, le=1)]
    micro_slots: NotRequired[list[_MicroSlot]]
    nav_items: NotRequired[list[_NavItem]]
    settings_sections: NotRequired[list[_SettingsSection]]
    page: NotRequired[_Page]


_UI_SPEC = TypeAdapter(_UiSpec)


class _LessonNavigation(BaseModel):
    target: Literal["processing", "ai_summary", "classroom"]
    tab: Literal["downloads"] | None = None
    course_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    lesson_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class _ClassroomHome(BaseModel):
    target: Literal["classroom"]
    tab: None = None
    course_id: Literal[""] = ""
    lesson_id: Literal[""] = ""


class _ThemeConfig(BaseModel):
    theme: Literal["light", "dark"]
    tokens: dict[StrictStr, StrictStr]


class _MicroSlotInvokeRequest(BaseModel):
    params: object = Field(default_factory=dict)


class _PluginRpcInvokeRequest(_MicroSlotInvokeRequest):
    method: _NonEmpty


@dataclass(slots=True)
class PluginViewSession:
    plugin_id: str
    runtime_generation: int
    view_id: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    scoped_plugin_token: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    config: _ThemeConfig = field(default_factory=lambda: _ThemeConfig(theme="light", tokens={}))


@dataclass(frozen=True, slots=True)
class _PluginUi:
    root: Path
    spec: _UiSpec


def _ui_file(root: Path, path: str) -> Path:
    parts = path.split("/")
    if any(
        not part or part.endswith((".", " "))
        or any(character in "\\:" or ord(character) < 32 for character in part)
        for part in parts
    ):
        raise HTTPException(403, "Invalid plugin UI path")
    try:
        ui_root = root.resolve() / "ui"
        target = (ui_root.joinpath(*parts)).resolve(strict=True)
        if not target.is_relative_to(ui_root) or ui_root.resolve() != ui_root:
            raise HTTPException(403, "Plugin UI path escapes its directory")
        if target.is_file():
            return target
    except (OSError, RuntimeError):
        pass
    raise HTTPException(404, "Plugin UI file not found")


def _enabled_descriptors(state: State) -> dict[str, PluginDescriptor]:
    descriptors = getattr(state, "desktop_plugin_descriptors", None)
    if descriptors is None:
        enabled = set(state.plugin_registry.plugin_ids)
        descriptors = {item.id: item for item in state.plugin_manager.descriptors() if item.id in enabled}
        state.desktop_plugin_descriptors = descriptors
    return descriptors


def _discover(state: State) -> dict[str, _PluginUi]:
    catalog = getattr(state, "desktop_plugin_ui_catalog", None)
    if catalog is not None:
        return catalog
    catalog = {}
    for descriptor in _enabled_descriptors(state).values():
        root = descriptor.root
        if root is None or not _PLUGIN_ID.fullmatch(descriptor.id):
            continue
        try:
            manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
            if "ui" in manifest:
                spec = _UI_SPEC.validate_python(manifest["ui"], strict=True)
                catalog[descriptor.id] = _PluginUi(root, spec)
        except (OSError, ValueError):
            logger.warning("Skipping invalid desktop UI manifest for plugin %s", descriptor.id)
    state.desktop_plugin_ui_catalog = catalog
    return catalog


async def _call_rpc(state: State, plugin_id: str, method: str, params: object) -> object:
    descriptor = _enabled_descriptors(state).get(plugin_id)
    if descriptor is None:
        raise HTTPException(404, "Plugin not found")
    rpc = state.plugin_rpc
    permissions = descriptor.rpc_permissions
    try:
        if method not in permissions:
            if descriptor.execution != "in_process" or not method.startswith(f"{plugin_id}."):
                raise PluginRpcPermissionError(f"RPC method is not permitted: {method}")
            if method not in rpc.methods:
                raise PluginRpcMethodNotFound(f"RPC method not found: {method}")
            permissions = (*permissions, method)
        if not isinstance(params, dict):
            raise PluginRpcInvalidParams("RPC params must be a JSON object")
        return await rpc.call(plugin_id=plugin_id, permissions=permissions, method=method, params=params)
    except PluginRpcPermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except PluginRpcMethodNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except PluginRpcInvalidParams as exc:
        raise HTTPException(400, str(exc)) from exc
    except PluginRpcError as exc:
        raise HTTPException(409, str(exc)) from exc


class DesktopPluginUi:
    def __init__(self, reloadable: ReloadableApplication, desktop_api: APIRouter, *, publish=None) -> None:
        self._publish = publish
        self._reloadable = reloadable
        self._desktop_api = desktop_api
        self._generation = reloadable.runtime_generation
        self._views: dict[str, PluginViewSession] = {}
        self.host_router, self.child_app = self._build_routes()

    def invalidate(self, generation: int) -> None:
        if self._generation != generation:
            self._views.clear()
            self._generation = generation

    def _view(self, plugin_id: str) -> PluginViewSession | None:
        # The generation increments before the old runtime finishes draining.
        self.invalidate(self._reloadable.runtime_generation)
        return self._views.get(plugin_id)

    def _require_view(self, plugin_id: str, view_id: str, status: int) -> PluginViewSession:
        view = self._view(plugin_id)
        if view is None or not hmac.compare_digest(view.view_id.encode(), view_id.encode()):
            raise HTTPException(status, "Invalid plugin view ticket")
        return view

    def _scoped_view(self, scope: Scope, token: str) -> PluginViewSession | None:
        path = scope["path"]
        if scope["type"] != "http" or not path.startswith(_PLUGIN_API_PREFIX):
            return None
        plugin_id, _, route = path[len(_PLUGIN_API_PREFIX):].partition("/")
        if not route or "\\" in route or any(part in {".", ".."} for part in route.split("/")):
            return None
        # Reserve host paths even when the runtime would redirect a trailing slash.
        host_scope = {**scope, "path": path.rstrip("/")}
        if any(entry.matches(host_scope)[0] is not Match.NONE for entry in self._desktop_api.routes):
            return None
        view = self._view(plugin_id)
        if view and hmac.compare_digest(view.scoped_plugin_token.encode(), token.encode()):
            return view
        return None

    def scoped_plugin_id(self, token: str) -> str | None:
        self.invalidate(self._reloadable.runtime_generation)
        for view in self._views.values():
            if hmac.compare_digest(view.scoped_plugin_token.encode(), token.encode()):
                return view.plugin_id
        return None

    async def serve_scoped_api(self, scope: Scope, receive: Receive, send: Send, token: str) -> bool:
        view = self._scoped_view(scope, token)
        if view is None:
            return False
        if scope["path"] in {f"{_PLUGIN_API_PREFIX}{view.plugin_id}/{action}" for action in ("_rpc", "_navigate")}:
            if scope["method"] != "POST":
                return False
            child_scope = {**scope, "state": {**scope.get("state", {}), "desktop_plugin_view": view}}
            await self.child_app(child_scope, receive, send)
            return True
        try:
            async with _generation_state(self._reloadable):
                if self._scoped_view(scope, token) is not view:
                    return False
                # The desktop router owns host-only management routes under the
                # same prefix. Dispatch scoped calls directly to the leased app.
                generation = self._reloadable._current
                assert generation is not None
                await generation.app(scope, receive, send)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
        return True

    def _build_routes(self) -> tuple[APIRouter, FastAPI]:
        router = APIRouter()
        # Requests admitted with child credentials or no credentials must never
        # fall through to a route provided by a runtime plugin.
        child_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        async def runtime_state():
            async with _generation_state(self._reloadable) as state:
                yield state

        @router.get("/api/v1/host/ui-extensions")
        async def ui_extensions(state: State = Depends(runtime_state)):
            nav_items = []
            micro_slots: dict[str, list[dict[str, str]]] = {}
            pages = []
            settings_sections = []
            for plugin_id, plugin in _discover(state).items():
                nav_items.extend({**item, "plugin_id": plugin_id} for item in plugin.spec.get("nav_items", []))
                settings_sections.extend(
                    {**section, "plugin_id": plugin_id} for section in plugin.spec.get("settings_sections", [])
                )
                for item in plugin.spec.get("micro_slots", []):
                    micro_slots.setdefault(item["slot"], []).append({**item, "plugin_id": plugin_id})
                page = plugin.spec.get("page")
                if page is not None:
                    pages.append({**page, "plugin_id": plugin_id, "keep_alive": page.get("keep_alive", False)})
            return {
                "nav_items": nav_items, "micro_slots": micro_slots, "pages": pages,
                "settings_sections": settings_sections,
            }

        @router.post("/api/v1/host/plugins/{plugin_id}/micro-slots/{slot_id}/invoke")
        async def invoke_micro_slot(
            plugin_id: str, slot_id: str, body: _MicroSlotInvokeRequest | None = None,
            state: State = Depends(runtime_state),
        ):
            plugin = _discover(state).get(plugin_id)
            if plugin is None:
                raise HTTPException(404, "Plugin UI not found")
            slot = next((item for item in plugin.spec.get("micro_slots", []) if item["id"] == slot_id), None)
            if slot is None:
                raise HTTPException(404, "Micro-slot not found")
            method = slot["rpc_method"]
            result = await _call_rpc(state, plugin_id, method, body.params if body is not None else {})
            return {"ok": True, "plugin_id": plugin_id, "slot_id": slot_id, "method": method, "result": result}

        @router.post(f"{_PLUGIN_API_PREFIX}{{plugin_id}}/_rpc")
        @child_app.post(f"{_PLUGIN_API_PREFIX}{{plugin_id}}/_rpc")
        async def invoke_plugin_rpc(
            plugin_id: str, body: _PluginRpcInvokeRequest, request: Request,
            state: State = Depends(runtime_state),
        ):
            view = getattr(request.state, "desktop_plugin_view", None)
            if view is not None and self._view(plugin_id) is not view:
                raise HTTPException(403, "Invalid plugin view")
            return {"ok": True, "result": await _call_rpc(state, plugin_id, body.method, body.params)}

        @child_app.post(f"{_PLUGIN_API_PREFIX}{{plugin_id}}/_navigate")
        async def navigate(plugin_id: str, body: _LessonNavigation | _ClassroomHome, request: Request,
                           state: State = Depends(runtime_state)):
            view = getattr(request.state, "desktop_plugin_view", None)
            destinations = {
                "classroom": {"processing", "ai_summary"},
                "processing": {"ai_summary", "classroom"},
                "ai_summary": {"processing"},
            }
            if not view or self._view(plugin_id) is not view or body.target not in destinations.get(plugin_id, set()):
                raise HTTPException(403, "不支持此跳转")
            if body.tab and body.target != "classroom":
                raise HTTPException(400, "文件管理仅适用于课程录播")
            target = _discover(state).get(body.target)
            if target is None or "page" not in target.spec or not self._publish:
                raise HTTPException(409, "目标插件未启用")
            self._publish("plugin_runtime", view.runtime_generation, {
                "type": "plugin.navigate", "task_id": None,
                "payload": {"from": plugin_id, **body.model_dump(exclude_none=True)},
            })
            return {"ok": True}

        @router.post("/api/v1/host/plugins/{plugin_id}/view")
        async def create_view(plugin_id: str, request: Request, state: State = Depends(runtime_state)):
            plugin = _discover(state).get(plugin_id)
            page = plugin.spec.get("page") if plugin else None
            if plugin is None or page is None:
                raise HTTPException(404, "Plugin UI page not found")
            entry = page["entry"].removeprefix("ui/")
            _ui_file(plugin.root, entry)
            self.invalidate(self._reloadable.runtime_generation)
            view = PluginViewSession(plugin_id, self._generation)
            self._views[plugin_id] = view
            return {
                "plugin_id": plugin_id,
                "runtime_generation": view.runtime_generation,
                "plugin_ui_url": f"http://{request.headers['host']}{ASSET_PREFIX}{plugin_id}/{entry}#child={view.view_id}",
                "scoped_plugin_token": view.scoped_plugin_token,
                "view_id": view.view_id,
                "keep_alive": page.get("keep_alive", False),
            }

        @router.put("/api/v1/host/plugins/{plugin_id}/views/{view_id}", status_code=204)
        async def configure_view(plugin_id: str, view_id: str, config: _ThemeConfig) -> Response:
            self._require_view(plugin_id, view_id, 404).config = config
            return Response(status_code=204)

        @router.delete("/api/v1/host/plugins/{plugin_id}/views/{view_id}", status_code=204)
        async def revoke_view(plugin_id: str, view_id: str) -> Response:
            self._require_view(plugin_id, view_id, 404)
            del self._views[plugin_id]
            return Response(status_code=204)

        @child_app.get(f"{BRIDGE_PREFIX}{{plugin_id}}")
        async def bridge(plugin_id: str, request: Request):
            _, _, ticket = request.headers["authorization"].partition(" ")
            view = self._require_view(plugin_id, ticket, 403)
            return {
                **view.config.model_dump(),
                "scopedToken": view.scoped_plugin_token,
                "pluginId": view.plugin_id,
                "runtimeGeneration": view.runtime_generation,
            }

        @child_app.api_route(f"{ASSET_PREFIX}{{plugin_id}}/{{path:path}}", methods=["GET", "HEAD"])
        async def asset(plugin_id: str, path: str, request: Request, state: State = Depends(runtime_state)):
            plugin = _discover(state).get(plugin_id)
            if plugin is None or "page" not in plugin.spec:
                raise HTTPException(404, "Plugin UI page not found")
            local_origin = f"http://{request.headers['host']}"
            recordings = " https://classroom.guet.edu.cn/play/ https://classroom.guet.edu.cn/pgc/" if plugin_id == "classroom" else ""
            return FileResponse(_ui_file(plugin.root, path), headers={
                "Content-Security-Policy": (
                    f"default-src 'none'; script-src {local_origin}; style-src {local_origin} 'unsafe-inline'; "
                    f"connect-src {local_origin}; img-src {local_origin} data: blob:; "
                    f"media-src {local_origin} blob:{recordings}; base-uri 'none'; form-action 'none'; "
                    "frame-ancestors 'none'"
                ),
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            })

        return router, child_app
