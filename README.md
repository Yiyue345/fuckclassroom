# FuckClassroom

面向桂林电子科技大学（GUET）课程录播、本科教务选课与实验选课场景的本地桌面学业助手。
基于 **Tauri 2 + Vue 3 (Windows 11 Fluent 2)** 与 **Python 插件化 Sidecar** 构建，账号凭据和会话保存在本机。语音转写与默认 OCR 在本地运行。启用视觉 AI 或 AI 总结后，会向配置的服务发送课件图片或课次文本。

> [!NOTE]
> 本项目包含大量 AI 辅助开发（Vibe coding）代码，且依赖学校平台接口，无法保证长期稳定运行。请合理使用，遵守学校网络与平台使用规范。

---

## 核心功能

主程序仅内置核心宿主与设置/账户/任务/插件管理，所有业务能力均以**独立官方插件**提供，可按需启用与热重载：

| 插件 | 功能说明 |
| --- | --- |
| **课程录播与文件管理** (`classroom`) | 学期课程浏览、直播/录播回放、实时与完整 PPT 阅读、本地文件管理（支持右键在资源管理器定位） |
| **课次文字提取** (`processing`) | 批量选择课次提取文字；**转写与 PPT OCR 双管线并行**，支持可配置预下载缓冲与已有产物自动复用 |
| **本地语音转写** (`transcription`) | 基于 `faster-whisper` 离线转写课堂录像，支持 GPU/CPU 与 VAD，默认推荐 `large-v3`（GPU）或 `small`（CPU） |
| **课件文字识别** (`ocr`) | PPT 文本框提取 + 本地 RapidOCR（常驻引擎池加速）/ Tesseract / 视觉 AI 识别与结果缓存 |
| **AI 课程总结** (`ai_summary`) | 自动或一键将转写与 PPT 内容整理为结构化笔记，支持直接浏览本地已提取课次，兼容 OpenAI 接口 |
| **课程签到** (`attendance`) | 监听直播课件中的畅课与课堂派二维码并按用户自身登录态完成签到 |
| **本科选课** (`course_selection`) | 选课中心、全校开课多维筛选、满课人数监测与定时选课/候补队列 |
| **实验选课** (`lab_selection`) | 实验课按整组时间与教师组合筛选、选退课与候补任务 |

---

## 普通用户使用指南

### 1. 安装与启动（Windows x64 推荐）

1. 前往 GitHub Releases 下载最新版本的 `FuckClassroom-*-setup.exe` 安装包并运行。
2. 安装向导中可勾选需要的官方插件（默认全选，依赖关系会自动联动勾选）。
3. 首次启动会自动使用安装包内置的离线运行时初始化环境，**无需手动安装 Python 或 Rust**。
4. 如需以纯本地网页方式运行（不安装桌面客户端），也可参考下方开发者指南中的 `python main.py` 方式启动。

### 2. 首次配置与登录

1. 首次打开时可选择跟随系统、浅色或深色主题，设置关闭窗口后是否留在后台。这两项即时生效。
2. 输入统一桂电账号和密码。启用课程录播后，点击「保存并登录」会在本机加密保存凭据并发起录播登录。未启用时只保存凭据。也可以选择「稍后设置」。
3. 选择要排在侧栏前面的功能。已启用课次处理时，还可设置提取文字后是否自动打开结果。常用功能的选择不会安装或停用插件。
4. 以后可从右上角 **更多 → 快速设置** 重新打开。应用启动时会尝试恢复已有登录状态，进度可在任务页查看。

### 3. 常用功能上手

#### 课程录播与文件管理
- 在 **课程录播** 页面选择学期即可查看课程列表；点击课程进入详情页可播放录播/直播并同步浏览 PPT。
- 切换到 **文件管理** 可查看所有已下载课件与生成的文本文件；**右键文件** 可直接在 Windows 文件资源管理器中定位，方便复制或分享。

#### 批量提取文字（语音转写 + PPT OCR）
- 进入 **课次文字提取**，勾选多个未处理的课次（已完整提取的课次默认跳过）即可一键启动批量任务。
- 批量任务会自动执行**并行流水线**：
  - 语音转写（GPU/CPU）与 PPT OCR（CPU）并行推进，互不阻塞；
  - 单路顺序提前下载后续课次音频（默认预下载 2 节，可在 **设置 → 课次处理** 中调整 `0–8`）；
  - 若课次本地已存在有效的转写或 OCR 结果，会自动复用并只补跑缺失阶段。
- **转写模型建议**：
  - 有独立 NVIDIA 显卡（CUDA）：推荐在 **语音转写** 中选用 **`large-v3`**（准确度最高）。
  - 仅使用 CPU：推荐 **`small`** + `int8` 量化，速度与准确度较均衡。
  - 模型首次使用时会自动下载至 `data/models/faster-whisper/`。

#### AI 课程总结
1. 在 **设置 → AI 服务** 中填写兼容 OpenAI Chat Completions 的接口地址、模型名称和 API Key。
2. 你可以直接通过以下任意入口生成或查看总结：
   - 打开侧边栏 **AI 课程总结**，在默认的 **本地课次** 列表中筛选已有转写或 PPT 文本的课次，一键点击「生成总结」或「查看总结」；
   - 在 **课程录播** 详情页、**文件管理** 右键菜单或 **课次文字提取** 列表行直接点击 **AI 总结** 跳转；
   - 开启「文字提取完成后自动生成 AI 总结」后，批量提取结束即自动生成 `summary.md`。

#### 本科选课与实验选课
- **本科选课**：选择当前选课批次后可按培养方案/全校开课查询教学班；支持直接选退课（含 3 秒防误触撤销窗口）或加入定时选课/满课候补队列。
- **实验选课**：按学校实验课实际分组逻辑，以整组时间/教师方案为单位筛选并提交选退课或候补。
- **校外访问（Hy2）**：校内可直接访问；校外如无法直连教务，可在 **设置 → 教务访问** 中启用 Hy2（默认使用预编译组件，详见 [docs/hy2.md](docs/hy2.md)）。

### 4. 快捷键与日常技巧

- `Ctrl + K`：打开全局命令搜索，快速跳转页面、课程、任务与本地笔记。
- 顶部右侧图标可切换浅色 / 深色主题；侧栏底部可查看后台任务与服务状态。
- 所有本地输出默认位于数据目录的 `outputs/`（`transcript.md`、`ppt_ocr.md`、`combined.md`、`summary.md`），原始下载位于 `downloads/`。

---

## 开发者本地部署与构建

### 环境要求（Windows x64）

- **Python** 3.12+（最低 3.10）
- **Node.js** 22+（启用 Corepack / `pnpm@10.28.2`）
- **Rust** stable MSVC+ Visual Studio C++ Build Tools + Windows SDK
- **Edge WebView2 Runtime**（Windows 11 默认内置）

### 1. 克隆与安装依赖

```powershell
git clone https://github.com/Yiyue345/fuckclassroom.git
cd fuckclassroom

# Python 核心环境（如需运行全部插件，可改用 requirements/all.txt）
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/core.txt

# 如需本地开发全部插件（含 OCR / 转写 / Playwright）
.\.venv\Scripts\python.exe -m pip install -r requirements/all.txt
.\.venv\Scripts\python.exe -m playwright install chromium

# 前端工作区依赖（pnpm workspace）
corepack install --global pnpm@10.28.2
corepack pnpm install --frozen-lockfile
corepack pnpm --filter @fuckclassroom/plugin-ui-sdk run build
```

### 2. 启动桌面端开发模式

```powershell
corepack pnpm --dir apps/desktop run tauri dev
```

- 源码模式默认复用仓库内的 `.venv`，开发数据写入仓库根目录的 `data/`（可通过环境变量 `FC_DATA_DIR`、`FC_PYTHON_EXE` 覆盖）。
- 仅在开发模式下，标题栏右侧会显示数据源切换入口，可一键拉起仓库内置的 Rust 模拟教务后端 `apps/mock-academic-server`（默认端口 `18765`），用于无选课窗口期间的本科选课、实验选课与候补全链路联调；正式构建（`tauri build`）会通过编译期门禁自动移除所有开发源入口与接口。
- 若仅需运行纯后端/旧 Web 入口，也可直接执行：
  ```powershell
  .\.venv\Scripts\python.exe main.py
  ```

### 3. 构建全部 8 个官方插件包

修改 `packages/ui-kit/`、`plugins-ui/` 或 `fuckclassroom/plugins/` 后，使用统一构建脚本重新打包全部插件 ZIP 与索引清单：

```powershell
.\.venv\Scripts\python.exe -B scripts/build_all_plugins.py --version 0.3.0 --out-dir output/plugin-releases --build-ui
```

构建产物位于 `output/plugin-releases/`（含 `manifest-index.json`、各插件 ZIP 与校验和）。

### 4. 运行测试套件

```powershell
# Python 单元测试与桌面 API / 插件包端到端测试
.\.venv\Scripts\python.exe -m pip install httpx
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v

# Rust 宿主与工作区测试
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml

# 前端包与桌面应用类型检查、单测与构建
corepack pnpm --filter @fuckclassroom/contracts run build
corepack pnpm --filter @fuckclassroom/ui-kit run test
corepack pnpm --filter @fuckclassroom/plugin-ui-sdk run test
corepack pnpm --dir apps/desktop run build
node --experimental-strip-types --test apps/desktop/test/searchRanker.test.ts
node --test plugins-ui/classroom/tests/*.test.mjs
```

### 5. 构建 Windows x64 正式安装包（NSIS）

需要本机已安装 `uv` 并在 `PATH` 中可用：

```powershell
python -B scripts/prepare_desktop_runtime.py
python -B scripts/stage_desktop_plugins.py
corepack pnpm --dir apps/desktop exec tauri build --config src-tauri/tauri.bundle.conf.json
python -B scripts/verify_clean_windows_bundle.py
```

生成的安装包位于 `target/release/bundle/nsis/`。完整打包、签名与发布流程见 [docs/desktop-development.md](docs/desktop-development.md)。

### 6. 命令行模式（CLI / 自动化调用）

项目提供面向终端与 AI Agent 的 CLI（管道调用自动输出 JSON）：

```powershell
.\.venv\Scripts\python.exe cli.py schema --json

# 可选：构建原生启动器 fc.exe
.\.venv\Scripts\python.exe scripts/build_cli_exe.py
```

详细命令与示例见 [docs/cli.md](docs/cli.md)。

---

## 仓库目录结构

```text
fuckclassroom/
├── apps/
│   ├── desktop/                 # Tauri 2 + Vue 3 桌面宿主（src/ 前端 + src-tauri/ Rust 宿主）
│   └── mock-academic-server/    # 仅开发期使用的 Rust 模拟教务后端
├── packages/
│   ├── contracts/               # Event v1 / Desktop API v1 / Plugin UI v1 契约类型
│   ├── ui-kit/                  # Fluent 2 共享 Vue 组件库（@fuckclassroom/ui-kit）
│   └── plugin-ui-sdk/           # 插件前端通信 SDK（@fuckclassroom/plugin-ui-sdk）
├── plugins-ui/                  # 8 个官方插件的独立 Vue 前端源码
├── fuckclassroom/               # Python Sidecar 核心、运行时与官方插件后端源码
├── rust_module/                 # 原生 Rust 扩展模块（如 Hy2 代理）
├── scripts/                     # 插件构建、运行时打包、安装验收与基准脚本
├── tests/                       # 单元测试与端到端集成测试
└── docs/                        # 架构设计、开发指南、插件 API 与 UI 规范
```

---

## 更多文档

- [桌面端开发、测试与打包指南](docs/desktop-development.md)
- [插件体系架构](docs/plugins.md) · [插件开发接口](docs/plugin-api.md) · [插件发布说明](docs/plugin-publishing.md)
- [UI 设计系统](docs/ui-system.md) · [CLI 使用说明](docs/cli.md)
- [本地语音转写说明](docs/local-transcription.md) · [实验选课说明](docs/lab-selection.md) · [Hy2 代理说明](docs/hy2.md)
