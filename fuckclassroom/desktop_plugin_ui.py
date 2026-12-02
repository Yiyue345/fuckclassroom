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
from starlette.types import Receive, Scope, Send
from typing_extensions import NotRequired, TypedDict

from .desktop_api import _generation_state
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


class _ThemeConfig(BaseModel):
    theme: Literal["light", "dark"]
    tokens: dict[StrictStr, StrictStr]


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


def _discover(state: State) -> dict[str, _PluginUi]:
    catalog = getattr(state, "desktop_plugin_ui_catalog", None)
    if catalog is not None:
        return catalog
    catalog = {}
    enabled = set(state.plugin_registry.plugin_ids)
    for descriptor in state.plugin_manager.descriptors():
        root = descriptor.root
        if descriptor.id not in enabled or root is None or not _PLUGIN_ID.fullmatch(descriptor.id):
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


class DesktopPluginUi:
    def __init__(self, reloadable: ReloadableApplication) -> None:
        self._reloadable = reloadable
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
        view = self._view(plugin_id)
        if view and hmac.compare_digest(view.scoped_plugin_token.encode(), token.encode()):
            return view
        return None

    async def serve_scoped_api(self, scope: Scope, receive: Receive, send: Send, token: str) -> bool:
        view = self._scoped_view(scope, token)
        if view is None:
            return False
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
            for plugin_id, plugin in _discover(state).items():
                nav_items.extend({**item, "plugin_id": plugin_id} for item in plugin.spec.get("nav_items", []))
                for item in plugin.spec.get("micro_slots", []):
                    micro_slots.setdefault(item["slot"], []).append({**item, "plugin_id": plugin_id})
                page = plugin.spec.get("page")
                if page is not None:
                    pages.append({**page, "plugin_id": plugin_id, "keep_alive": page.get("keep_alive", False)})
            return {"nav_items": nav_items, "micro_slots": micro_slots, "pages": pages}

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
            return FileResponse(_ui_file(plugin.root, path), headers={
                "Content-Security-Policy": (
                    f"default-src 'none'; script-src {local_origin}; style-src {local_origin} 'unsafe-inline'; "
                    f"connect-src {local_origin}; img-src {local_origin} data: blob:; "
                    f"media-src {local_origin} blob:; base-uri 'none'; form-action 'none'; "
                    "frame-ancestors 'none'"
                ),
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            })

        return router, child_app
