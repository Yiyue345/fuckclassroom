# 桌面端开发与打包指南（Phase 0–5）

## 桌面界面

首次打开时可保存桂电账号并选择常用功能。引导沿用账户页的凭据保存接口，实际登录和二次验证由对应功能触发。常用功能在侧栏优先排列，不改变插件启用状态。点标题栏的「更多」可重新运行引导。

- 按 Ctrl+K 或点击标题栏搜索框，查找功能、课程、任务及本地笔记。笔记按课程名、课次名和文件名匹配，选择结果后进入文件管理。
- 在「设置 → 外观」调整主题和关闭窗口后的行为。在「设置 → 存储与高级」打开开发者诊断入口。
- 本科和实验选退课确认后有 3 秒撤销时间。倒计时结束才发起提交，已提交的操作需以教务系统结果为准。
- 主窗口标题栏高 42 px，侧栏宽 224 px，折叠后为 52 px。子窗口位置取自实际内容区，包含更新横幅占用的高度。Windows 支持时启用 Mica，其余环境使用主题背景色。

## 目录与职责

| 目录 | 职责 |
| --- | --- |
| `apps/desktop/src/` | Vue 3 AppShell，负责启动引导、运行概览、插件与市场、任务中心、声明式设置、统一账户与认证弹窗。通过 Tauri IPC 调用窗口/托盘/通知等桌面能力，通过本地 HTTP Bearer 控制面调用 Sidecar `/api/v1/*`。 |
| `apps/desktop/src-tauri/` | Rust Tauri Core，负责窗口、托盘、单实例、托管运行时离线引导、Sidecar 启动握手与进程树回收、多插件子 WebView LRU 容器（`plugin_views.rs`），以及 Host Bridge 和 Event Hub。 |
| `fuckclassroom/` | Python Sidecar，默认入口为 `desktop_runtime.py` + `desktop_api.py` + `desktop_plugin_ui.py`，复用 `core_ui/services.py` 提供 FastAPI 业务接口、插件 UI 托管/Scoped Token、任务与插件管理。Phase 0 原型入口为 `desktop_sidecar.py`。 |
| `schemas/` & `packages/contracts/` | ADR-05 冻结的 Event v1 / Desktop API v1 / Plugin UI v1 JSON Schema 与零依赖 TypeScript 契约包 `@fuckclassroom/contracts`。 |
| `packages/ui-kit/` & `packages/plugin-ui-sdk/` | 共享 Vue 组件、主题和插件 UI v1 客户端。 |
| `plugins-ui/` | 8 个可独立构建和打包的官方 Vue 业务插件。 |

分层和数据所有权见 [Tauri + Vue 迁移 ADR](tauri-vue-migration-adr.md)。各阶段的验收进度见 [迁移进度](tauri-migration-progress.md)。

处理插件调用 `_navigate` 打开课程录播首页时，可只传 `{"target":"classroom"}`，也兼容两个 ID 同时为空字符串。指定课次或打开文件管理时，必须同时提供有效的 `course_id` 和 `lesson_id`。重复点击同一课次链接会重新定位，侧栏切换仍保留当前页面。

## 本地开发

在 Windows x64 上准备 Node.js 22（带 Corepack）、Python 3.12、Rust stable MSVC、Visual Studio C++ Build Tools、Windows SDK 和 Edge WebView2 Runtime。从仓库根目录运行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/core.txt
corepack install --global pnpm@10.28.2
corepack pnpm install --frozen-lockfile
corepack pnpm --filter @fuckclassroom/plugin-ui-sdk run build
corepack pnpm --dir apps/desktop run tauri dev
```

Tauri 会启动 Vite（`http://127.0.0.1:5173`）。源码模式优先使用仓库的 `.venv`，默认把开发数据写入 `data/`。可用 `FC_PYTHON_EXE` 和 `FC_UV_BIN` 指定开发工具，用 `FC_DATA_DIR` 指定开发数据目录。

### 开发模拟教务后端（仅开发模式）

为了在学校选课或实验选课未开放时进行本地端到端联调，仓库内置了基于 Rust（`tokio`）的高性能模拟后端 `apps/mock-academic-server`（包名 `fc-mock-academic-server`，默认监听 `http://127.0.0.1:18765`），覆盖本科选课、全校开课查询、定时选课/候补以及实验课整组/单项时间组合选退课与候补协议。

- 在 `tauri dev` 开发模式下，标题栏右侧会显示 `实际源` / `模拟源` 按钮（也可通过 `Ctrl+K` 搜索「数据源」进入），可切换学校实际源与开发模拟源，并按需展开课程名额、实验分组与高级调试项。
- 也可以手动独立运行模拟后端：`cargo run -p fc-mock-academic-server -- --port 18765`。
- 切换至开发模拟源后，模拟会话、选课缓存和候补任务会隔离存放在 `data/dev_mock/`，不会影响真实的学校教务会话与数据。
- 正式构建版本（`pnpm run build` / `tauri build`）会通过 Vite `import.meta.env.DEV`、Rust `#[cfg(debug_assertions)]` 以及 Sidecar `FC_DEV_MODE` 三层编译/运行期门禁彻底移除前端切换入口、Tauri 托管命令及后端 `/api/v1/dev/*` 接口。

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

Desktop CI 在 Windows 上分别用 Python 3.12 和 3.13 运行下列桌面后端测试。可以使用对应版本创建本地 `.venv` 复现。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements/core.txt httpx
$desktopTests = @(
    'tests.test_desktop_e2e_backend'
    'tests.test_desktop_media'
    'tests.test_desktop_plugin_ui'
    'tests.test_desktop_runtime'
    'tests.test_desktop_core_api'
    'tests.test_protocol_schemas'
    'tests.test_dependency_conflict_defense'
    'tests.test_playwright_system_browser'
    'tests.test_registry_compat_matrix'
    'tests.test_plugin_installer_strategy'
    'tests.test_classroom_desktop_api'
    'tests.test_pipeline_desktop_api'
    'tests.test_attendance_desktop_api'
    'tests.test_selection_desktop_api'
    'tests.test_desktop_migration'
    'tests.test_desktop_migration_api'
    'tests.test_desktop_benchmark'
    'tests.test_updater_manifest'
    'tests.test_desktop_bundle_scripts'
    'tests.test_desktop_sidecar_proto'
    'tests.test_desktop_startup_perf'
    'tests.test_legacy_web_audit'
    'tests.test_plugin_release_builder'
    'tests.test_phase0_baseline'
)
.\.venv\Scripts\python.exe -B -m unittest @desktopTests -v
.\.venv\Scripts\python.exe -B scripts/audit_legacy_web_surface.py --require-backend-api-ready
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml
corepack pnpm --filter @fuckclassroom/contracts run build
corepack pnpm --filter @fuckclassroom/ui-kit run build
corepack pnpm --filter @fuckclassroom/ui-kit run test
corepack pnpm --filter @fuckclassroom/plugin-ui-sdk run build
corepack pnpm --filter @fuckclassroom/plugin-ui-sdk run test
npm pack --dry-run ./packages/plugin-ui-sdk
corepack pnpm --dir apps/desktop run typecheck
corepack pnpm --dir apps/desktop run build
.\.venv\Scripts\python.exe -m pip install -r requirements/all.txt httpx
.\.venv\Scripts\python.exe -B scripts/build_all_plugins.py --version 0.3.0 --out-dir output/plugin-releases --build-ui
.\.venv\Scripts\python.exe -B -m unittest tests.test_all_plugin_ui_bundles -v
```

插件包清单位于 `output/plugin-releases/manifest-index.json`。按清单中的相对路径查找 ZIP、校验和和发布记录。每批产物位于 `batches/<批次 SHA-256>/<plugin_id>/`，构建成功后才切换索引。插件包 E2E 需要先构建全部 8 个 UI，CI 会将测试跳过视为失败。

在 Windows 上单独验证 Job Object 清理可运行 `cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml --test windows_job_cleanup`。测试先确认 `cmd.exe` 和它启动的 `ping.exe` 都在同一个 Job 中运行，再检查关闭 Job 句柄后两者是否在三秒内退出。

## 构建和验收 Windows x64 安装包

在装有上述构建工具的 Windows x64 环境中，将 `uv.exe` 加入 `PATH`，然后从仓库根目录运行以下命令。

```powershell
uv --version
python -B scripts/prepare_desktop_runtime.py
python -B scripts/stage_desktop_plugins.py
corepack pnpm --dir apps/desktop exec tauri build --config src-tauri/tauri.bundle.conf.json
python -B scripts/verify_clean_windows_bundle.py
```

安装向导的插件页默认全选，可全部取消。选择文字提取会选中课程录播，转写、OCR 和 AI 总结依赖文字提取，签到依赖课程录播。取消前置插件会同时取消依赖项。安装包携带全部插件和依赖，勾选范围决定首次启动安装哪些插件，不影响安装包体积。已有插件目录会保留，取消勾选不会卸载旧插件。静默全新安装默认全选，静默升级保留已有选择。

`stage_desktop_plugins.py` 构建 8 个官方插件并准备 Windows x64 离线依赖。可用 `--offline` 复用已缓存的插件 wheel，已构建最新插件 UI 时可用 `--skip-ui`。安装器将选择写入 `resources/runtime/official/pending.txt`，首次启动通过托管环境完成校验、安装及启用后移除该文件。转写模型等业务资源仍需按需下载。

准备脚本将独立 Python、uv、应用 wheel、依赖 wheel 和 `manifest.json` 放到 `apps/desktop/src-tauri/resources/runtime/`。运行时标记包含每个 wheel 的文件名和 SHA-256，替换依赖 wheel 后应重新暂存运行时。NSIS 安装包输出到 `target/release/bundle/nsis/`。

检查全选安装时，先比对解包目录和本次暂存的运行时文件，再在解包目录的 `resources/runtime/official/pending.txt` 写入 `auto` 模拟安装器选择。使用 `--strict-bundle --keep-temp` 验收后，检查输出的 `app_root` 下 `plugins/` 与 `data/plugin_state.json`，确认八个插件已安装并启用。

验证脚本在隔离环境里启动 release 宿主，检查核心 venv、运行时标记和启动日志，再模拟宿主崩溃并检查 Sidecar 进程是否全部退出。CI 从 NSIS 安装包解出应用并运行 `python -B scripts/verify_clean_windows_bundle.py --strict-bundle --exe <解包目录>/fuckclassroom-desktop.exe`，要求可执行文件旁自带完整运行时。默认的本地开发模式允许在缺少随包运行时清单时从暂存目录补齐。排查验证失败时可以加 `--keep-temp` 保留验证目录。

在干净的 Windows x64 虚拟机里补做安装验收。虚拟机应有 WebView2 Runtime，并使用未安装系统 Python、没有旧版应用数据的用户环境。

1. 双击 NSIS 安装包并启动应用。确认首次启动使用随包 wheelhouse 创建核心 venv，启动状态最终为 `ready`。预装 WebView2 后，可断网复核首次启动。
2. 退出并再次启动。确认应用复用已创建的 `environments/core`，Sidecar 正常就绪。
3. 在任务管理器中只结束桌面宿主进程，确认它启动的 Python 解释器和子 Worker 随之退出。

### 签名与 Release 资产

Desktop CI 在推送 `v0.3.*` 标签，或手动运行并勾选 `build_installer` 时构建安装包。手动构建可以用于无签名测试。标签构建在暂存运行时之前校验签名配置及标签与 `fuckclassroom.__version__` 的对应关系，例如 `v0.3.0-alpha.1` 对应 Python 版本 `0.3.0a1`。

在仓库的 **Settings → Secrets and variables → Actions** 配置以下值。

| 名称 | GitHub 配置 | 用途 |
| --- | --- | --- |
| `TAURI_SIGNING_PRIVATE_KEY` | Secret，必填 | Tauri Ed25519 签名私钥。 |
| `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | Secret，按需 | 签名私钥的密码。 |
| `TAURI_UPDATER_PUBLIC_KEY` | Variable，必填 | 内置在桌面应用中的对应验签公钥。 |
| `TAURI_UPDATER_ENDPOINT` | Variable，可选 | 更新清单 HTTPS 地址，默认指向仓库的 `releases/latest/download/latest.json`。 |

1. 从成功的标签工作流下载 `fuckclassroom-windows-x64-nsis` 和 `fuckclassroom-windows-x64-updater`。
2. 把其中的 `*-setup.exe`、对应的 `*-setup.exe.sig` 和 `latest.json` 上传到同一标签的 GitHub Release 资产。保留安装包文件名，使其与 `latest.json` 里的下载地址一致。
3. 发布 Release，确认更新地址能获取该清单及其指向的安装包。使用默认地址时，GitHub 的 Latest Release 必须指向本次发布。

### 性能基准

```powershell
.\.venv\Scripts\python.exe -B scripts/desktop_benchmark.py --mode desktop `
    --desktop-exe target/release/fuckclassroom-desktop.exe `
    --json-out desktop-benchmark.json --markdown-out desktop-benchmark.md --fail-on-gate
```

该命令测量 Tauri、WebView2 和 Sidecar 的整棵进程树。`--fail-on-gate` 会在报告写入后因门禁 FAIL 返回退出码 `2`。CI 的 Sidecar 观测保留默认退出行为，性能判定写入报告，测量错误仍返回非零。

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
