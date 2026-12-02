# FuckClassroom Tauri 2 + Vue 3 迁移进度跟踪

> 本文档为跨设备协作与会话交接的**单一进度真相源（Living Progress Tracker）**。每次推进阶段性成果或提交代码后同步更新。
> 相关文档：
> - 架构决策与约束：[`docs/tauri-vue-migration-adr.md`](tauri-vue-migration-adr.md)
> - 开发、测试与打包指南：[`docs/desktop-development.md`](desktop-development.md)
> - 协议 Schema 规范：[`schemas/README.md`](../schemas/README.md)
> - `0.2.0` 性能基线：[`docs/phase0-baseline.md`](phase0-baseline.md)

- **当前开发分支**：`tauri-migration`（远端：`origin/tauri-migration`）
- **当前阶段**：`Phase 3` 进行中（`Phase 0`、`Phase 1`、`Phase 2` 核心能力已完成）
- **最近更新时间**：`2026-12-02`
- **协作分工约定**：
  - **架构约束、方向把控、全部前端/UI 设计与实现、代码审查与验收**：Antigravity 主导
  - **Python 后端运行时、Rust 基础设施、打包脚本与协议单测**：可按需结合 Codex CLI（`gpt-6.2-sol medium` / `high`）实现

---

## 一、总阶段进度总览

| 阶段 | 目标 | 状态 | 关键里程碑 / 对应提交 |
| :--- | :--- | :--- | :--- |
| **Phase 0** | 技术原型、双一票否决实测与 `0.2.0` 基线 | ✅ 已完成 | 实测淘汰沙箱 `iframe`，正式拍板 **Tauri 2 独立子 WebView**；归档基线与中文实验台（`250d9a2`、`8df78e3`、`314831f`） |
| **Phase 1** | 最小桌面闭环 + 干净 Windows 打包验证 | ✅ 已完成 | 生产级 Sidecar、托盘/单实例/Job Object 清理测试、托管运行时离线引导、`uv` 安装策略、NSIS 打包与干净环境验收脚本、Desktop CI（`fb84d14`） |
| **Phase 2** | 通用宿主界面（`core_ui`）与协议冻结 | ✅ 已完成 | Vue 3 完整 AppShell（概览/插件市场/任务中心/声明式设置/账户/验证码弹窗）、三套 v1 JSON Schema 与 `@fuckclassroom/contracts`（`fb84d14`） |
| **Phase 3** | 独立插件 UI 体系与首个业务切片（`classroom`） | 🚧 进行中 | 已落地多插件子 WebView LRU 容器与后端插件 UI 托管服务（`bf9a6ab`）；待接入前端插件页宿主、`@fuckclassroom/ui-kit`、Registry 兼容矩阵与 `classroom` 切片 |
| **Phase 4** | 全量业务插件迁移 + 共享依赖冲突防线 | ⏳ 待开始 | 依次迁移 `processing`/`transcription`/`ocr`/`ai_summary` → `attendance` → `course_selection`/`lab_selection`，完成后下线旧 `templates/` 与 `static/` |
| **Phase 5** | `0.3.0` 正式发布验收 | ⏳ 待开始 | Ed25519 更新器（后台下载、空闲/确认安装）、干净 VM 实机安装验收、对照 `docs/phase0-baseline.md` 整棵进程树性能对比 |
| **Phase 6** | `0.4.0+` 按收益架构收敛 | ⏳ 规划中 | 进程化插件独立 venv、局部重启、按需引入 SQLite / `keyring` / 插件集 |

---

## 二、已完成交付清单

### Phase 0（`250d9a2`、`8df78e3`、`314831f`）
- 冻结 [docs/tauri-vue-migration-adr.md](tauri-vue-migration-adr.md)（v1.1）与 [docs/phase0-baseline.md](phase0-baseline.md)（`0.2.0.dev0` 冷启动 `650.32 ms`、空闲工作集 `68.01 MiB`、空闲 CPU `0.31%`）。
- 实测锁定隔离容器为 **Tauri 2 独立子 WebView**（6/6 实质安全项全通过，高权限 IPC 被 Capabilities 明确拒绝），确定模态弹窗/抽屉用 `hide()/show()` 避让、Toast 锚定顶栏、下拉菜单用原生弹出菜单。

### Phase 1 & Phase 2（`fb84d14`）
- **Python 生产级 Headless Sidecar**：
  - [fuckclassroom/desktop_runtime.py](../fuckclassroom/desktop_runtime.py)、[fuckclassroom/desktop_api.py](../fuckclassroom/desktop_api.py)、[fuckclassroom/plugins/core_ui/services.py](../fuckclassroom/plugins/core_ui/services.py)、[fuckclassroom/plugins/installer.py](../fuckclassroom/plugins/installer.py)
  - 接入真实 `ReloadableApplication` 与共享 `TaskManager`，提供受 Bearer + Origin 保护的 `/api/v1/*` 业务与控制面接口、`uv` 安装器策略与跨代事件上报。
- **Tauri 2 Rust Core 与离线运行时引导**：
  - [apps/desktop/src-tauri/src/runtime_bootstrap.rs](../apps/desktop/src-tauri/src/runtime_bootstrap.rs)、[sidecar.rs](../apps/desktop/src-tauri/src/sidecar.rs)、[tray.rs](../apps/desktop/src-tauri/src/tray.rs)、[event_hub.rs](../apps/desktop/src-tauri/src/event_hub.rs)、[host_bridge.rs](../apps/desktop/src-tauri/src/host_bridge.rs)、[windows_job.rs](../apps/desktop/src-tauri/src/windows_job.rs)
  - 实现托管核心 venv 首次离线引导、系统托盘、单实例锁、Windows Job Object 进程树回收（含独立集成测试 [windows_job_cleanup.rs](../apps/desktop/src-tauri/tests/windows_job_cleanup.rs)）。
- **干净打包与 CI**：
  - [scripts/prepare_desktop_runtime.py](../scripts/prepare_desktop_runtime.py)、[scripts/verify_clean_windows_bundle.py](../scripts/verify_clean_windows_bundle.py)、[apps/desktop/src-tauri/tauri.bundle.conf.json](../apps/desktop/src-tauri/tauri.bundle.conf.json)、[.github/workflows/desktop-ci.yml](../.github/workflows/desktop-ci.yml)。
- **协议 Schema 与契约包**：
  - [schemas/desktop/v1/api.schema.json](../schemas/desktop/v1/api.schema.json)、[schemas/events/v1/envelope.schema.json](../schemas/events/v1/envelope.schema.json)、[schemas/plugin-ui/v1/manifest.schema.json](../schemas/plugin-ui/v1/manifest.schema.json)、[packages/contracts/](../packages/contracts/)、[tests/test_protocol_schemas.py](../tests/test_protocol_schemas.py)。
- **Vue 3 通用宿主 AppShell**：
  - [apps/desktop/src/App.vue](../apps/desktop/src/App.vue)、5 个 Pinia Store（`runtime`、`plugins`、`tasks`、`settings`、`accounts`）、核心视图（`OverviewView`、`PluginsView`、`TasksView`、`SettingsView`、`AccountsView`）与全局交互组件（`BootstrapScreen`、`AuthChallengeModal`、`ConfirmDialog`）。

### Phase 3 已完成部分（`bf9a6ab`）
- **多插件子 WebView LRU 容器**：[apps/desktop/src-tauri/src/plugin_views.rs](../apps/desktop/src-tauri/src/plugin_views.rs) + [commands.rs](../apps/desktop/src-tauri/src/commands.rs)（按需创建、有界 LRU 回收、播放媒体保留策略、浮层联动显隐）。
- **后端插件 UI 托管与 Scoped Token**：[fuckclassroom/desktop_plugin_ui.py](../fuckclassroom/desktop_plugin_ui.py) + [tests/test_desktop_plugin_ui.py](../tests/test_desktop_plugin_ui.py)。

---

## 三、当前 Phase 3 剩余待办（换设备可直接接手）

- [ ] **前端插件宿主视图集成（Antigravity 负责 UI 设计与实现）**：
  - 在 `apps/desktop/src/` 中接入多插件子 WebView 挂载视图（对接 `plugin_views.rs` 与 `desktop_plugin_ui.py`）、L1 声明式微插槽渲染与动态导航路由；
  - 审查并按需精修 Phase 2 已生成的 Vue 核心界面视觉与交互细节。
- [ ] **公共 UI Kit 与跨仓 SDK 分发**：
  - 建设 `packages/ui-kit`（`@fuckclassroom/ui-kit`，基于 `tokens.css`）并与 `@fuckclassroom/plugin-ui-sdk`、`@fuckclassroom/contracts` 统一 tarball / Git tag 跨仓分发方式。
- [ ] **Registry 双向兼容性矩阵改造**：
  - 验证 `0.2.0` 与 `0.3.0` 客户端双向安装兼容性，同步推进 Registry 仓库校验规则更新。
- [ ] **首个独立业务插件切片（`classroom`）**：
  - 完成 `classroom` 后端纯 Service 抽离 + 独立 Vue UI 构建与发布闭环（验证无需重编主程序即可独立更新插件 UI）。
- [ ] **干净 Windows VM 实机安装验收**（Phase 1 尾项复核）：
  - 在无系统 Python 的 Windows x64 VM 中按 [docs/desktop-development.md](desktop-development.md) 跑通 NSIS 离线安装、二次复用与主进程强杀清理验收。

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

# 4. 运行核心桌面测试套件
$desktopTests = @(
  'tests.test_desktop_runtime',
  'tests.test_desktop_sidecar_proto',
  'tests.test_desktop_core_api',
  'tests.test_desktop_plugin_ui',
  'tests.test_plugin_installer_strategy',
  'tests.test_desktop_bundle_scripts',
  'tests.test_protocol_schemas',
  'tests.test_phase0_baseline'
)
.\.venv\Scripts\python.exe -m unittest @desktopTests -v
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml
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
| 2026-12-02 | *(本提交)* | 新增并同步跨设备实时进度文档 `docs/tauri-migration-progress.md` |
