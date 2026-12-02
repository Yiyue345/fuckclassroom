# FuckClassroom Tauri 2 + Vue 3 迁移进度跟踪

> 本文档为跨设备协作与会话交接的**单一进度真相源（Living Progress Tracker）**。每次推进阶段性成果或提交代码后同步更新。
> 相关文档：
> - 架构决策与约束：[`docs/tauri-vue-migration-adr.md`](tauri-vue-migration-adr.md)
> - 开发、测试与打包指南：[`docs/desktop-development.md`](desktop-development.md)
> - 协议 Schema 规范：[`schemas/README.md`](../schemas/README.md)
> - `0.2.0` 性能基线：[`docs/phase0-baseline.md`](phase0-baseline.md)

- **当前开发分支**：`tauri-migration`（远端：`origin/tauri-migration`）
- **当前阶段**：**后端全阶段能力（Phase 3 / 4 / 5 后端、Rust Core、协议、SDK、迁移与压测）已基本全部落地并验收通过**；下一步进入**前端多插件宿主、UI Kit 与业务插件独立 Vue UI 建设**
- **最近更新时间**：`2026-12-02`
- **协作分工约定**：
  - **架构约束、方向把控、全部前端/UI 设计与实现、代码审查与验收**：Antigravity 主导
  - **Python 后端运行时、Rust 基础设施、打包脚本与协议单测**：可按需结合 Codex CLI（`gpt-6.2-sol high` / `xhigh`）并行实现与质检

---

## 一、总阶段进度总览

| 阶段 | 目标 | 状态 | 关键里程碑 / 对应提交 |
| :--- | :--- | :--- | :--- |
| **Phase 0** | 技术原型、双一票否决实测与 `0.2.0` 基线 | ✅ 已完成 | 实测淘汰沙箱 `iframe`，正式拍板 **Tauri 2 独立子 WebView**；归档基线与中文实验台（`250d9a2`、`8df78e3`、`314831f`） |
| **Phase 1** | 最小桌面闭环 + 干净 Windows 打包验证 | ✅ 已完成 | 生产级 Sidecar、托盘/单实例/Job Object 清理测试、托管运行时离线引导、`uv` 安装策略、NSIS 打包与干净环境验收脚本、Desktop CI（`fb84d14`） |
| **Phase 2** | 通用宿主界面（`core_ui`）与协议冻结 | ✅ 已完成 | Vue 3 完整 AppShell（概览/插件市场/任务中心/声明式设置/账户/验证码弹窗）、三套 v1 JSON Schema 与 `@fuckclassroom/contracts`（`fb84d14`） |
| **Phase 3** | 独立插件 UI 体系与首个业务切片（`classroom`） | 🚧 后端完成，待前端接入 | Rust 多插件子 WebView LRU 容器 + 原生弹出菜单 + 媒体 HMAC Range 流 + 插件 UI Host/L1 RPC + `@fuckclassroom/plugin-ui-sdk` v1 + Registry 双向矩阵 + `classroom` 后端 API 已全部通过验收；待接入前端插件页宿主、`@fuckclassroom/ui-kit` 与 `classroom` 独立 Vue UI |
| **Phase 4** | 全量业务插件迁移 + 共享依赖冲突防线 | 🚧 后端完成，待前端迁移 | 全部 8 个业务插件（`classroom` / `processing` / `transcription` / `ocr` / `ai_summary` / `attendance` / `course_selection` / `lab_selection`）纯 Service 抽离 + `/api/v1/plugins/<id>/*` JSON API + L1 RPC、共享环境联合依赖冲突防线、Playwright 系统浏览器优先均已落地；待逐个建设独立 Vue UI 并在验收后下线旧 `templates/` 与 `static/` |
| **Phase 5** | `0.3.0` 正式发布验收 | 🚧 后端就绪，待实机验收 | Rust Ed25519 更新器后端（后台下载 + 任务门禁确认安装）、`0.2.0 → 0.3.0` 无损数据迁移引擎、整棵进程树性能压测脚本已全部通过验证；待前端更新 UI、真机 VM 安装验收与发布前性能调优 |
| **Phase 6** | `0.4.0+` 按收益架构收敛 | ⏳ 规划中 | 进程化插件独立 venv、局部重启、按需引入 SQLite / `keyring` / 插件集 |

---

## 二、已完成交付清单

### Phase 0（`250d9a2`、`8df78e3`、`314831f`）
- 冻结 [docs/tauri-vue-migration-adr.md](tauri-vue-migration-adr.md)（v1.1）与 [docs/phase0-baseline.md](phase0-baseline.md)（`0.2.0.dev0` 冷启动 `650.32 ms`、空闲工作集 `68.01 MiB`、空闲 CPU `0.31%`）。
- 实测锁定隔离容器为 **Tauri 2 独立子 WebView**（6/6 实质安全项全通过，高权限 IPC 被 Capabilities 明确拒绝），确定模态弹窗/抽屉用 `hide()/show()` 避让、Toast 锚定顶栏、下拉菜单用原生弹出菜单。

### Phase 1 & Phase 2（`fb84d14`）
- **Python 生产级 Headless Sidecar**：[desktop_runtime.py](../fuckclassroom/desktop_runtime.py)、[desktop_api.py](../fuckclassroom/desktop_api.py)、[core_ui/services.py](../fuckclassroom/plugins/core_ui/services.py)、[installer.py](../fuckclassroom/plugins/installer.py)。
- **Tauri 2 Rust Core 与离线运行时引导**：[runtime_bootstrap.rs](../apps/desktop/src-tauri/src/runtime_bootstrap.rs)、[sidecar.rs](../apps/desktop/src-tauri/src/sidecar.rs)、[tray.rs](../apps/desktop/src-tauri/src/tray.rs)、[event_hub.rs](../apps/desktop/src-tauri/src/event_hub.rs)、[host_bridge.rs](../apps/desktop/src-tauri/src/host_bridge.rs)、[windows_job.rs](../apps/desktop/src-tauri/src/windows_job.rs)（含 [windows_job_cleanup.rs](../apps/desktop/src-tauri/tests/windows_job_cleanup.rs)）。
- **干净打包与 CI**：[prepare_desktop_runtime.py](../scripts/prepare_desktop_runtime.py)、[verify_clean_windows_bundle.py](../scripts/verify_clean_windows_bundle.py)、[.github/workflows/desktop-ci.yml](../.github/workflows/desktop-ci.yml)。
- **协议 Schema 与契约包**：[schemas/](../schemas/)、[packages/contracts/](../packages/contracts/)、[tests/test_protocol_schemas.py](../tests/test_protocol_schemas.py)。
- **Vue 3 通用宿主 AppShell**：[apps/desktop/src/App.vue](../apps/desktop/src/App.vue)、5 个 Pinia Store 与核心视图。

### Phase 3 / 4 / 5 后端全栈交付（`bf9a6ab` + 本轮 B1–B6 后端里程碑）
- **Rust Core 原生底座（`31/31` Rust 测试通过，0 警告）**：
  - [plugin_views.rs](../apps/desktop/src-tauri/src/plugin_views.rs)：多插件子 WebView LRU 容器（保活、浮层联动、`close_all_plugin_webviews`）。
  - [popup_menu.rs](../apps/desktop/src-tauri/src/popup_menu.rs)：`show_native_popup_menu` 系统菜单（解决 WebView2 HWND 下拉遮挡，点击经 `fc://popup-menu-selected` 回传主窗口）。
  - [updater.rs](../apps/desktop/src-tauri/src/updater.rs)：Tauri Ed25519 更新器后端（`get_updater_status` / `check_app_update` / `download_app_update` / `install_app_update`，支持后台下载并在活动任务存在时拒绝非强制重启）。
  - [commands.rs](../apps/desktop/src-tauri/src/commands.rs)：严格 HTTPS 外链打开 `open_external_url` 等共 7 个新增主窗口独占命令。
- **生产媒体数据面 + 插件 UI Host + 协议契约同步**：
  - [desktop_media.py](../fuckclassroom/desktop_media.py)：短时效、路径/用途绑定、可复用 HMAC 签名媒体会话（`POST /api/v1/media/sign` + `GET|HEAD /api/v1/media/stream/{token}`），异步分块 `HTTP 206 Range` 传输。
  - [desktop_plugin_ui.py](../fuckclassroom/desktop_plugin_ui.py) & [desktop_runtime.py](../fuckclassroom/desktop_runtime.py)：暴露 `settings_sections`、L1 微插槽 RPC 调用（`POST /api/v1/host/plugins/{id}/micro-slots/{slot}/invoke`）与插件页 `_rpc` 桥接（`POST /api/v1/plugins/{id}/_rpc`）。
  - [schemas/plugin-ui/v1/manifest.schema.json](../schemas/plugin-ui/v1/manifest.schema.json)、[schemas/desktop/v1/api.schema.json](../schemas/desktop/v1/api.schema.json)、[packages/contracts/src/index.ts](../packages/contracts/src/index.ts)：修复带下划线插件 ID 校验，补齐媒体、RPC、弹出菜单、更新器及插件扩展全部 v1 类型契约。
- **共享环境依赖冲突防线 + Playwright 系统浏览器 + Registry 双向兼容矩阵**：
  - [dependency_resolver.py](../fuckclassroom/plugins/dependency_resolver.py) + [installer.py](../fuckclassroom/plugins/installer.py) + [manager.py](../fuckclassroom/plugins/manager.py)：联合约束静态冲突拦截、临时约束文件 + `uv --dry-run` 预检、已加载原生扩展升级后标记 `sidecar_restart_required`。
  - [browser_launcher.py](../fuckclassroom/auth/browser_launcher.py) + [session.py](../fuckclassroom/auth/session.py) / [webvpn.py](../fuckclassroom/auth/webvpn.py) / [browser.py](../fuckclassroom/course_selection/browser.py)：默认优先复用系统 Edge/Chrome 并平滑回退内置 Chromium；`post_install` 自动跳过冗余 200MB Chromium 下载。
  - [registry_client.py](../fuckclassroom/plugins/registry_client.py) + [build_registry_artifact.py](../examples/plugin-template/scripts/build_registry_artifact.py)：`0.2.0 (web)` ↔ `0.3.0 (desktop)` 双向兼容矩阵与 `ui_support` 标识、支持打包 `ui/` 静态资源。
- **全部 8 个业务插件纯 Service 抽离 + `/api/v1/plugins/<id>/*` JSON API + L1 RPC（旧 Jinja 路由零回归）**：
  - 课程与媒体/AI 链路（24 接口 + 8 RPC）：`classroom`、`processing`、`transcription`、`ocr`、`ai_summary`。
  - 签到与选课/实验课（34 接口 + 6 RPC）：`attendance`、`course_selection`（含全校开课目录服务端搜索/筛选/排序/分页与定时选课/Hy2 状态）、`lab_selection`。
- **跨仓 SDK、无损数据迁移与性能压测**：
  - [packages/plugin-ui-sdk/](../packages/plugin-ui-sdk/)：升级生产版 `@fuckclassroom/plugin-ui-sdk` v1（`createPluginUiClient`、`apiFetch`、`rpc`、`signMedia`、实时主题同步、内存持票、`5/5` Node 测试 + `npm pack --dry-run` 通过）。
  - [desktop_migration.py](../fuckclassroom/desktop_migration.py)：`0.2.0 → 0.3.0` 幂等无损数据迁移与 SHA-256 校验/备份/回滚引擎。
  - [scripts/desktop_benchmark.py](../scripts/desktop_benchmark.py)：整棵进程树性能压测脚本（支持无头 Sidecar 与桌面进程树模式，自动对照 `docs/phase0-baseline.md` 计算偏差与门禁）。
- **端到端后端集成验证**：
  - [tests/test_desktop_e2e_backend.py](../tests/test_desktop_e2e_backend.py) 等 **19 套桌面/插件后端测试共 173/173 全部通过**，`apps/desktop` 生产构建通过。

---

## 三、下一步待办（前端 UI、插件前端切片与发布验收）

- [ ] **前端宿主集成（Antigravity 主导 UI 设计与实现）**：
  - 在 `apps/desktop/src/` 接入多插件子 WebView 挂载视图（对接 `plugin_views.rs` 与 `desktop_plugin_ui.py`）、L1 声明式微插槽渲染、动态侧边栏导航、原生弹出菜单（`show_native_popup_menu`）、应用内 Ed25519 更新提示与 `sidecar_restart_required` 重启横幅；
  - 审查并精修现有 Phase 2 Vue 核心界面视觉与交互细节。
- [ ] **公共设计系统底座 `@fuckclassroom/ui-kit`**：
  - 建设 `packages/ui-kit`（基于 `tokens.css` 的公共组件与样式变量），与 `@fuckclassroom/plugin-ui-sdk`、`@fuckclassroom/contracts` 统一 tarball / Git tag 跨仓分发。
- [ ] **业务插件独立 Vue UI 切片迁移（按拓扑顺序）**：
  1. `classroom`（课程列表、HLS + PPT 联动播放、下载文件管理）—— 首个独立发版验证切片；
  2. `processing` + `transcription` + `ocr` + `ai_summary`（提取、ASR 模型管理、Markdown 结果阅读器与 L1 微插槽）；
  3. `attendance`（课堂派账号/短信登录、直播二维码扫描）；
  4. `course_selection` + `lab_selection`（选课中心、全校开课虚拟表、定时选课与实验课候补）；
  - 全量验收完成后下线旧 `templates/` 与 `static/`。
- [ ] **Phase 5 实机与性能收官验收**：
  - 干净 Windows x64 VM 实机安装验收（NSIS 离线安装、二次复用、进程强杀零残留）；
  - 使用 `scripts/desktop_benchmark.py --mode desktop` 实机跑满整棵进程树（Tauri + WebView2 + Sidecar）性能对比并按需调优；
  - 配置正式 Ed25519 更新公钥/端点并验证真实签名更新闭环。

---

## 四、跨设备快速同步与开发命令

完整细节见 [`docs/desktop-development.md`](desktop-development.md)，换设备后常用命令速查：

```powershell
# 1. 拉取最新进度
git fetch origin
git checkout tauri-migration
git pull

# 2. 同步前端与 Rust 依赖
corepack pnpm install --frozen-lockfile
cargo fetch --manifest-path Cargo.toml

# 3. 启动桌面端开发模式
corepack pnpm --dir apps/desktop run tauri dev

# 4. 运行全部桌面与插件后端核心测试套件（173 Python + 31 Rust + 5 SDK）
$desktopTests = @(
  'tests.test_desktop_e2e_backend',
  'tests.test_desktop_media',
  'tests.test_desktop_plugin_ui',
  'tests.test_desktop_runtime',
  'tests.test_desktop_core_api',
  'tests.test_protocol_schemas',
  'tests.test_dependency_conflict_defense',
  'tests.test_playwright_system_browser',
  'tests.test_registry_compat_matrix',
  'tests.test_plugin_installer_strategy',
  'tests.test_classroom_desktop_api',
  'tests.test_pipeline_desktop_api',
  'tests.test_attendance_desktop_api',
  'tests.test_selection_desktop_api',
  'tests.test_desktop_migration',
  'tests.test_desktop_benchmark',
  'tests.test_desktop_bundle_scripts',
  'tests.test_desktop_sidecar_proto',
  'tests.test_phase0_baseline'
)
.\.venv\Scripts\python.exe -B -m unittest @desktopTests -v
cargo test --offline --manifest-path apps/desktop/src-tauri/Cargo.toml
corepack pnpm --dir packages/contracts run build
corepack pnpm --dir packages/plugin-ui-sdk run test
corepack pnpm --dir apps/desktop run build
```

---

## 五、里程碑日志（Milestone Log）

| 日期 | Commit | 变更摘要 |
| :--- | :--- | :--- |
| 2026-12-01 | `250d9a2` | 切出 `tauri-migration` 分支并提交 ADR v1.1 |
| 2026-12-01 | `8df78e3` | 完成 Phase 0 `0.2.0` 基线脚本、Tauri 2 双原型与新版中文 AppShell |
| 2026-12-01 | `314831f` | 补充子 WebView 浮层 `hide/show` 联动与 IPC 诊断明细，锁定 Phase 0 ADR 容器裁决 |
| 2026-12-02 | `fb84d14` | 完成 Phase 1 干净打包/托管运行时与 Phase 2 核心 UI、API、Schema、Contracts 及 Desktop CI |
| 2026-12-02 | `bf9a6ab` | 落地 Phase 3 多插件子 WebView LRU 容器（`plugin_views.rs`）与后端插件 UI 托管服务（`desktop_plugin_ui.py`） |
| 2026-12-02 | `7aca9e9` | 新增跨设备实时进度文档 `docs/tauri-migration-progress.md` |
| 2026-12-02 | *(本提交)* | 完成 Phase 3/4/5 后端全栈能力（B1–B6）：原生弹出菜单与 Ed25519 更新器后端、HMAC Range 媒体流与 L1 RPC、联合依赖冲突防线与 Playwright 系统浏览器、Registry 双向矩阵、全部 8 个业务插件 JSON API v1、`@fuckclassroom/plugin-ui-sdk` v1、无损迁移引擎、整棵进程树压测脚本及 E2E 验证（173 Python + 31 Rust + 5 SDK 全通过） |
