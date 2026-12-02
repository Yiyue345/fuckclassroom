# 桌面端开发与打包指南（Phase 1–2）

## 目录与职责

| 目录 | 职责 |
| --- | --- |
| `apps/desktop/src/` | Vue 3 AppShell，负责启动引导、运行概览、插件与市场、任务中心、声明式设置、统一账户与认证弹窗。通过 Tauri IPC 调用窗口/托盘/通知等桌面能力，通过本地 HTTP Bearer 控制面调用 Sidecar `/api/v1/*`。 |
| `apps/desktop/src-tauri/` | Rust Tauri Core，负责窗口、托盘、单实例、托管运行时离线引导、Sidecar 启动握手与进程树回收、多插件子 WebView LRU 容器（`plugin_views.rs`），以及 Host Bridge 和 Event Hub。 |
| `fuckclassroom/` | Python Sidecar，默认入口为 `desktop_runtime.py` + `desktop_api.py` + `desktop_plugin_ui.py`，复用 `core_ui/services.py` 提供 FastAPI 业务接口、插件 UI 托管/Scoped Token、任务与插件管理。Phase 0 原型入口为 `desktop_sidecar.py`。 |
| `schemas/` & `packages/contracts/` | ADR-05 冻结的 Event v1 / Desktop API v1 / Plugin UI v1 JSON Schema 与零依赖 TypeScript 契约包 `@fuckclassroom/contracts`。 |

分层和数据所有权见 [Tauri + Vue 迁移 ADR](tauri-vue-migration-adr.md)。

## 本地开发

在 Windows x64 上准备 Node.js 22（带 Corepack）、Python 3.12、Rust stable MSVC、Visual Studio C++ Build Tools、Windows SDK 和 Edge WebView2 Runtime。从仓库根目录运行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/core.txt
corepack install --global pnpm@10.28.2
corepack pnpm install --frozen-lockfile
corepack pnpm --dir apps/desktop run tauri dev
```

Tauri 会启动 Vite（`http://127.0.0.1:5173`）。源码模式优先使用仓库的 `.venv`，默认把开发数据写入 `data/`。可用 `FC_PYTHON_EXE` 和 `FC_UV_BIN` 指定开发工具，用 `FC_DATA_DIR` 指定开发数据目录。

要用 Phase 0 Sidecar 排查宿主握手或原型插件，先退出当前桌面实例，再在同一个终端运行以下命令。

```powershell
$env:FC_SIDECAR_MODULE = 'fuckclassroom.desktop_sidecar'
try {
    corepack pnpm --dir apps/desktop run tauri dev
} finally {
    Remove-Item Env:FC_SIDECAR_MODULE -ErrorAction SilentlyContinue
}
```

## 测试

```powershell
.\.venv\Scripts\python.exe -m pip install httpx
$desktopTests = @(
    'tests.test_desktop_runtime'
    'tests.test_desktop_sidecar_proto'
    'tests.test_desktop_core_api'
    'tests.test_desktop_plugin_ui'
    'tests.test_plugin_installer_strategy'
    'tests.test_desktop_bundle_scripts'
    'tests.test_protocol_schemas'
)
.\.venv\Scripts\python.exe -m unittest @desktopTests -v
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml
corepack pnpm --dir apps/desktop run typecheck
corepack pnpm --dir apps/desktop run build
```

在 Windows 上单独验证 Job Object 清理可运行 `cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml --test windows_job_cleanup`。测试先确认 `cmd.exe` 和它启动的 `ping.exe` 都在同一个 Job 中运行，再检查关闭 Job 句柄后两者是否在三秒内退出。

## 构建和验收 Windows x64 安装包

在装有上述构建工具的 Windows x64 环境中，将 `uv.exe` 加入 `PATH`，然后从仓库根目录运行以下命令。

```powershell
uv --version
python scripts/prepare_desktop_runtime.py
corepack pnpm --dir apps/desktop exec tauri build --config src-tauri/tauri.bundle.conf.json
python scripts/verify_clean_windows_bundle.py
```

准备脚本将独立 Python、uv、应用 wheel、依赖 wheel 和 `manifest.json` 放到 `apps/desktop/src-tauri/resources/runtime/`。NSIS 安装包输出到 `target/release/bundle/nsis/`。验证脚本在隔离环境里启动 release 宿主，检查核心 venv、运行时版本标记和启动日志，再模拟宿主崩溃并检查 Sidecar 进程是否全部退出。排查验证失败时可以加 `--keep-temp` 保留验证目录。

在干净的 Windows x64 虚拟机里补做安装验收。虚拟机应有 WebView2 Runtime，并使用未安装系统 Python、没有旧版应用数据的用户环境。

1. 双击 NSIS 安装包并启动应用。确认首次启动使用随包 wheelhouse 创建核心 venv，启动状态最终为 `ready`。预装 WebView2 后，可断网复核首次启动。
2. 退出并再次启动。确认应用复用已创建的 `environments/core`，Sidecar 正常就绪。
3. 在任务管理器中只结束桌面宿主进程，确认它启动的 Python 解释器和子 Worker 随之退出。

Desktop CI 在推送 `v0.3.*` 标签，或手动运行并勾选 `build_installer` 时构建安装包。验证通过后可在该次运行的 Artifacts 中下载 `fuckclassroom-windows-x64-nsis`。

## 托管目录与排障

Windows 安装版默认使用 `%LOCALAPPDATA%\FuckClassroom\`，通常对应 `%USERPROFILE%\AppData\Local\FuckClassroom\`。

| 子目录 | 用途 |
| --- | --- |
| `runtime/python/` | 托管 Python 预留目录。当前版本直接使用安装包资源里的基础解释器。 |
| `environments/core/` | 共享核心 venv，内含 `Scripts/python.exe` 和运行时版本标记 `.fc-runtime-stamp.json`。 |
| `plugins/`、`models/` | 已安装插件和模型。 |
| `cache/uv/` | uv 缓存。 |
| `logs/` | Sidecar 启动日志 `startup-*.log`。源码开发默认在仓库的 `data/logs/`。 |
| `data/` | 配置、会话、下载和输出。 |

- 启动失败时，先看桌面启动状态里的详情，再查最近一份 `startup-*.log`。在日志文件创建前失败时，可从 `tauri dev` 的终端查看报错。
- 打包资源缺失或离线依赖解析失败时，运行 `python scripts/prepare_desktop_runtime.py --verify-only` 检查暂存资源。
- 强制重建安装版核心 venv 时，先从托盘完全退出应用，再运行下面的命令并重新启动。只删除运行时版本标记，应用会根据安装包资源重建 venv。额外安装到共享 venv 的插件依赖可能需要重新安装。

```powershell
$stamp = Join-Path $env:LOCALAPPDATA 'FuckClassroom\environments\core\.fc-runtime-stamp.json'
Remove-Item -LiteralPath $stamp
```
