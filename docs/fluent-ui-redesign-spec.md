# FuckClassroom · Windows 11 Fluent 2 UI 替换实现规范（GPT 交接手册 v2）

> **视觉与交互真相源**：[`docs/prototypes/fluent-ui-prototype.html`](prototypes/fluent-ui-prototype.html)（v2，离线双击即可运行，覆盖宿主、首次引导 Onboarding、核心视图与全部 8 个业务插件）。
>
> 本文档用于直接交接给 GPT / Codex 执行前端与桌面壳替换：**只替换视觉层、文案层与窗口壳交互，不破坏后端业务、插件隔离与 19 项主题同步契约**。

---

## 一、必须遵守的产品与设计准则（最高优先级）

实施替换时，**每一处页面与组件都必须通过以下审查**，不得自行“加料”：

### 1. 视觉克制
- **禁止无意义的装饰性小字、解释性副标题与 Slogan**：页面顶部只留标题和必要操作按钮，移除原有的长副标题（例如“管理已安装插件、一键补齐依赖并浏览官方插件市场”）。
- **禁止过度卡片化与容器套容器**：同类列表项统一使用单一 `.list-group` 表面 + 极细 1px 分割线（而非每行套一个独立阴影卡片，更禁止卡片里再套卡片）。
- **颜色、阴影、渐变必须有明确理由**：
  - 阴影仅用于真正悬浮的层（窗口、Flyout、Dialog、Command Palette），页面内表面靠明度差与极细描边分层；
  - 彩色状态点/标签只表达真实语义（红=直播中、绿=在线/完成、黄=待处理/满员），不做无意义的彩虹色装饰。
- **高信息密度与清晰层级并存**：表格与列表保持紧凑对齐、等宽数字（`tabular-nums`），通过字重与透明度区分主次。

### 2. 交互与空间连续性
- **复杂度留在底层，界面尽可能简单**：二级设置项（语音模型、OCR 引擎、高级存储）用 **WinUI 3 Expander** 折叠按需展开；任务日志默认折叠，点击行展开；选课的次要筛选项折叠在「更多筛选」中。
- **动画具备空间连续性**：
  - 侧边栏选中指示条（`3px × 16px`）使用 `transform: translateY(...)` 在导航项之间平滑滑动，而不是原地闪现；
  - Tab 底边指示条使用 `transform: translateX(...)` + `width` 平滑滑动；
  - Flyout 以触发按钮方向为 `transform-origin` 展开/收起；
  - 页面前进/返回具备轻量方向性过渡（`±10px` + opacity）。
- **即时反馈与可撤销**：切换开关、选退课、复制日志、开始任务必须有立即可见的视觉状态变化；选退课等操作提供「撤销」入口；关键时刻（首次完成引导、选课成功、笔记生成完成）给予克制的正向完成反馈。
- **重视首次引导（Onboarding）**：将原纯技术进度条式的 `BootstrapScreen` 升级为平静的 **3 步首次引导**（欢迎 → 登录桂电账号 → 选择常用功能），后台运行时初始化静默完成，不向普通用户暴露 Python/venv/端口细节。

### 3. 产品文案红线（说人话，删掉 30%+ 废话）
- **一句话只表达一个意思**，禁止 PRD 腔、工程师腔、咨询报告腔。
- **禁止向普通用户暴露内部技术名词**：普通界面中严禁出现 `Sidecar`、`Runtime Gen`、`Rust Event Hub`、`Scoped Token`、`LRU`、`L1 微插槽`、`plugin-sandbox-*`、`Ed25519`、`uv`、`HTTP 206 Range`、`DPAPI`、`AST`、`child_webview.hide()` 等词；技术诊断信息全部收进「设置 → 存储与高级 → 开发者诊断入口」开关之后。
- **文案对照示例**：
  - ❌ `Sidecar · Gen 3` → ✅ 仅在有运行中任务时在顶栏显示 `2 个任务`，空闲时保持安静
  - ❌ `检测到 0.2.0 历史数据目录，支持一键无损迁移并保留回滚点` → ✅ `发现旧版课程笔记与设置，是否导入？`
  - ❌ `关闭窗口时最小化到系统托盘 · 保持后台语音转写与定时选课队列持续运行` → ✅ `关闭窗口时留在后台` / `继续运行转写和选课`
  - ❌ `验证并恢复会话` → ✅ `确认`

---

## 二、不可破坏的工程与架构约束

1. **保留 19 项标准 `THEME_TOKENS` 名称不变**：
   - 位置：[`packages/ui-kit/src/styles/tokens.css`](../packages/ui-kit/src/styles/tokens.css) 与 [`packages/plugin-ui-sdk/src/index.ts`](../packages/plugin-ui-sdk/src/index.ts)。
   - 只替换色值并新增 Fluent 2 扩展变量（`--canvas-bg`、`--surface-solid`、`--acrylic`、`--stroke-hairline`、`--stroke-bottom`、`--stroke-top-hi`），不得删除或重命名原有 19 个 Token。
2. **保留子 WebView2 浮层防穿透机制（`overlayDepth`）**：
   - `AuthChallengeModal`、`ConfirmDialog` 及新增的 `CommandPalette`（`Ctrl+K`）打开时必须递增 `overlayDepth` 触发 `child_webview.hide()`，关闭时恢复 `show()`。
   - 插件子 WebView 激活时，顶栏「更多」菜单继续优先调用 Rust 原生 `show_native_popup_menu`，避免被 HWND 遮挡。
3. **零外部 CDN 依赖**：
   - 字体严格使用 `"Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", sans-serif` 与 `"Cascadia Code", Consolas, monospace`，图标全部内联 SVG。

---

## 三、Fluent 2 标准 Token 色板（19 项）

| Token | Light | Dark |
| :--- | :--- | :--- |
| `--bg` | `#f3f3f3` | `#202020` |
| `--surface` | `rgba(255, 255, 255, 0.78)` | `rgba(255, 255, 255, 0.052)` |
| `--surface-subtle` | `rgba(255, 255, 255, 0.45)` | `rgba(255, 255, 255, 0.028)` |
| `--surface-hover` | `rgba(0, 0, 0, 0.036)` | `rgba(255, 255, 255, 0.058)` |
| `--text` | `#1a1a1a` | `#f5f5f5` |
| `--text-soft` | `#5c5c5c` | `rgba(255, 255, 255, 0.74)` |
| `--text-muted` | `#787878` | `rgba(255, 255, 255, 0.48)` |
| `--border` | `rgba(0, 0, 0, 0.064)` | `rgba(255, 255, 255, 0.072)` |
| `--border-strong` | `rgba(0, 0, 0, 0.14)` | `rgba(255, 255, 255, 0.145)` |
| `--primary` | `#005fb8` | `#60cdff` |
| `--primary-on` | `#ffffff` | `#001f2e` |
| `--primary-soft` | `rgba(0, 95, 184, 0.09)` | `rgba(96, 205, 255, 0.13)` |
| `--primary-hover` | `#00529e` | `#7ad5ff` |
| `--green` / `--green-soft` | `#0f7b0f` / `#dff6dd` | `#6ccb5f` / `rgba(108, 203, 95, 0.15)` |
| `--amber` / `--amber-soft` | `#9d5d00` / `#fff4ce` | `#fce100` / `rgba(252, 225, 0, 0.14)` |
| `--red` / `--red-soft` | `#c42b1c` / `#fde7e9` | `#ff99a4` / `rgba(255, 153, 164, 0.15)` |

---

## 四、分阶段替换清单（供 GPT 逐步执行）

### Phase A：设计 Token 与 `@fuckclassroom/ui-kit`
- 更新 [`packages/ui-kit/src/styles/tokens.css`](../packages/ui-kit/src/styles/tokens.css) 与 [`packages/plugin-ui-sdk/src/index.ts`](../packages/plugin-ui-sdk/src/index.ts)。
- 更新 [`packages/ui-kit/src/styles/components.css`](../packages/ui-kit/src/styles/components.css)：新增统一分组列表（`.fc-list-group`）与按需展开器（`FcExpander`）样式；升级 `FcButton`、`FcTabs`（滑动底边指示条）、`FcSwitch`、`FcModal`（Acrylic）、`FcBanner`、`FcDataTable`。

### Phase B：Tauri 2 Windows 11 原生壳层（Mica + 42px 一体式标题栏）
- [`apps/desktop/src-tauri/Cargo.toml`](../apps/desktop/src-tauri/Cargo.toml)：Windows 目标引入 `window-vibrancy` 应用系统 Mica，并在主题切换时同步深/浅色 Mica；不支持平台回退 `--bg`。
- [`apps/desktop/src-tauri/tauri.conf.json`](../apps/desktop/src-tauri/tauri.conf.json)：`main` 窗口启用 `decorations: false` 与 `transparent: true`。
- [`apps/desktop/src/views/PluginHostView.vue`](../apps/desktop/src/views/PluginHostView.vue) 与 [`apps/desktop/src-tauri/src/plugin_views.rs`](../apps/desktop/src-tauri/src/plugin_views.rs)：确保 `42px` 单顶栏与 `224px ↔ 52px` 侧栏折叠切换时，子 WebView 区域坐标实时同步无偏差。

### Phase C：`AppShell`、命令面板与首次引导
- 重写 [`apps/desktop/src/App.vue`](../apps/desktop/src/App.vue) 与 [`apps/desktop/src/styles/desktop.css`](../apps/desktop/src/styles/desktop.css)：单条 `42px` 自定义标题栏（含 `data-tauri-drag-region`）、滑动指示条 `NavigationView`、左上圆角 Layer-1 画布、空闲时隐藏运行状态药丸。
- 新增 `apps/desktop/src/components/CommandPalette.vue`（`Ctrl+K`，接入 `overlayDepth`）。
- 升级 [`BootstrapScreen.vue`](../apps/desktop/src/components/BootstrapScreen.vue) 为简洁的首次引导流，后台运行时静默就绪；精简 [`UpdaterBanner.vue`](../apps/desktop/src/components/UpdaterBanner.vue)、[`AuthChallengeModal.vue`](../apps/desktop/src/components/AuthChallengeModal.vue)、[`ConfirmDialog.vue`](../apps/desktop/src/components/ConfirmDialog.vue) 文案。

### Phase D：核心视图与 8 个插件 UI 对齐
- 精简重构 [`OverviewView.vue`](../apps/desktop/src/views/OverviewView.vue)、[`TasksView.vue`](../apps/desktop/src/views/TasksView.vue)（日志改为点击行展开）、[`PluginsView.vue`](../apps/desktop/src/views/PluginsView.vue)、[`AccountsView.vue`](../apps/desktop/src/views/AccountsView.vue)、[`SettingsView.vue`](../apps/desktop/src/views/SettingsView.vue)（二级配置收纳进 Expander，默认隐藏开发者诊断）。
- 统一清理全部 8 个 `plugins-ui/*` 中的工程术语、多余副标题与嵌套卡片，重新构建并跑通端到端验收。

---

## 五、验收命令

```powershell
corepack pnpm --filter @fuckclassroom/ui-kit run test
corepack pnpm --filter @fuckclassroom/plugin-ui-sdk run test
corepack pnpm --dir apps/desktop run typecheck
corepack pnpm --dir apps/desktop run build
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
.\.venv\Scripts\python.exe -B scripts/build_all_plugins.py --version 0.3.0 --out-dir output/plugin-releases --build-ui
```
