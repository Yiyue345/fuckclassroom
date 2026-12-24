"""Authenticated Desktop API v1 routes mounted ahead of the legacy web app."""
from __future__ import annotations

import asyncio
import json
import stat
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictStr, field_validator
from starlette.datastructures import State
from starlette.responses import JSONResponse

from .core.tasks import TaskManager
from .plugins.core_ui.services import (
    accounts_snapshot,
    plugin_overview,
    settings_snapshot,
    update_credentials,
    update_settings,
)
from .plugins.manager import PluginManagerError

if TYPE_CHECKING:
    from .core.config import AppConfig
    from .core.tasks import NamedTaskCoordinator, TaskProgressReporter
    from .web.reloadable import ReloadableApplication


_REGISTRY_TASK_PREFIX = "plugin-registry-install:"
_DEPENDENCIES_TASK_PREFIX = "plugin-deps:"
_MIGRATION_TASK_KEY = "desktop-data-migration"
_ERROR_STATUS = {
    PluginManagerError: 409,
    KeyError: 404,
    ValueError: 400,
    TimeoutError: 409,
    OSError: 500,
}
_OPTIONAL_ERROR_STATUS = (
    (f"{__package__}.plugins.registry_client", "PluginRegistryError", 502),
    (f"{__package__}.auth.cas", "LoginVerificationError", 409),
    (f"{__package__}.auth.credentials", "CredentialStoreError", 400),
)


def _error_status(exc: Exception) -> int | None:
    # An exception's defining module is already loaded if the service raised it.
    for module, name, status in _OPTIONAL_ERROR_STATUS:
        error = getattr(sys.modules.get(module), name, None)
        if error is not None and isinstance(exc, error):
            return status
    return next((status for error, status in _ERROR_STATUS.items() if isinstance(exc, error)), None)


class _DesktopRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Pydantic validation errors can include the rejected input.
                raise HTTPException(400, "请求参数或 JSON 格式无效") from exc
            except Exception as exc:
                status = _error_status(exc)
                if status is None:
                    raise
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


class _MigrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_dir: StrictStr
    overwrite: StrictBool = False

    @field_validator("source_dir")
    @classmethod
    def validate_source_dir(cls, value: str) -> str:
        if not value.strip() or "\0" in value:
            raise ValueError("Invalid legacy data directory")
        return value


class _MigrationRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipt_path: StrictStr | None = None


class _DevDataSourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    academic_source: StrictStr = Field(pattern=r"^(real|mock)$")
    mock_base_url: StrictStr | None = Field(default=None, max_length=256)


@cache
def _pinned_registry_installer():
    from .plugins.registry_client import PluginRegistryClient, PluginRegistryError

    class RegistryInstaller(PluginRegistryClient):
        """Limit candidates for pinned installs while preserving Registry validation."""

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

    return RegistryInstaller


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
    from .plugins.registry_preferences import RegistryPreferences

    if include_beta is None:
        include_beta = RegistryPreferences(state.plugin_manager.config.data_dir).include_beta()
    return ("stable", "beta") if include_beta else ("stable",)


def _require_no_task(jobs, task_key: str) -> None:
    task = jobs.snapshot(prefix=task_key).get(task_key)
    if task is not None and task["status"] == "running":
        raise PluginManagerError("插件已有安装任务进行中")


def _migration_paths(config: AppConfig) -> dict[str, str]:
    return {
        name: str(getattr(config, name).absolute())
        for name in ("data_dir", "plugins_dir", "models_dir", "logs_dir", "uv_cache_dir")
    }


def _managed_migration_root(config: AppConfig) -> Path:
    data = config.data_dir.absolute()
    root = data.parent
    if (
        data != root / "data"
        or config.auth_dir.absolute() != data / "auth"
        or config.plugins_dir.absolute() != root / "plugins"
        or config.models_dir.absolute() != root / "models"
        or config.logs_dir.absolute() != root / "logs"
        or data.resolve() != data
    ):
        raise HTTPException(409, "Migration requires the managed desktop directory layout")
    return root


def _migration_preflight(body: _MigrationRequest, config: AppConfig):
    from .desktop_migration import DesktopDataMigrator, MigrationError

    root = _managed_migration_root(config)
    try:
        source = Path(body.source_dir).resolve(strict=True)
        if not source.is_dir():
            raise ValueError("Legacy data path must be a directory")
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(400, "Legacy data directory is missing or invalid") from exc
    try:
        migrator = DesktopDataMigrator(source, root, overwrite=body.overwrite)
        return migrator, migrator.plan()
    except MigrationError as exc:
        raise HTTPException(409, str(exc)) from exc


def _migration_receipt_path(data: Path, value: str | None = None) -> Path:
    from .desktop_migration import BACKUP_PREFIX, RECEIPT_NAME

    if value is not None and (not value.strip() or "\0" in value):
        raise HTTPException(400, "Invalid migration receipt path")
    path = data / (RECEIPT_NAME if value is None else value)
    try:
        relative = path.relative_to(data)
        if path.resolve() != path:
            raise ValueError("Linked or noncanonical path")
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(400, "Migration receipt must be inside the managed data directory") from exc
    parts = relative.parts
    archived = (
        len(parts) == 2 and parts[0].startswith(BACKUP_PREFIX) and parts[1] == "previous-receipt.json"
    )
    if parts != (RECEIPT_NAME,) and not archived:
        raise HTTPException(400, "Expected the current migration receipt or an archived receipt")
    return path


def _migration_receipt_summary(path: Path, root: Path) -> dict | None:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise HTTPException(409, "Migration receipt must be a regular file")
        with path.open(encoding="utf-8") as stream:
            receipt = json.load(stream)
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise HTTPException(409, "Invalid migration receipt") from exc
    if (
        not isinstance(receipt, dict)
        or type(receipt.get("version")) is not int
        or receipt["version"] != 1
        or receipt.get("target_root") != str(root)
        or not isinstance(receipt.get("source_root"), str)
        or receipt.get("state") not in ("in_progress", "complete", "rolling_back", "rolled_back")
        or not isinstance(receipt.get("files"), list)
        or not isinstance(receipt.get("created_directories"), list)
    ):
        raise HTTPException(409, "Invalid migration receipt for this desktop root")
    return {
        "version": receipt["version"],
        "source_root": receipt["source_root"],
        "target_root": receipt["target_root"],
        "state": receipt["state"],
        "file_count": len(receipt["files"]),
        "directory_count": len(receipt["created_directories"]),
    }


def _active_migration(jobs: NamedTaskCoordinator) -> dict | None:
    task = jobs.snapshot(prefix=_MIGRATION_TASK_KEY).get(_MIGRATION_TASK_KEY)
    return task if task is not None and task["status"] == "running" else None


class DesktopTaskManager(TaskManager):
    def cancel(self, task_id: str) -> dict[str, object]:
        # Both the legacy and v1 routes use the owning manager to cancel tasks.
        migration = _active_migration(self.named_tasks)
        if migration is not None and migration["id"] == task_id:
            raise HTTPException(409, "正在迁移桌面数据，无法取消")
        return super().cancel(task_id)


async def _complete_write(operation):
    worker = asyncio.create_task(operation)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # An executor write can outlive the request. Keep the gate held until it finishes.
        await asyncio.gather(worker, return_exceptions=True)
        raise


def build_desktop_api_router(
    reloadable: ReloadableApplication, *, rollback_active: asyncio.Event,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", route_class=_DesktopRoute)
    plugin_mutations = asyncio.Lock()
    credential_updates = asyncio.Lock()
    preference_updates = asyncio.Lock()
    maintenance_lock = asyncio.Lock()
    migration_jobs = reloadable.shared_task_manager.named_tasks

    async def current_state() -> AsyncIterator[State]:
        async with _generation_state(reloadable) as state:
            yield state

    async def maintenance_state() -> AsyncIterator[State]:
        async with maintenance_lock, _generation_state(reloadable) as state:
            yield state

    async def reload_after_migration() -> None:
        # A reload that started during file changes may have read the old plugin state.
        ongoing = reloadable._reload_task
        if ongoing is not None and not ongoing.done():
            await asyncio.shield(ongoing)
        await reloadable.request_reload()

    async def changing_plugins() -> AsyncIterator[State]:
        # Take the lock before the lease. A queued mutation must see the
        # generation produced by the previous mutation.
        async with plugin_mutations, _generation_state(reloadable) as state:
            yield state

    @router.get("/migration/status")
    async def migration_status(state: State = Depends(current_state)):
        config = state.plugin_manager.config
        data = config.data_dir.absolute()

        def read_status():
            path = _migration_receipt_path(data)
            return path, _migration_receipt_summary(path, data.parent)

        # Completion publishes the receipt before clearing the running task.
        # Capture the task first so a stale receipt cannot signal completion.
        active = _active_migration(migration_jobs)
        path, receipt = await asyncio.to_thread(read_status)
        return {
            "has_receipt": receipt is not None,
            "receipt_path": str(path),
            "receipt": receipt,
            "active_task": active,
            "target_root": str(data.parent),
            "paths": _migration_paths(config),
        }

    @router.post("/migration/plan")
    async def migration_plan(body: _MigrationRequest, state: State = Depends(current_state)):
        _, plan = await asyncio.to_thread(_migration_preflight, body, state.plugin_manager.config)
        return {
            **plan.to_dict(),
            "directory_count": len(plan.directories),
            "skipped_legacy_plugins": [asdict(note) for note in plan.plugin_notes if not note.compatible],
        }

    @router.post("/migration/run")
    async def migration_run(body: _MigrationRequest, state: State = Depends(maintenance_state)):
        active = _active_migration(migration_jobs)
        if active is not None:
            return {"ok": True, "task": active, "already_running": True}
        migrator, _ = await asyncio.to_thread(_migration_preflight, body, state.plugin_manager.config)
        loop = asyncio.get_running_loop()

        def worker(progress: TaskProgressReporter):
            progress(10, "正在迁移桌面数据")
            progress.log(f"开始迁移：{migrator.source_root} → {migrator.target_root}")
            plan = migrator.migrate()
            # Schedule the swap before publishing task completion. The swap itself drains leases separately.
            asyncio.run_coroutine_threadsafe(reload_after_migration(), loop).result()
            counts = plan.estimated_actions
            progress.log(f"已复制 {counts['copy']} 个文件，已覆盖 {counts['overwrite']} 个文件")
            if counts["conflict"]:
                progress.log(f"跳过 {counts['conflict']} 个冲突文件", level="warning")
            progress(100, "桌面数据迁移完成")

        task, created = migration_jobs.start(_MIGRATION_TASK_KEY, "迁移桌面数据", worker)
        return {"ok": True, "task": asdict(task), "already_running": not created}

    @router.post("/migration/rollback")
    async def migration_rollback(body: _MigrationRollbackRequest | None = None):
        def rollback(config: AppConfig):
            from .desktop_migration import DesktopDataMigrator, MigrationError

            root = _managed_migration_root(config)
            path = _migration_receipt_path(root / "data", body.receipt_path if body else None)
            if _migration_receipt_summary(path, root) is None:
                raise HTTPException(404, "Migration receipt not found")
            try:
                return DesktopDataMigrator.rollback(path)
            except (MigrationError, ValueError, KeyError, TypeError) as exc:
                raise HTTPException(409, f"Cannot roll back migration: {exc}") from exc

        async with maintenance_lock:
            if _active_migration(migration_jobs) is not None:
                raise HTTPException(409, "Desktop data migration is running")
            async with _generation_state(reloadable) as state:
                config = state.plugin_manager.config

            async def rollback_and_reload():
                count = await asyncio.to_thread(rollback, config)
                await reload_after_migration()
                return count

            rollback_active.set()
            try:
                count = await _complete_write(rollback_and_reload())
            finally:
                rollback_active.clear()
        return {"ok": True, "result": {"rolled_back_files": count}}

    @router.get("/plugins")
    async def get_plugins(state: State = Depends(current_state)):
        snapshot = await asyncio.to_thread(
            plugin_overview, state.plugin_manager, state.plugin_registry, state.plugin_runtime.services,
        )
        return JSONResponse(snapshot)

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
        from .plugins.registry_client import PluginRegistryClient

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
        from .plugins.registry_preferences import RegistryPreferences

        preferences = RegistryPreferences(state.plugin_manager.config.data_dir)
        async with preference_updates:
            await asyncio.to_thread(preferences.set_include_beta, body.include_beta)
        return {"include_beta": body.include_beta}

    @router.post("/plugins/registry/install")
    async def registry_install(body: _RegistryInstall, state: State = Depends(changing_plugins)):
        from packaging.version import Version

        from .plugins.registry_client import PluginRegistryClient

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
                client = state.desktop_pinned_registry_installer = _pinned_registry_installer()(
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

    @router.post("/plugins/install-upload")
    async def install_zip(request: Request, state: State = Depends(changing_plugins)):
        from tempfile import TemporaryDirectory
        if not state.plugin_manager.mutable:
            raise HTTPException(409, "当前插件配置为只读")
        with TemporaryDirectory(prefix="fc-upload-") as directory:
            archive = Path(directory) / "plugin.zip"
            size = 0
            with archive.open("wb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 50 * 1024 * 1024:
                        raise HTTPException(413, "插件包不能超过 50 MB")
                    output.write(chunk)
            if not size:
                raise HTTPException(400, "插件包为空")
            plugin = await asyncio.to_thread(state.plugin_manager.install_from_path, str(archive))
            return {"ok": True, "plugin_id": plugin.id, "name": plugin.name}

    @router.post("/settings/cache/clear")
    async def clear_cache(state: State = Depends(maintenance_state)):
        await asyncio.to_thread(state.plugin_runtime.services.get("cache_store").clear)
        return {"ok": True}

    @router.post("/accounts/sessions/clear")
    async def clear_sessions(state: State = Depends(maintenance_state)):
        from .auth.cas import LoginVerificationError
        async with credential_updates:
            services = state.plugin_runtime.services
            broker = services.get("verification_broker")
            challenge = broker.current()
            if challenge:
                try:
                    broker.request_cancel(str(challenge["id"]))
                except LoginVerificationError:
                    pass
            await asyncio.to_thread(services.get("webvpn_session").clear_session)
            errors = await state.plugin_runtime.clear_plugin_sessions()
            if errors:
                raise HTTPException(409, "部分会话清理失败：" + "；".join(errors))
            return {"ok": True}

    @router.get("/settings")
    async def get_settings(state: State = Depends(current_state)):
        snapshot = await asyncio.to_thread(
            settings_snapshot, state.plugin_registry, state.plugin_runtime.services,
        )
        return JSONResponse(snapshot)

    @router.put("/settings")
    async def save_settings(body: dict[str, Any], state: State = Depends(maintenance_state)):
        values = body["values"] if set(body) == {"values"} else body
        if not isinstance(values, dict):
            raise ValueError("values 必须是 JSON 对象")
        if _active_migration(migration_jobs) is not None:
            raise HTTPException(409, "正在执行数据迁移，请稍后再保存设置")

        async def save_and_reload():
            updated, needs_reload = await update_settings(state.plugin_runtime, values)
            reloading = await reloadable.request_reload() if needs_reload else False
            return {"values": updated, "reloading": reloading}

        return await _complete_write(save_and_reload())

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

    from .core.dev_source import (
        call_mock_admin,
        is_dev_mode,
        load_dev_source,
        probe_mock_server,
        save_dev_source,
    )

    if is_dev_mode():
        @router.get("/dev/data-source")
        async def get_dev_data_source(state: State = Depends(current_state)):
            data_dir = state.plugin_manager.config.data_dir
            cfg = await asyncio.to_thread(load_dev_source, data_dir)
            server = await asyncio.to_thread(probe_mock_server, cfg.mock_base_url)
            return {
                "dev_mode": True,
                "academic_source": cfg.academic_source,
                "mock_base_url": cfg.mock_base_url,
                "mock_server": server,
            }

        @router.put("/dev/data-source")
        async def put_dev_data_source(
            body: _DevDataSourceUpdate,
            state: State = Depends(maintenance_state),
        ):
            data_dir = state.plugin_manager.config.data_dir

            async def apply_and_reload():
                previous = await asyncio.to_thread(load_dev_source, data_dir)
                updated = await asyncio.to_thread(
                    save_dev_source,
                    data_dir,
                    academic_source=body.academic_source,
                    mock_base_url=body.mock_base_url,
                )
                changed = updated != previous
                reloading = await reloadable.request_reload() if changed else False
                server = await asyncio.to_thread(probe_mock_server, updated.mock_base_url)
                return {
                    "ok": True,
                    "dev_mode": True,
                    "academic_source": updated.academic_source,
                    "mock_base_url": updated.mock_base_url,
                    "mock_server": server,
                    "reloading": reloading,
                }

            return await _complete_write(apply_and_reload())

        @router.get("/dev/mock/state")
        async def get_dev_mock_state(state: State = Depends(current_state)):
            cfg = await asyncio.to_thread(load_dev_source, state.plugin_manager.config.data_dir)
            try:
                return await asyncio.to_thread(call_mock_admin, cfg.mock_base_url, "GET", "/state")
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc

        @router.post("/dev/mock/reset")
        async def post_dev_mock_reset(state: State = Depends(current_state)):
            data_dir = state.plugin_manager.config.data_dir
            cfg = await asyncio.to_thread(load_dev_source, data_dir)

            def reset_all():
                result = call_mock_admin(cfg.mock_base_url, "POST", "/reset")
                mock_webvpn = data_dir / "dev_mock" / "webvpn"
                for name in ("selection_info.json", "catalog_desktop.json", "catalog_worker_cache.json"):
                    (mock_webvpn / name).unlink(missing_ok=True)
                return result

            try:
                return await asyncio.to_thread(reset_all)
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc

        @router.post("/dev/mock/course/{lesson_id}/capacity")
        async def post_dev_mock_course_capacity(
            lesson_id: int,
            body: dict[str, Any],
            state: State = Depends(current_state),
        ):
            cfg = await asyncio.to_thread(load_dev_source, state.plugin_manager.config.data_dir)
            try:
                return await asyncio.to_thread(
                    call_mock_admin, cfg.mock_base_url, "POST", f"/course/{lesson_id}/capacity", body,
                )
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc

        @router.post("/dev/mock/lab/group/{group_id}/capacity")
        async def post_dev_mock_lab_group_capacity(
            group_id: str,
            body: dict[str, Any],
            state: State = Depends(current_state),
        ):
            cfg = await asyncio.to_thread(load_dev_source, state.plugin_manager.config.data_dir)
            try:
                return await asyncio.to_thread(
                    call_mock_admin, cfg.mock_base_url, "POST", f"/lab/group/{group_id}/capacity", body,
                )
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc

        @router.post("/dev/mock/lab/slot/{slot_id}/flags")
        async def post_dev_mock_lab_slot_flags(
            slot_id: str,
            body: dict[str, Any],
            state: State = Depends(current_state),
        ):
            cfg = await asyncio.to_thread(load_dev_source, state.plugin_manager.config.data_dir)
            try:
                return await asyncio.to_thread(
                    call_mock_admin, cfg.mock_base_url, "POST", f"/lab/slot/{slot_id}/flags", body,
                )
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc

        @router.post("/dev/mock/config")
        async def post_dev_mock_config(
            body: dict[str, Any],
            state: State = Depends(current_state),
        ):
            cfg = await asyncio.to_thread(load_dev_source, state.plugin_manager.config.data_dir)
            try:
                return await asyncio.to_thread(call_mock_admin, cfg.mock_base_url, "POST", "/config", body)
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc

    return router
