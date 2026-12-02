"""Authenticated Desktop API v1 routes mounted ahead of the legacy web app."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
from functools import partial
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from packaging.version import Version
from pydantic import BaseModel, Field, SecretStr, StrictBool, StrictStr
from starlette.datastructures import State

from .auth.cas import LoginVerificationError
from .auth.credentials import CredentialStoreError
from .plugins.core_ui.services import (
    accounts_snapshot,
    plugin_overview,
    settings_snapshot,
    update_credentials,
    update_settings,
)
from .plugins.manager import PluginManagerError
from .plugins.registry_client import PluginRegistryClient, PluginRegistryError
from .plugins.registry_preferences import RegistryPreferences
from .web.reloadable import ReloadableApplication


_REGISTRY_TASK_PREFIX = "plugin-registry-install:"
_DEPENDENCIES_TASK_PREFIX = "plugin-deps:"
_ERROR_STATUS = {
    PluginManagerError: 409,
    PluginRegistryError: 502,
    LoginVerificationError: 409,
    CredentialStoreError: 400,
    KeyError: 404,
    ValueError: 400,
    TimeoutError: 409,
    OSError: 500,
}


class _DesktopRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Pydantic validation errors can include the rejected input.
                raise HTTPException(400, "请求参数或 JSON 格式无效") from exc
            except tuple(_ERROR_STATUS) as exc:
                status = next(code for error, code in _ERROR_STATUS.items() if isinstance(exc, error))
                detail = (
                    "无法读取或保存本地数据" if status == 500
                    else str(exc.args[0]) if isinstance(exc, KeyError) and exc.args
                    else str(exc) or "请求无效"
                )
                raise HTTPException(status, detail) from exc

        return handle


class _PluginEnabled(BaseModel):
    enabled: StrictBool


class _RegistryPreferences(BaseModel):
    include_beta: StrictBool


class _RegistryInstall(BaseModel):
    plugin_id: StrictStr = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    version: StrictStr | None = Field(default=None, min_length=1, max_length=128)
    include_beta: StrictBool | None = None


class _Credentials(BaseModel):
    username: StrictStr = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=1, max_length=4096)


class _VerificationCode(BaseModel):
    code: StrictStr = Field(min_length=1, max_length=128)


class _RegistryInstaller(PluginRegistryClient):
    """Limit candidates for pinned installs while preserving Registry validation and installation."""

    _requested_version: ContextVar[str | None] = ContextVar("registry_install_version", default=None)

    def install_requested(self, plugin_id: str, version: str | None, **kwargs):
        token = self._requested_version.set(version)
        try:
            return self.install(plugin_id, **kwargs)
        finally:
            self._requested_version.reset(token)

    def _select_version(self, plugin_detail, *, channels, fetch_json=None):
        version = self._requested_version.get()
        versions = plugin_detail.get("versions")
        if version is not None and isinstance(versions, list):
            plugin_detail = {
                **plugin_detail,
                "versions": [
                    record for record in versions
                    if isinstance(record, Mapping) and record.get("version") == version
                ],
            }
        selected, rejected = super()._select_version(
            plugin_detail, channels=channels, fetch_json=fetch_json,
        )
        if version is not None:
            if selected is None and not plugin_detail.get("versions"):
                raise PluginRegistryError(f"Registry 中不存在请求的版本：{version}")
            if selected is not None and selected.get("version") != version:
                raise PluginRegistryError(f"Registry 版本记录与请求的版本不匹配：{version}")
        return selected, rejected


@asynccontextmanager
async def _generation_state(reloadable: ReloadableApplication) -> AsyncIterator[State]:
    # An active update deliberately sets _current to None while the gate is
    # closed. Wait for the transaction instead of starting a second generation.
    gate, _ = reloadable._primitives()
    if reloadable._shutting_down:
        raise HTTPException(409, "应用正在关闭")
    if reloadable._current is not None or not reloadable.runtime_status()["reloading"]:
        await reloadable._ensure_started()
    while not gate.is_set():
        if reloadable._shutting_down:
            raise HTTPException(409, "应用正在关闭")
        await gate.wait()
    generation = reloadable._current
    if generation is None:
        raise HTTPException(409, "应用 Runtime 暂不可用")

    # Lease only the HTTP request. Named workers run independently so update
    # transactions can drain requests and hot reload after the response.
    generation.active_requests += 1
    generation.drained.clear()
    try:
        yield generation.app.state
    finally:
        generation.active_requests -= 1
        if generation.active_requests == 0:
            generation.drained.set()


def _require_plugin(state: State, plugin_id: str):
    descriptor = state.plugin_manager.descriptor_map().get(plugin_id)
    if descriptor is None:
        raise KeyError(f"插件不存在：{plugin_id}")
    return descriptor


def _registry_channels(state: State, include_beta: bool | None) -> tuple[str, ...]:
    if include_beta is None:
        include_beta = RegistryPreferences(state.plugin_manager.config.data_dir).include_beta()
    return ("stable", "beta") if include_beta else ("stable",)


def _require_no_task(jobs, task_key: str) -> None:
    task = jobs.snapshot(prefix=task_key).get(task_key)
    if task is not None and task["status"] == "running":
        raise PluginManagerError("插件已有安装任务进行中")


def build_desktop_api_router(reloadable: ReloadableApplication) -> APIRouter:
    router = APIRouter(prefix="/api/v1", route_class=_DesktopRoute)
    plugin_mutations = asyncio.Lock()
    settings_updates = asyncio.Lock()
    credential_updates = asyncio.Lock()
    preference_updates = asyncio.Lock()

    async def current_state() -> AsyncIterator[State]:
        async with _generation_state(reloadable) as state:
            yield state

    async def changing_plugins() -> AsyncIterator[State]:
        # Take the lock before the lease. A queued mutation must see the
        # generation produced by the previous mutation.
        async with plugin_mutations, _generation_state(reloadable) as state:
            yield state

    @router.get("/plugins")
    async def get_plugins(state: State = Depends(current_state)):
        return await asyncio.to_thread(
            plugin_overview, state.plugin_manager, state.plugin_registry, state.plugin_runtime.services,
        )

    @router.post("/plugins/{plugin_id}/enabled")
    async def set_plugin_enabled(
        plugin_id: str, body: _PluginEnabled, state: State = Depends(changing_plugins),
    ):
        manager = state.plugin_manager
        services = state.plugin_runtime.services

        def change():
            _require_plugin(state, plugin_id)
            operation = manager.enable if body.enabled else manager.disable
            return operation(plugin_id)

        desired = await asyncio.to_thread(change)
        reloading = await reloadable.request_reload()
        overview = await asyncio.to_thread(plugin_overview, manager, state.plugin_registry, services)
        return {
            "ok": True, "plugin_id": plugin_id, "desired_enabled": sorted(desired),
            "reloading": reloading, **overview,
        }

    @router.post("/plugins/{plugin_id}/dependencies/install")
    async def install_dependencies(plugin_id: str, state: State = Depends(changing_plugins)):
        services = state.plugin_runtime.services
        jobs = services.get("task_manager").named_tasks
        _require_no_task(jobs, _REGISTRY_TASK_PREFIX + plugin_id)
        descriptor = await asyncio.to_thread(_require_plugin, state, plugin_id)
        manager = state.plugin_manager
        reload_from_worker = services.get("plugin_reload_background")

        def worker(progress):
            manager.install_dependencies(plugin_id, progress=progress)
            reload_from_worker()

        task, created = jobs.start(
            _DEPENDENCIES_TASK_PREFIX + plugin_id, f"安装插件依赖 · {descriptor.name}", worker,
        )
        return {"ok": True, "task": asdict(task), "already_running": not created}

    @router.delete("/plugins/{plugin_id}")
    async def delete_plugin(plugin_id: str, state: State = Depends(changing_plugins)):
        jobs = state.plugin_runtime.services.get("task_manager").named_tasks
        _require_no_task(jobs, _DEPENDENCIES_TASK_PREFIX + plugin_id)
        _require_no_task(jobs, _REGISTRY_TASK_PREFIX + plugin_id)

        def remove():
            _require_plugin(state, plugin_id)
            return state.plugin_manager.remove(plugin_id, current_enabled=state.plugin_registry.plugin_ids)

        warning = await asyncio.to_thread(remove)
        reloading = await reloadable.request_reload()
        return {"ok": True, "plugin_id": plugin_id, "reloading": reloading, "cleanup_warning": warning}

    @router.get("/plugins/registry")
    async def registry_catalog(
        include_beta: bool | None = None, refresh: bool = False, state: State = Depends(current_state),
    ):
        client = getattr(state, "desktop_registry_catalog", None)
        if client is None or refresh:
            # The Registry client's catalog cache is instance-local.
            client = state.desktop_registry_catalog = PluginRegistryClient(state.plugin_manager, client_mode="desktop")
        channels = await asyncio.to_thread(_registry_channels, state, include_beta)
        rows = await asyncio.to_thread(
            client.catalog, current_enabled=state.plugin_registry.plugin_ids, channels=channels,
        )
        jobs = state.plugin_runtime.services.get("task_manager").named_tasks
        return {
            "registry_url": client.registry_url,
            "include_beta": "beta" in channels,
            "plugins": rows,
            "install_tasks": {
                key.removeprefix(_REGISTRY_TASK_PREFIX): task
                for key, task in jobs.snapshot(prefix=_REGISTRY_TASK_PREFIX).items()
                if task["status"] == "running"
            },
        }

    @router.post("/plugins/registry/preferences")
    async def save_registry_preferences(body: _RegistryPreferences, state: State = Depends(current_state)):
        preferences = RegistryPreferences(state.plugin_manager.config.data_dir)
        async with preference_updates:
            await asyncio.to_thread(preferences.set_include_beta, body.include_beta)
        return {"include_beta": body.include_beta}

    @router.post("/plugins/registry/install")
    async def registry_install(body: _RegistryInstall, state: State = Depends(changing_plugins)):
        plugin_id = body.plugin_id
        if body.version is not None:
            Version(body.version)
        if not state.plugin_manager.mutable:
            raise PluginManagerError("当前插件配置为只读，不能从 Registry 安装插件")
        services = state.plugin_runtime.services
        jobs = services.get("task_manager").named_tasks
        _require_no_task(jobs, _DEPENDENCIES_TASK_PREFIX + plugin_id)
        channels = await asyncio.to_thread(_registry_channels, state, body.include_beta)
        if body.version is None:
            client = getattr(state, "desktop_registry_installer", None)
            if client is None:
                client = state.desktop_registry_installer = PluginRegistryClient(
                    state.plugin_manager, client_mode="desktop",
                )
            install = client.install
        else:
            client = getattr(state, "desktop_pinned_registry_installer", None)
            if client is None:
                client = state.desktop_pinned_registry_installer = _RegistryInstaller(
                    state.plugin_manager, client_mode="desktop",
                )
            install = partial(client.install_requested, version=body.version)
        current_enabled = state.plugin_registry.plugin_ids
        transaction = services.get("plugin_update_transaction")
        reload_from_worker = services.get("plugin_reload_background")

        def worker(progress):
            _, action, _ = install(
                plugin_id, current_enabled=current_enabled,
                channels=channels, progress=progress, update_transaction=transaction,
            )
            if action == "install":
                reload_from_worker()

        task, created = jobs.start(_REGISTRY_TASK_PREFIX + plugin_id, f"下载或更新插件 · {plugin_id}", worker)
        return {"ok": True, "task": asdict(task), "already_running": not created}

    @router.get("/settings")
    async def get_settings(state: State = Depends(current_state)):
        return await asyncio.to_thread(
            settings_snapshot, state.plugin_registry, state.plugin_runtime.services,
        )

    @router.put("/settings")
    async def save_settings(body: dict[str, Any], state: State = Depends(current_state)):
        values = body["values"] if set(body) == {"values"} else body
        if not isinstance(values, dict):
            raise ValueError("values 必须是 JSON 对象")
        async with settings_updates:
            updated, needs_reload = await update_settings(state.plugin_runtime, values)
            reloading = await reloadable.request_reload() if needs_reload else False
        return {"values": updated, "reloading": reloading}

    @router.get("/accounts")
    async def get_accounts(state: State = Depends(current_state)):
        return await asyncio.to_thread(
            accounts_snapshot, state.plugin_registry, state.plugin_runtime.services,
        )

    @router.put("/accounts/credentials")
    async def save_credentials(body: _Credentials, state: State = Depends(current_state)):
        async with credential_updates:
            summary = await asyncio.to_thread(
                update_credentials, state.plugin_runtime.services,
                username=body.username, password=body.password.get_secret_value(),
            )
        return {"ok": True, **summary}

    @router.delete("/accounts/credentials")
    async def delete_credentials(state: State = Depends(current_state)):
        async with credential_updates:
            summary = await asyncio.to_thread(update_credentials, state.plugin_runtime.services, clear=True)
        return {"ok": True, **summary}

    @router.get("/auth/challenge")
    async def current_challenge(state: State = Depends(current_state)):
        return {"challenge": state.plugin_runtime.services.get("verification_broker").current()}

    @router.post("/auth/challenge/{challenge_id}/send")
    async def send_code(challenge_id: str, state: State = Depends(current_state)):
        state.plugin_runtime.services.get("verification_broker").request_send(challenge_id)
        return {"ok": True}

    @router.post("/auth/challenge/{challenge_id}/verify")
    async def verify_code(challenge_id: str, body: _VerificationCode, state: State = Depends(current_state)):
        state.plugin_runtime.services.get("verification_broker").request_verify(challenge_id, body.code)
        return {"ok": True}

    @router.post("/auth/challenge/{challenge_id}/cancel")
    async def cancel_challenge(challenge_id: str, state: State = Depends(current_state)):
        state.plugin_runtime.services.get("verification_broker").request_cancel(challenge_id)
        return {"ok": True}

    return router
