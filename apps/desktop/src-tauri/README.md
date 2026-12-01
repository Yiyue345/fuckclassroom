# Desktop host

The default Tauri configuration keeps bundling disabled. From `apps/desktop`, use the NSIS overlay once the Windows runtime resources are staged.

```powershell
corepack pnpm exec tauri build --config src-tauri/tauri.bundle.conf.json
```

Stage the runtime under `src-tauri/resources/runtime` with `manifest.json`, Python, uv, `requirements-core.txt`, and the wheelhouse. The manifest declares `stamp` and can override `python_relpath`, `uv_relpath`, `wheelhouse_relpath`, and `requirements_relpath`. Set `app_wheel` to a wheel filename or `app_wheel_glob` to a pattern that matches one wheel. Increment `stamp` when changing the bundled runtime or its dependencies. The host creates `environments/core` on first launch and reuses it while its stamp and Python executable are present.

A source checkout uses the workspace `.venv` and `data` directories by default. `FC_APP_ROOT` sets the host root, `FC_DATA_DIR` sets the development data directory, and `FC_PYTHON_EXE` and `FC_UV_BIN` select development executables. `FC_SIDECAR_MODULE` defaults to `fuckclassroom.desktop_runtime`. Use `fuckclassroom.desktop_sidecar` for the Phase 0 Python module.

The main webview can fetch its initial state with `get_bootstrap_status` and subscribe to `fc://bootstrap` for updates. `get_sidecar_config` becomes available at `ready`. `restart_sidecar` cancels the active startup or process and queues a fresh bootstrap. Repeated requests share the queued restart until it starts. When a restart reaches `ready`, use its new session ID and token. `fc://event` carries state transitions, and `subscribe_event_channel` receives state transitions, progress, and logs. The snapshot contains up to 256 delivered events in sequence order. Delayed progress for one task can reach the live channel after a newer event for another task.

Linux tray clicks use Tauri’s StatusNotifierItem backend and require a desktop panel that supports StatusNotifierItem.
