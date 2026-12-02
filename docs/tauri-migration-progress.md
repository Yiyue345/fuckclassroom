# FuckClassroom Tauri 2 + Vue 3 迁移进度跟踪

> 本文档为跨设备协作与会话交接的**单一进度真相源（Living Progress Tracker）**。每次推进阶段性成果或提交代码后同步更新。
> 相关文档：
> - 架构决策与约束：[`docs/tauri-vue-migration-adr.md`](tauri-vue-migration-adr.md)
> - 开发、测试与打包指南：[`docs/desktop-development.md`](desktop-development.md)
> - 协议 Schema 规范：[`schemas/README.md`](../schemas/README.md)
> - `0.2.0` 性能基线：[`docs/phase0-baseline.md`](phase0-baseline.md)

- **当前开发分支**：`tauri-migration`（远端：`origin/tauri-migration`）
- **当前阶段**：**Phase 0–4 全栈开发（Rust Core、Python 生产 Sidecar、8 个业务插件后端 API + 独立 Vue 3 UI、`@fuckclassroom/ui-kit`、`@fuckclassroom/plugin-ui-sdk` v1、AppShell 多插件宿主、Ed25519 更新器、数据迁移与 CI）已全部落地并通过 641 Python / 31 Rust / 10 JS-TS 端到端全绿验收**；剩余项为 **Phase 5 真机验收、旧 `templates/` & `static/` 统一下线与 `0.3.0` 正式发版**
- **最近更新时间**：`2026-12-02`
- **协作分工约定**：
  - **架构约束、方向把控、全部前端/UI 设计与实现、代码审查与验收**：Antigravity 主导
  - **Python 后端运行时、Rust 基础设施、打包脚本、性能优化与全仓测试**：结合 Codex CLI（`gpt-6.2-sol high` / `xhigh`）并行实现与质检

---

## 一、总阶段进度总览

| 阶段 | 目标 | 状态 | 关键里程碑 / 对应提交 |
| :--- | :--- | :--- | :--- |
| **Phase 0** | 技术原型、双一票否决实测与 `0.2.0` 基线 | ✅ 已完成 | 实测淘汰沙箱 `iframe`，正式拍板 **Tauri 2 独立子 WebView**；归档基线与中文实验台（`250d9a2`、`8df78e3`、`314831f`） |
| **Phase 1** | 最小桌面闭环 + 干净 Windows 打包验证 | ✅ 已完成 | 生产级 Sidecar、托盘/单实例/Job Object 清理测试、托管运行时离线引导、`uv` 安装策略、NSIS 打包与干净环境验收脚本、Desktop CI（`fb84d14`） |
| **Phase 2** | 通用宿主界面（`core_ui`）与协议冻结 | ✅ 已完成 | Vue 3 完整 AppShell（概览/插件市场/任务中心/声明式设置/账户/验证码弹窗）、三套 v1 JSON Schema 与 `@fuckclassroom/contracts`（`fb84d14`） |
| **Phase 3** | 独立插件 UI 体系与首个业务切片（`classroom`） | ✅ 已完成 | Rust 多插件子 WebView LRU 容器 + 原生弹出菜单 + HMAC Range 媒体流 + 插件 UI Host/L1 RPC + `@fuckclassroom/ui-kit` + `@fuckclassroom/plugin-ui-sdk` v1 + AppShell 多插件宿主视图 + Registry 双向矩阵 + `classroom` 独立 Vue UI 与发布打包闭环 |
| **Phase 4** | 全量业务插件迁移 + 共享依赖冲突防线 | ✅ 开发完成，待下线旧模板 | 全部 8 个业务插件后端 API/RPC + 标准 `plugin.json` + 独立零 CDN Vue 3 UI 均已落地，并通过一键打包与真实 Sidecar 端到端加载验证；联合依赖冲突防线与 Playwright 系统浏览器优先已上线；待实机桌面联调确认后统一下线旧 `templates/` 与 `static/` |
| **Phase 5** | `0.3.0` 正式发布验收 | 🚧 工程就绪，待真机验收 | Rust Ed25519 更新器前后端（后台下载 + 任务门禁确认安装）与 `latest.json` 生成器、`0.2.0 → 0.3.0` 无损迁移前后端、Sidecar 冷启动/内存优化（冷启动 `-28.7%` 至 `521ms`、空闲工作集 `63.2 MiB`、空闲 CPU `0.00%`）及全仓 CI 已落地；待真机桌面交互验收、干净 Windows VM 复核与正式 Ed25519 密钥发版 |
| **Phase 6** | `0.4.0+` 按收益架构收敛 | ⏳ 规划中 | 进程化插件独立 venv、局部重启、按需引入 SQLite / `keyring` / 插件集 |

---

## 二、已完成交付清单

### Phase 0–2（`250d9a2`、`8df78e3`、`314831f`、`fb84d14`）
- 冻结 [docs/tauri-vue-migration-adr.md](tauri-vue-migration-adr.md)（v1.1）与 [docs/phase0-baseline.md](phase0-baseline.md)。
- 落地生产级 Headless Sidecar、Rust 托管运行时离线引导、Windows Job Object 进程树回收、NSIS 离线打包与干净环境验收脚本、v1 JSON Schema 与 `@fuckclassroom/contracts`、Vue 3 核心 AppShell。

### Phase 3–5 后端全栈与性能里程碑（`bf9a6ab`、`0c301da` + 本轮 C1–C5）
- **Rust Core 原生底座（`31/31` Rust 测试通过，0 警告）**：
  - [plugin_views.rs](../apps/desktop/src-tauri/src/plugin_views.rs)、[popup_menu.rs](../apps/desktop/src-tauri/src/popup_menu.rs)（`show_native_popup_menu`）、[updater.rs](../apps/desktop/src-tauri/src/updater.rs)（Ed25519 后台下载 + 任务门禁安装）、[commands.rs](../apps/desktop/src-tauri/src/commands.rs)（`close_all_plugin_webviews`、`open_external_url` 等）。
- **媒体数据面、插件 UI Host 与 8 业务插件后端 API**：
  - [desktop_media.py](../fuckclassroom/desktop_media.py)、[desktop_plugin_ui.py](../fuckclassroom/desktop_plugin_ui.py)、[desktop_runtime.py](../fuckclassroom/desktop_runtime.py)、[desktop_api.py](../fuckclassroom/desktop_api.py)（含 `/api/v1/migration/{status,plan,run,rollback}`）。
  - 全部 8 个业务插件抽离纯 Service + `/api/v1/plugins/<id>/*`（共 81 条 JSON API v1 路由 + 4 条媒体/文件路由 + 14 个 L1 RPC）及标准 `plugin.json`。
- **依赖治理、Playwright、Registry 矩阵与全仓测试清零**：
  - [dependency_resolver.py](../fuckclassroom/plugins/dependency_resolver.py)、[browser_launcher.py](../fuckclassroom/auth/browser_launcher.py)、[registry_client.py](../fuckclassroom/plugins/registry_client.py)。
  - 修复 5 项既有 Windows 测试根因（[hy2_prebuilt.py](../fuckclassroom/course_selection/hy2_prebuilt.py) CRLF 指纹一致、[webvpn_storage.py](../fuckclassroom/auth/webvpn_storage.py) Windows 字节锁与跨进程合并、[test_plugin_runtime.py](../tests/test_plugin_runtime.py) 临时隔离），全仓 `unittest discover -s tests` 达成 **641/641 通过、0 失败、0 错误**（1 项跨仓 ZIP 条件跳过）。
- **打包工具链、审计器、性能优化与 CI**：
  - [scripts/build_plugin_release.py](../scripts/build_plugin_release.py) & [scripts/build_all_plugins.py](../scripts/build_all_plugins.py)（8 插件零 CDN 确定性 ZIP + SHA-256 + Registry 发布片段一键打包）。
  - [scripts/generate_updater_manifest.py](../scripts/generate_updater_manifest.py)（Tauri v2 `latest.json` 生成与多平台合并）与 [.github/workflows/desktop-ci.yml](../.github/workflows/desktop-ci.yml) 全量升级。
  - [scripts/audit_legacy_web_surface.py](../scripts/audit_legacy_web_surface.py)（9/9 必需插件后端就绪验证）与 [scripts/desktop_benchmark.py](../scripts/desktop_benchmark.py)。
  - **C4 Sidecar 性能优化**：延迟导入与清单单次扫描使冷启动缩短 **28.7%**（`734.7 ms → 521.2 ms`，低于 `0.2.0` 基线 `650.32 ms`）、空闲工作集降至 **`63.21 MiB`**（低于基线 `68.01 MiB`）、空闲 CPU **`0.00%`**；Python 版本号对齐 `0.3.0-alpha.1`。

### Phase 3–5 前端全栈交付（本轮 F1–F6）
- **公共设计系统 `@fuckclassroom/ui-kit`**：[packages/ui-kit/](../packages/ui-kit/)（基于 `tokens.css` 的 19 项深浅色 Token 与 12 个无外部依赖桌面组件，含支持 5,200 门课虚拟滚动的 `FcDataTable`，`5/5` Node + SSR + `npm pack` 测试通过）。
- **生产版 `@fuckclassroom/plugin-ui-sdk` v1**：[packages/plugin-ui-sdk/](../packages/plugin-ui-sdk/)（`createPluginUiClient`、`apiFetch`、`rpc`、`signMedia`、实时主题同步、`5/5` Node 测试通过）。
- **桌面 AppShell Phase 3 & Phase 5 完整集成**：[apps/desktop/src/](../apps/desktop/src/)
  - 多插件子 WebView 宿主（[PluginHostView.vue](../apps/desktop/src/views/PluginHostView.vue) + [stores/pluginHost.ts](../apps/desktop/src/stores/pluginHost.ts)）、动态业务插件导航、切页自动隐藏防 WebView2 HWND 穿透、L1 [MicroSlotBar.vue](../apps/desktop/src/components/MicroSlotBar.vue)、原生弹出菜单「快捷操作」、Ed25519 更新器（[UpdaterBanner.vue](../apps/desktop/src/components/UpdaterBanner.vue) + [stores/updater.ts](../apps/desktop/src/stores/updater.ts)）、`sidecar_restart_required` 横幅、`ui_support` 徽章及 `0.2.0 → 0.3.0` [MigrationCard.vue](../apps/desktop/src/components/MigrationCard.vue)；路由懒加载使入口 JS 从 `902 kB` 降至 `298 kB`。
- **全部 8 个业务插件独立 Vue 3 UI（零外部 CDN、零 `@tauri-apps` 引用）**：
  - [plugins-ui/classroom/](../plugins-ui/classroom/)（课程与直播、HLS + 直播 PPT 联动、HMAC 本地播放、下载管理）
  - [plugins-ui/processing/](../plugins-ui/processing/)、[plugins-ui/transcription/](../plugins-ui/transcription/)、[plugins-ui/ocr/](../plugins-ui/ocr/)、[plugins-ui/ai_summary/](../plugins-ui/ai_summary/)（安全 AST Markdown 阅读器、ASR 模型管理、OCR 诊断与缓存清理、AI 总结）
  - [plugins-ui/attendance/](../plugins-ui/attendance/)、[plugins-ui/course_selection/](../plugins-ui/course_selection/)、[plugins-ui/lab_selection/](../plugins-ui/lab_selection/)（课堂派密码/3 步短信 Blob 验证码与直播 QR、本科选课虚拟表与 Hy2 状态、实验课 3 步选课与满员候补）
- **真实 8 插件端到端验收**：[tests/test_all_plugin_ui_bundles.py](../tests/test_all_plugin_ui_bundles.py) 实测打包并装入全部 8 个真实 Vue UI ZIP，验证发现 **9 导航 / 10 微插槽 / 7 设置区 / 8 页面**、29 份真实静态资产 `200 + CSP + no-store`，以及 **56 组跨插件 API 请求 100% 返回 `403`**。

---

## 三、下一步待办（Phase 5 真机验收与 `0.3.0` 正式收官）

- [ ] **桌面实机交互联调**：运行 `corepack pnpm --dir apps/desktop run tauri dev`，实机安装 `output/plugin-releases/*.zip` 验证全部 8 个插件子 WebView 切换、原生弹出菜单层级、深浅色实时同步、HLS 播放、虚拟表滚动与旧版数据迁移交互。
- [ ] **Phase 4 收尾（旧 Web 模板统一下线）**：在实机交互验收全部通过后，依据 `scripts/audit_legacy_web_surface.py` 清单移除旧 `templates/`、`static/` 与旧 Jinja2 路由依赖。
- [ ] **Phase 5 正式发版门禁**：
  - 在无系统 Python 的干净 Windows x64 VM 复核 NSIS 离线安装、二次复用与进程树回收；
  - 在真实桌面进程下运行 `scripts/desktop_benchmark.py --mode desktop` 采集 Tauri + WebView2 + Sidecar 整棵进程树性能并与基线对比；
  - 配置 GitHub Secrets（`TAURI_SIGNING_PRIVATE_KEY` + `TAURI_UPDATER_PUBLIC_KEY`）打 `v0.3.0` 标签验证真实签名更新闭环。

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

# 3. 一键构建并打包全部 8 个官方业务插件（输出至 output/plugin-releases/）
.\.venv\Scripts\python.exe -B scripts/build_all_plugins.py --version 0.3.0 --out-dir output/plugin-releases --build-ui

# 4. 启动桌面端开发模式
corepack pnpm --dir apps/desktop run tauri dev

# 5. 运行全仓验证（641 Python + 31 Rust + ui-kit/contracts/sdk/desktop）
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
cargo test --offline --manifest-path apps/desktop/src-tauri/Cargo.toml
node packages/ui-kit/scripts/build.mjs
npm --prefix packages/ui-kit run test
npm --prefix packages/contracts run build
npm --prefix packages/plugin-ui-sdk run test
corepack pnpm --dir apps/desktop run build
.\.venv\Scripts\python.exe -B scripts/audit_legacy_web_surface.py --require-backend-api-ready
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
| 2026-12-02 | `0c301da` | 完成 Phase 3–5 后端全栈（B1–B6）：原生弹出菜单与 Ed25519 更新器后端、HMAC Range 媒体流、依赖冲突防线、Playwright 系统浏览器、Registry 双向矩阵、8 插件 API、`@fuckclassroom/plugin-ui-sdk` v1、迁移引擎与压测脚本 |
| 2026-12-02 | *(本提交)* | 完成 Phase 3–5 全栈大合龙（F1–F6 + C1–C5）：`@fuckclassroom/ui-kit`、AppShell 多插件宿主/更新器/迁移 UI、全部 8 个独立零 CDN 插件 Vue 3 UI、8 插件 `plugin.json` 与一键打包器、迁移 HTTP API、`latest.json` 生成器与 CI 升级、Sidecar 冷启动 `-28.7%` 性能优化、5 项历史 Windows 测试清零与全仓 641 Python / 31 Rust / 8 插件真实包 E2E 全绿验收 |
