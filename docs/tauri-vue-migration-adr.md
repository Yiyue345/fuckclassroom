# FuckClassroom Tauri 2 + Vue 3 桌面端迁移架构决策记录（ADR v1.1）

- **状态**：Phase 0 ✅ / Phase 1 ✅（Windows x64 离线 NSIS 安装包构建与无系统 Python / Job Object 零僵尸验收通过） / Phase 2 🚧（后端 16 个 `/api/v1/*` 接口、协议 Schema v1、`@fuckclassroom/contracts` 与 Vue 3 `core_ui` 全套页面均已落地，待抽离 `@fuckclassroom/ui-kit` 与实机验收） / Phase 3 🚧（Rust 多插件子 WebView LRU 缓存管理器 `plugin_views.rs` 与 Python 插件 UI 托管/Scoped Token 服务 `desktop_plugin_ui.py` 已落地并通过 17 项 Rust 单测与 8 项 Python 单测）
- **目标版本**：`0.3.0`（桌面端正式版）、`0.4.0+`（按收益推进架构收敛）
- **开发分支**：`tauri-migration`（基于 `main` 切出，不破坏 `main` 与既有 `plugin-management`）
- **优先支持平台**：Windows x64（随后扩展 macOS / Linux）
- **配套文档**：[phase0-baseline.md](phase0-baseline.md) · [desktop-development.md](desktop-development.md) · [schemas/README.md](../schemas/README.md)

---

## 一、背景与重构原则

FuckClassroom 已从单机本地 Web 工具演进为支持独立仓库分发、签名校验、进程隔离与可热重载的插件化应用（主仓仅内置 `core_ui`，业务插件通过 Registry 分发至 `data/plugins/<plugin_id>/`）。现有 **FastAPI + Jinja2 SSR + 原生 JS** 架构在跨页面状态同步、任务实时反馈、复杂媒体/虚拟表格交互与桌面安装体验上维护成本持续上升。

本次迁移以**降低长期维护成本、改善安装与使用体验**为第一目标，严格遵守四条原则：

1. **不破坏既有插件独立分发与独立更新能力**：官方插件与第三方插件统一通过独立 UI 协议构建与发布，不把业务页面重新硬编码回主程序。
2. **不为使用 Rust 而重写成熟 Python 业务**：保留 OCR、ASR（faster-whisper）、AI 总结、教务/WebVPN/课堂派协议与既有 `unittest` 测试体系。
3. **单一数据所有者**：任何阶段绝不让 Rust 与 Python 同时写同一份插件目录、配置文件或任务状态；演进必须按模块整块交接。
4. **先验证高风险假设，再大规模开发**：在 Phase 0 / Phase 1 提前实测容器隔离、媒体播放、性能基线与无系统 Python 的干净 Windows 安装包。

---

## 二、总体架构与分层职责

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│                        Tauri 2 Desktop Application                          │
├─────────────────────────────────────────────────────────────────────────────┤
│  [1. 表现层: Vue 3 + TypeScript + Vite + pnpm + Pinia + Vue Router]          │
│   ├── 通用 AppShell (侧边栏 / 顶栏 / 主题 Tokens / 全局弹窗 / 托盘状态)        │
│   ├── 内置核心视图 (插件市场与管理 / 任务中心 / 通用设置 / 账户入口)            │
│   ├── L1 声明式渲染引擎 (表单 / 账户卡片 / 工具栏微插槽按钮与徽章)              │
│   └── L2 插件隔离页面容器 (按需创建 + 有界 LRU 缓存 + 主题同步)                │
│          │                                           │                      │
│          │ Tauri IPC (invoke / Event / Channel)      │ 控制面: 本地 HTTP     │
│          │ (窗口 / 托盘 / 实时事件 / 通知 / 插件桥接)  │ 数据面: 流式媒体/Range│
│          ▼                                           ▼                      │
├───────────────────────────────────────┬─────────────────────────────────────┤
│  [2. 桌面宿主层: Tauri 2 Rust Core]    │ [3. 业务与插件运行时: Python Sidecar]│
│   ├── Sidecar 守护与进程树绑定         │  ├── Headless FastAPI (JSON + 媒体) │
│   │   (Job Object / PR_SET_PDEATHSIG) │  ├── 0.3.0 保留 ReloadableApp 热重载 │
│   ├── Internal Host Bridge (本机反向口)│  ├── PluginManager & RegistryClient │
│   ├── Rust Event Hub (缓冲/限流/快照)  │  ├── ProcessPluginHost & RPC Engine │
│   │   → Event / Channel / Notification│  ├── TaskManager (跨代共享任务管理)  │
│   ├── 系统托盘 / 单实例 / 原生文件对话  │  ├── 独立业务插件 (data/plugins/*)   │
│   └── Tauri Ed25519 应用更新器         │  └── 本地推理 & Playwright 自动化    │
└───────────────────────────────────────┴─────────────────────────────────────┘
```

### 各阶段所有权边界

| 模块 | 0.3.0 唯一所有者 | 0.4.0+ 演进方向（按实际收益评估） |
| :--- | :--- | :--- |
| 桌面窗口、托盘、单实例、更新器 | Rust (Tauri Core) | Rust (Tauri Core) |
| 实时事件聚合与系统通知 | Rust Event Hub（Python 上报） | Rust Event Hub |
| 插件发现、安装、更新与 Registry | Python (`PluginManager` / `RegistryClient`) | 仅在维护收益明确时整块移交 Rust |
| 插件进程生命周期与依赖环境 | Python（联合约束 `uv` 共享环境） | 进程化插件独立 venv + 局部独立重启 |
| 业务执行、教务会话、本地 AI 推理 | Python Sidecar / 插件 Worker | Python 插件 Worker |
| 数据存储 | 沿用现有 JSON 与文件缓存 | 按需为任务历史/索引引入 SQLite (WAL) |

---

## 三、核心架构决策记录（ADR）

### ADR-01：保留原 Python 包路径与既有测试体系

- **决策**：不将根目录 `fuckclassroom/` 重命名为 `backend/`；保留既有 `python -m unittest discover` 测试框架与 CI 校验流程；过渡期保留 `templates/` 与 `static/`，待全部业务迁移并验收后再统一下线。
- **双写规避**：在保留旧 Jinja 路由与新增 `/api/v1/*` 并行期间，将路由层中的业务查询与数据组装抽离为纯 Service 方法返回结构化数据；旧路由渲染模板，新路由直接 JSON 序列化，避免维护两套业务逻辑。

### ADR-02：统一独立插件 UI 体系（`Plugin UI API v1`）

- **决策**：官方插件与第三方插件遵循**同一套** `Plugin UI API v1`，主程序不内置业务模块页面，仅按 UI 复杂度分为两级：
  1. **Level 1（声明式纯数据 UI & 微插槽）**：
     - 覆盖导航树、设置表单、账户面板、状态徽章，以及 `classroom.lesson.actions`、`processing.output.actions` 等**工具栏微插槽按钮**。
     - 插件仅在 Manifest/Bootstrap 中声明纯 JSON 元数据（如 `{ id, label, icon, rpc_method, confirm }`），由主前端统一原生渲染并代为调用后端接口，**严禁为单个按钮启动隔离容器**。
  2. **Level 2（独立打包的隔离插件页面）**：
     - 覆盖课堂播放器、课次结果阅读器、选课/实验课中心等复杂视图。
     - 插件使用独立构建流程产出静态前端文件，随插件 ZIP 包自包含发布（**运行时零外部 CDN 依赖**）。
- **跨仓库 SDK 分发**：
  - 规划三个独立版本包：`@fuckclassroom/ui-kit`（基于 `tokens.css` 的公共组件库，与 `Plugin UI API` 版本解耦）、`@fuckclassroom/plugin-ui-sdk`（生命周期、RPC、事件与主题同步桥接）、`@fuckclassroom/contracts`（TypeScript 协议类型）。
  - 初期通过固定版本 Git tag / Release tarball 分发，后续按需发布至 npm / GitHub Packages。
  - 协议内置 `Host → Plugin` 主题同步消息（同步 `data-theme` 与动态 CSS 变量）。
- **隔离容器选型（Phase 0 实测已定型：Tauri 2 独立子 WebView）**：
  - 明确区分**故障隔离（独立进程）**、**依赖隔离（独立 venv）**与**权限沙箱（OS 级隔离）**；Ed25519 签名仅证明来源与完整性，不代表代码安全。
  - **Phase 0 Windows WebView2 实测结果**：
    1. **跨源沙箱 `iframe`（一票否决淘汰）**：即使配置 `sandbox="allow-scripts"` 与 `Origin: null`，Tauri 仍向其注入 `__TAURI_INTERNALS__`，且高权限 `privileged_host_probe` 未返回明确拒绝（2s 无响应）；结合 Tauri 官方对 Linux/Android 下无法区分同窗 `iframe` IPC 的限制，正式淘汰。
    2. **Tauri 2 独立子 WebView（6/6 实质安全项全通过，正式选定）**：虽同样存在框架默认注入的空壳 `__TAURI_INTERNALS__`，但因持有独立 WebView Label（`plugin-sandbox-*`）与零 Capabilities，调用高权限 Command 被 Tauri 明确拒绝（`not allowed on window "main", webview "plugin-sandbox-*"`），全部 6 项实质边界（高权限 IPC 拒绝、宿主 DOM/密钥隔离、宿主/跨插件 API `403`、本插件正常调用与后台任务）均通过。
  - **Windows HWND 浮层遮挡的系统性 UI 规范**：
    - **模态弹窗（全局验证码、确认框）与侧边抽屉**：由 `AppShell` 维护 `overlayDepth`，浮层打开时调用 `child_webview.hide()` 临时隐藏绘制（**不销毁页面状态、不刷新、不中断任务**），关闭时 `show()` 毫秒级恢复；
    - **下拉菜单与右键菜单**：优先采用 **Tauri 原生系统弹出菜单（`popup_menu`）**（处于 OS 菜单层，天然浮于一切 WebView2 HWND 之上，无需隐藏子 WebView）；
    - **全局 Toast 通知**：锚定在顶栏/侧边栏固定区域，永不与主内容区子 WebView 重叠。
- **多插件页面资源回收**：
  - 采用**按需创建 + 有界 LRU 缓存**（默认上限 2 个，正在播放媒体等活跃页面可标记保留），避免多页面导致内存膨胀。
  - **严格解耦前后端生命周期**：销毁插件 UI 容器绝不终止其 Python 后台任务（如语音转写、定时选课）。

### ADR-03：Sidecar 启动握手、进程树绑定与分级鉴权

- **随机端口与启动握手**：
  - 由 Python Sidecar 自行绑定 `127.0.0.1:0` 成功后，通过受信任的启动握手将实际监听端口回报给 Tauri Rust Core，消除“先探测端口再绑定”的竞争窗口。
  - 结合 Windows Job Object / Linux `PR_SET_PDEATHSIG` 绑定子进程树，主程序异常退出时自动回收所有 Python 子进程与 Worker，杜绝僵尸进程。
- **分级鉴权体系（后端/宿主强制实施，不靠前端隐藏按钮）**：
  - **可信 AppShell**：使用**会话级 Bearer Token**（每次 Sidecar 启动时由宿主生成 256-bit 高熵随机数并注入，在本次 Sidecar 生命周期内复用，重启失效；前端仅放内存，绝不写入 `localStorage` 或磁盘），配合严格 Origin 白名单。
  - **插件隔离页（零宿主 Token 持有）**：禁止向插件页面下发主窗口会话 Token。插件页面访问后端须二选一：
    - **方案 A（推荐）**：通过 `@fuckclassroom/plugin-ui-sdk` 经宿主桥接转发，由宿主按插件声明的 `route_prefix` 与 `rpc_permissions` 校验后代发；
    - **方案 B**：由 Sidecar 为每个已启用插件签发服务端强制校验的 **Scoped Token**，中间件严格限制仅可访问 `/api/v1/plugins/<plugin_id>/*`。

### ADR-04：控制面与数据面分离、Internal Host Bridge 与事件协议

- **Internal Host Bridge（反向通信管道）**：
  - Rust Core 启动仅本机可见的内部桥接端口（本地随机端口 HTTP/Socket + 独立 `host_bridge_token`，**绝不复用 `stdout`**，防止 `faster-whisper`/`onnxruntime` 等 C/C++ 扩展打印的脏日志破坏帧协议）。
  - Python Sidecar 主动向 Rust Bridge 推送事件与反向宿主调用，彻底脱离 FastAPI `ReloadableApplication` 的 `active_requests` 计数，从根源消除 [reloadable.py](file:///d:/fuckclassroom/fuckclassroom/web/reloadable.py#L213) 中 `old.drained.wait(timeout=60)` 的热重载排空死锁。
- **Rust Event Hub 与事件协议**：
  - Rust Event Hub 负责有限缓冲、高频进度合并/节流、断线重连快照恢复与三类出口分发：
    - 低频状态变化（插件重载、认证拦截、任务终态）→ Tauri `Event`；
    - 高频有序流（任务进度、连续日志）→ 由前端通过 Command 显式注册的 Tauri `Channel`；
    - 窗口隐藏/托盘态下的关键提醒（抢课成功、识别到签到码）→ `tauri-plugin-notification`。
  - 事件统一结构：
    ```json
    {
      "schema_version": 1,
      "session_id": "sidecar-instance-uuid",
      "sequence": 1024,
      "source": "task_manager",
      "runtime_generation": 3,
      "type": "task.progress",
      "task_id": "task-001",
      "timestamp": "2026-12-01T10:00:00Z",
      "payload": { "progress": 65 }
    }
    ```
  - 说明：`session_id` 区分 Sidecar 重启；`source` 区分共享 `TaskManager` 与插件 Runtime（避免因 `runtime_generation` 变化误丢跨代存活的任务事件）；任务终态持久化于后端，前端启动或重连时主动拉取状态快照。
- **控制面与数据面分离（媒体传输）**：
  - **控制面**：常规 JSON API 由可信 AppShell 直连 `http://127.0.0.1:<port>/api/v1/*`（携带内存会话 Bearer Token），避免多一层 Rust 转发拷贝与调试障碍。
  - **数据面（放弃自定义协议代理流媒体）**：
    - 远程 HLS 直播/回放：`hls.js` 通过 `xhrSetup` 携带鉴权头，经 Sidecar 本地 HTTP 流式透传（原生完美支持 `HTTP 206 Range` 拖动与取消）；
    - 原生 `<video>` / `<audio>` / `<img>` / 下载链接：由 Sidecar 签发**限定路径、限定用途、短时效且支持多次 Range 请求的 HMAC 播放会话 Token**（不使用单次即废 URL）；
    - 本地已下载文件：使用配置了 `assetProtocol.scope` 的 Tauri `convertFileSrc`（或本地 HTTP Range 端点，明确不保证零拷贝，严禁 Base64 经 IPC 传输大文件）。

### ADR-05：多协议独立版本化与 Registry 双向兼容

拆分不同维度的协议版本，互不绑架：

| 协议 | 职责 | 版本规划 |
| :--- | :--- | :--- |
| **Registry Schema** | 插件索引、发布记录与签名验证 | 依兼容测试决定维持 v1 扩展或升级 |
| **Plugin API** | 后端插件运行与服务容器契约 | v1 过渡，破坏性变更时升 v2 |
| **Plugin RPC API** | 独立进程插件与宿主 RPC 通信 | 独立版本化（当前 v1） |
| **Plugin UI API** | 声明式 UI + 隔离页面与主题协议 | 新建 v1 |
| **Desktop API** | Vue AppShell 与 Sidecar 业务通信 | 新建 v1 |
| **Event Protocol** | 实时任务、日志与状态通知事件 | 新建 v1 |

- **Registry 兼容性要求**：已知 Registry 仓库的 `validate-registry.ts` 与 `verify-package.ts` 硬编码校验 `api_version === 1` 且存在 `additionalProperties: false` 与不可变 Release 检查。升级前须建立双向兼容性矩阵测试：
  - `0.2.0` 旧客户端：正常安装旧 Web 插件，安全跳过/不可安装仅支持桌面端的新插件；
  - `0.3.0` 新客户端：正常安装新 Desktop 插件，对旧 Web-only 插件给出明确不兼容提示或仅无头运行服务；
  - 同一插件允许在 Registry 中并存多个 API 版本的 Release，不破坏历史版本不可变身份。

### ADR-06：Python 运行时分发与依赖治理

- **打包方案**：采用 **瘦桌面安装包 + 内嵌 `python-build-standalone` + `uv`**，**严禁使用 PyInstaller**（冻结 `sys.modules` 会破坏动态插件与依赖安装且包体膨胀）。
- **应用数据目录规划**：
  ```text
  AppData/FuckClassroom/
  ├── runtime/python/          # 托管基础 Python 解释器
  ├── environments/
  │   └── core/                # 0.3.0 共享核心 venv (0.4.0+ 进程化插件按需增设独立 venv)
  ├── plugins/                 # 已安装插件
  ├── models/                  # ASR / OCR 模型
  ├── cache/uv/                # uv 下载与包缓存 (兼容各平台 hardlink / CoW / copy)
  ├── logs/
  └── data/                    # 配置、会话、下载与输出
  ```
- **改造 `manager.py` 依赖安装与冲突防线**：
  - 将 [manager.py](file:///d:/fuckclassroom/fuckclassroom/plugins/manager.py#L673-L719) 中硬编码的 `[sys.executable, "-m", "pip", "install", ...]` 抽象为包安装器策略：桌面端走 `uv pip install --python <sys.executable>`，开发态回退 `pip`（避免 `uv venv` 默认无 `pip` 报错）。
  - **联合约束解析**：绝不对共享环境逐插件盲跑 `uv sync`（会删除其他插件包）；安装/升级插件依赖时统一收集宿主与全部已安装插件约束，存在冲突则拒绝安装并保持旧环境完整；涉及已加载原生 C 扩展/DLL 升级时提示用户重启 Sidecar。
  - **Playwright `post_install` 预检**：优先复用系统已装 Edge/Chrome（`channel="msedge"` / `"chrome"`），提供可配置浏览器选择与按需下载 Chromium 回退；`post_install` 增加系统浏览器检测，避免本机已有浏览器时强行下载 200MB+ Chromium。

### ADR-07：暂缓项与独立模块归属

- **`hy2_proxy` 与 `wxscan_py`**：首期均不合并进 Tauri 主二进制。`hy2_serve` 保留在 `course_selection` 插件的独立 Runner 与发布链路中；`wxscan_py` 保留在 `attendance` 插件侧。避免破坏插件独立发版与引入额外 MPL-2.0 二进制分发义务。
- **Playwright 认证**：不以 Tauri `WebviewWindow` 强行替代现有 Playwright 登录/自动化引擎，完整保留 `webvpn_storage.py` 跨进程文件锁、完整 `storage_state` 与选课 DOM 提取能力。
- **SQLite 与 `keyring`**：不混入 `0.3.0` 主线迁移（避免同时更换底层存储与凭据加密放大排错面），推迟至 `0.4.0+` 并提供旧 JSON / DPAPI 凭据自动迁移与回滚路径。

### ADR-08：签名、应用更新与分支策略

- **0.3.0 必选更新安全门禁**：接入 `tauri-plugin-updater` 与免费的 **Tauri Ed25519 更新签名**；更新策略采用**后台静默下载，空闲时或用户确认后安装重启**（严禁在数小时语音转写或定时抢课中途自动强杀重启）。
- **0.3.0 非阻塞可选项**：Windows Authenticode 代码签名（待获取合适证书或通过 SignPath OSS 后接入；未签名前保留 Smart App Control 文档说明）。

---

## 四、Monorepo 目录规划

```text
fuckclassroom/
├── Cargo.toml                        # 根 Cargo Workspace
├── apps/
│   └── desktop/                      # Tauri 2 + Vue 3 桌面壳 (仅通用 AppShell，不含业务插件页)
│       ├── src/                      # layouts / views(core_ui) / stores / router / bridge / plugin-host
│       ├── src-tauri/                # commands / sidecar / host_bridge / event_hub / tray / security
│       ├── package.json
│       └── vite.config.ts
├── packages/
│   ├── ui-kit/                       # @fuckclassroom/ui-kit (基于 tokens.css)
│   ├── plugin-ui-sdk/                # @fuckclassroom/plugin-ui-sdk
│   └── contracts/                    # @fuckclassroom/contracts
├── schemas/                          # desktop / events / plugin / plugin-ui 协议定义 (经 Phase 0 验证后冻结)
├── fuckclassroom/                    # 保留原 Python 包路径不变
├── rust_module/                      # 保留不变 (Hy2 暂不内联)
├── templates/ & static/              # 过渡期保留，Phase 4 完成后统一下线
├── tests/                            # 保留 python -m unittest discover
├── docs/
└── main.py
```

---

## 五、分阶段纵向切片路线图（Roadmap）

| 阶段 | 状态 | 核心交付 | 必须通过的验收门禁 |
| :--- | :--- | :--- | :--- |
| **Phase 0**<br>技术原型与基线 | ✅ 已完成 | 切出 `tauri-migration` 分支；记录 `0.2.0` 整棵进程树性能基线；搭建 **Hello Plugin 最小垂直闭环**（独立构建 Python + Vue → 隔离加载 → 权限校验 → Event 进度 → 更新重载）与 **HLS + Range 播放原型**。 | 1. 输出 `0.2.0` 性能基线数据（[phase0-baseline.md](phase0-baseline.md)）；<br>2. 通过**安全 + 弹窗遮挡双重一票否决实测**并拍板 Tauri 2 独立子 WebView；<br>3. 跑通 Hello Plugin 与 HLS Range 原型。 |
| **Phase 1**<br>最小桌面闭环与干净打包 | ✅ 已完成 | 落地真实 Headless FastAPI Sidecar 启动握手、Job Object 进程树回收、会话 Bearer Token、Internal Host Bridge、Rust Event Hub（80ms 合并节流 + Channel + 原生通知）、系统托盘与单实例；改造 `manager.py` 支持 `uv pip install`；内嵌 `python-build-standalone` + `uv` + `core.txt` 离线 wheelhouse 产出 `40.18 MiB` NSIS 安装包。 | **在零系统 Python `PATH` 的隔离 Windows x64 环境下离线引导核心 venv 并启动成功**；主进程 `TerminateProcess` 强杀后无残留 Python 僵尸进程（`verify_clean_windows_bundle.py` 5/5 通过；`windows_job_cleanup` 子孙进程集成测试通过）。 |
| **Phase 2**<br>通用壳层与 `core_ui` | 🚧 待联调收尾 | 后端 16 个 `/api/v1/*` 接口（`desktop_api.py` + `core_ui/services.py` 共享抽离）、`schemas/` v1 与 `@fuckclassroom/contracts` 已落地；Vue 3 `AppShell`、Pinia（`runtime`/`tasks`/`plugins`/`settings`/`accounts`）、插件与市场、任务中心、Level 1 声明式设置、统一账户与认证挑战/确认弹窗已完成并通过构建；待抽离 `@fuckclassroom/ui-kit` 并完成实机联调。 | 桌面端内完成“发现 → 安装 → 启停/更新插件 → 热重载 → 前端刷新”闭环，且热重载无排空死锁。 |
| **Phase 3**<br>插件 UI 体系与首个业务切片 | 🚧 底座推进中 | 已预建 `schemas/` v1、`@fuckclassroom/contracts`，并落地 Rust 多插件 Level 2 子 WebView LRU 缓存管理器（`plugin_views.rs`：默认上限 2、`keep_alive` 保活、全局浮层同步与 URL 隔离）及 Python 插件 UI 托管/Scoped Token/Level 1 扩展发现服务（`desktop_plugin_ui.py`）；待完成前端插件宿主挂载、`@fuckclassroom/*` 跨仓分发、Registry 双向兼容性矩阵改造与 **`classroom`** 首个独立插件迁移发布。 | `classroom` 独立发布与更新 Vue UI，无需重新编译 Tauri 主程序；微插槽纯数据按钮与主题同步跑通。 |
| **Phase 4**<br>全量业务插件迁移 | ⏳ 待启动 | 按依赖拓扑依次迁移 `processing + transcription + ocr + ai_summary` → `attendance` → `course_selection + lab_selection`；上线共享环境联合依赖冲突检测、WebView/容器 LRU 缓存、Playwright 系统浏览器优先与 `post_install` 预检。 | 全核心业务脱离 Jinja 运行，既有 `unittest` 全部通过；下线旧 `templates/` 与 `static/`。 |
| **Phase 5**<br>`0.3.0` 正式发布 | ⏳ 待启动 | 接入 Tauri Ed25519 更新器（后台下载、用户确认安装）、旧数据/配置无损迁移验证、整棵进程树性能与稳定性验收、打包发布 `0.3.0`。 | 满足下节 **`0.3.0` 发布验收门禁**（允许必要的 Runtime 重载，不强制单插件独立重启）。 |
| **Phase 6**<br>`0.4.0+` 按需收敛 | ⏳ 待启动 | 按实际运维收益推进：进程化插件独立 venv、单插件局部独立重启、按需引入 SQLite / `keyring` / Rust 托管插件管理、恢复插件集功能；扩展 macOS / Linux。 | 满足 `0.4.0+` 收敛目标（不以语言迁移本身为目标）。 |

---

## 六、性能与版本验收门禁

### 1. 版本能力边界（解耦 `0.3.0` 与 `0.4.0+`）

| 验收项目 | `0.3.0` | `0.4.0+` |
| :--- | :--- | :--- |
| 更新插件不重启桌面窗口 | **必须** | **必须** |
| 不丢失已完成任务结果 | **必须** | **必须** |
| 插件更新期间运行中任务 | 安全等待、延续或明确提示 | 无关插件任务继续无中断运行 |
| 插件更新失败自动回滚恢复 | **必须** | **必须** |
| 单插件独立重启 / 淘汰 `ReloadableApplication` | 不强制 | 按需收敛目标 |
| Tauri Ed25519 更新签名 | **必须** | **必须** |
| Windows Authenticode 签名 | 可选（不阻塞发版） | 视证书条件接入 |

### 2. 性能与体验基线目标（相对 `0.2.0` 同机同负载实测对比）

> 内存统计**必须覆盖整个应用进程树**（Tauri 主进程 + WebView + Python Sidecar + 全部子 Worker），禁止只统计主壳层。

| 指标 | 验收目标（待 Phase 0 基线校准） |
| :--- | :--- |
| 空闲内存占用（整棵进程树） | 较 `0.2.0` 降低约 25%（不因多插件页面倒退） |
| 冷启动至可交互耗时 | 较 `0.2.0` 降低约 30% |
| 常规页面切换耗时 | 较 `0.2.0` 降低约 50%，本地交互 P95 ≤ 100ms |
| 空闲 CPU 占用 | 稳态接近 0% |
| 任务进度刷新延迟 | 端到端 ≤ 500ms；切页或最小化到托盘不丢失任务 |
| 模型与页面加载 | 按需加载，启动时不预加载 ASR/OCR 模型；插件页按需创建并受 LRU 上限约束 |
| 媒体播放 | 流式透传支持 Range 拖动，无 IPC 整段视频内存复制 |
| 安装与迁移体验 | 干净 Windows 无需手动安装 Python/Rust/Node.js；完整保留旧配置、下载、模型与兼容插件 |
