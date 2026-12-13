# CLI 使用说明

在项目目录打开 PowerShell。可以使用 `fc.exe`，也可以直接用 Python 运行相同的子命令。

```powershell
.\.venv\Scripts\python.exe cli.py info
.\.venv\Scripts\python.exe -m fuckclassroom info
```

CLI 只使用 Python 标准库和现有的 `requirements/core.txt` 依赖，完整复用 Headless Runtime、`data/` 里的配置和凭据，以及已经安装的插件。插件功能仍需要启用对应插件并装好其运行依赖。

## 原生可执行文件 `fc.exe`（Windows 推荐）

安装 Rust 工具链后，在项目目录运行以下命令，生成 `output/cli/fc.exe`。

```powershell
.\.venv\Scripts\python.exe scripts/build_cli_exe.py
$env:Path = "$(Resolve-Path .\output\cli);$env:Path"
Set-Alias fc fc.exe -Option AllScope -Force
fc --launcher-info
```

`output\cli` 要放在 `PATH` 前面，以优先找到项目的 `fc.exe`。`Set-Alias` 将当前 PowerShell 的 `fc` 从 `Format-Custom` 改为指向 `fc.exe`。要在以后打开的终端中也能使用 `fc`，可将这两行写入 `$PROFILE`，并把 `Resolve-Path` 中的相对路径换成 `output\cli` 的绝对路径。

`fc.exe` 按以下顺序查找 Python 运行时：`FC_PYTHON` 指定的解释器 → 桌面便携运行时 → 项目的 `.venv` → `PATH` 上的 Python。`fc --launcher-info` 以 JSON 输出启动器的运行时发现结果，便于排查解释器选错或找不到的问题。

## 交互终端快捷功能

- 直接运行 `fc` 打开中文欢迎面板，查看常用命令。
- 运行 `fc shell` 或 `fc repl` 进入交互控制台。直接输入 `health`、`c courses` 等子命令，连续执行时复用同一运行时连接。输入 `exit` 退出。
- 首次使用时运行 `fc setup`，按提示检查账号与插件。脚本可用 `fc setup --non-interactive --json` 获取配置检查结果。

| 短别名 | 完整命令组 |
| --- | --- |
| `c` | `classroom` |
| `p` | `processing` |
| `s` | `selection` |
| `l` | `lab` |
| `a` | `attendance` |
| `t` | `tasks` |

### Tab 自动补全

在对应的交互终端执行下面的命令即可加载补全。要在每次启动时加载，可将命令加入 PowerShell 的 `$PROFILE`、Bash 的 `~/.bashrc` 或 Zsh 的 `~/.zshrc`。

PowerShell

```powershell
Invoke-Expression (fc completion powershell --format text | Out-String)
```

Bash 和 Zsh 自带名为 `fc` 的历史命令。下面的第一行在当前会话中禁用该内置命令，让 `fc` 从 `PATH` 启动。

Bash

```bash
enable -n fc
source <(fc completion bash --format text)
```

Zsh

```zsh
disable fc
autoload -Uz compinit
compinit
source <(fc completion zsh --format text)
```

### 配色与任务进度

交互终端默认显示文本和配色，等待任务时可显示动态进度条。命令加 `--no-color` 或将环境变量 `NO_COLOR` 设为 `1` 可禁用配色。`stdout` 接入管道或重定向时，自动模式改为输出一个无 ANSI 控制符的 JSON 对象，动态进度条关闭，日志和进度事件走 `stderr`。

## 执行模式

| 模式 | 行为 |
| --- | --- |
| `--mode auto`（默认） | 从 `<data_dir>/cli_daemon.json` 发现守护进程，健康检查通过就复用，否则使用 Embedded。显式指定 `--plugins` 时直接使用 Embedded。 |
| `--mode embedded` | 在本次命令的进程内运行，无需监听端口。适合一次性查询或等任务完成后退出。 |
| `--mode daemon` | 连接同一数据目录下已经启动的 CLI Daemon。连接不上时报错，适合要求共享同一会话的连续调用。 |

先用 `daemon start` 启动后台进程，再运行需要持续执行的 `selection auto`、`lab waitlist`，或支持 `--no-wait` 的任务命令。CAS 的 `auth challenge` 和课堂派短信登录也要在同一守护进程内完成各步骤。用 `daemon status` 查看状态，用 `daemon stop` 停止进程。

停止前，CLI 会向本地服务核对 PID 和会话 ID。验证通过后，CLI 通过带令牌的本地接口请求正常退出，并等待进程结束。若提示 `daemon_identity_mismatch`，请先用相同的 `--data-dir` 执行 `daemon status --json`，核对实际运行的实例。CLI 不会终止身份无法核实的进程。旧版服务若没有停止接口，仅对已核实的工作进程发送退出信号。

连接另一个已运行的本机服务时，将其会话令牌注入 `FC_SESSION_TOKEN`，并显式指定地址。把 `8766` 换成实际端口。

```powershell
.\.venv\Scripts\python.exe cli.py --server http://127.0.0.1:8766 --token-env FC_SESSION_TOKEN info
```

## AI Agent 调用

### 发现命令

一次读取全部命令或指定命令组的 Schema。已激活虚拟环境时可直接运行 `python`。

```powershell
python cli.py schema --json
python cli.py schema classroom --json
```

Schema 列出命令路径、参数类型、默认值、插件依赖和是否支持等待任务。缺少专用子命令时，可以用 `api <METHOD> <PATH>` 调用 Runtime HTTP 接口，或用 `rpc <method>` 调用插件的 RPC 方法。请求数据分别用 `--body` 和 `--params` 传入。可先用 `api GET /api/v1/health` 检查连通性。

### 输出与退出码

当 `stdout` 被管道或重定向捕获时，自动输出模式会写入一个 JSON 对象（JSON Envelope），日志和进度走 `stderr`。交互终端默认显示文本。脚本可显式加 `--json` 和 `--non-interactive`，并分别捕获两个输出流。读取原文时使用 `--raw`。显式选择 `--format jsonl` 并开启 `--stream` 时，任务进度和日志事件也会逐行写入 `stdout`。

成功示例（省略部分健康状态字段）

```json
{
  "ok": true,
  "command": "health",
  "data": {"ok": true},
  "meta": {"mode": "embedded"}
}
```

失败示例

```json
{
  "ok": false,
  "command": "processing outputs",
  "error": {
    "code": "output_not_found",
    "message": "课次产物不存在：combined.md",
    "exit_code": 4,
    "hint": "该课次暂无产物，请先执行 `processing extract`"
  },
  "meta": {"mode": "embedded"}
}
```

脚本先检查进程退出码，再读取 `data` 或 `error`。错误可带 `hint`、`http_status` 和 `details`。使用 `--no-wait` 时，退出码 `0` 仅表示这次调用成功，后台任务的结果可用 `tasks get <task_id>` 或 `tasks wait <task_id>` 查询。

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功 |
| `1` | 未预期的运行错误或本地 I/O 错误 |
| `2` | CLI 参数、JSON 数据或请求参数无效 |
| `3` | 需要认证、凭据无效或会话过期 |
| `4` | 目标资源、任务、文件或接口不存在 |
| `5` | 状态冲突、锁被占用、插件未启用或前置条件未满足 |
| `6` | 上游平台、插件 Registry、AI 服务或网络出错 |
| `7` | 等待的后台任务失败或被取消 |
| `8` | 操作、任务等待或守护进程启动超时 |
| `130` | 用户通过 `SIGINT` 中断 |

### 凭据和确认

需要密码的命令优先使用 `--password-env <环境变量名>` 或 `--password-stdin`，避免密码出现在命令行参数和历史记录里。`cli_daemon.json` 含有会话令牌，应按凭据保管。要求确认的破坏性操作需要显式加 `--yes`，例如删除已下载的录播文件、本地语音模型或定时选课任务。

## 命令速查

下表省略入口和通用选项。用 `schema --json` 查看参数，或者用 `<命令> --help` 查看单条命令的用法。

| 核心命令 | 用途 |
| --- | --- |
| `health`、`info`、`reload` | 检查健康状态、查看运行时信息、重新加载运行时 |
| `schema [命令组] --json` | 一次读取命令和参数定义 |
| `daemon start`、`daemon status`、`daemon stop`、`daemon run` | 后台启动、查看、停止，或前台运行守护进程 |
| `tasks list/get/wait/cancel` | 列出任务、查看单个任务、等待结果或取消任务。`get`、`wait`、`cancel` 需要任务 ID |
| `plugins list/enable/disable/remove/deps-install`、`plugins registry list/prefs/install` | 管理已安装插件和依赖，查询 Registry、保存仓库偏好或安装插件。`remove` 需要 `--yes` |
| `settings get`、`settings set --values-json <JSON>` | 读取或修改运行时设置。`--values-json` 接收 JSON 对象、`@文件路径` 或 `-`（标准输入），全局 `--json` 控制输出格式 |
| `accounts status`、`accounts set-credentials`、`accounts clear-credentials --yes` | 查看账号状态、保存或清除统一认证凭据 |
| `auth challenge status/send/verify/cancel` | 查看当前 CAS 短信挑战，发送、验证或取消挑战 |
| `migration status/plan/run/rollback` | 查看迁移状态、生成计划、执行迁移或回滚。`plan` 和 `run` 需要 `--source <旧数据目录>`，`rollback` 需要 `--yes` |
| `api <METHOD> <PATH>`、`rpc <method>` | 直接调用 HTTP 接口或 RPC 方法 |

| 插件命令组 | 子命令与用途 |
| --- | --- |
| `classroom` | `overview`、`terms`、`courses`、`course`、`live` 查询录播和直播。`download` 下载资源，`downloads list`、`downloads delete` 管理下载，`login`、`verify`、`logout` 管理会话 |
| `processing` | `extract` 提取课次转写和课件文本，`outputs` 查看产物。用 `processing outputs <course_id> <lesson_id> --file combined.md --raw` 直接读取合并稿 |
| `ai` | `status` 查看配置，`summarize` 生成总结，`summary` 读取已有总结 |
| `ocr` | `status` 查看状态，`clear-cache` 清理结果缓存 |
| `asr` | `status` 查看转写服务和模型，`download` 下载模型，`delete` 删除模型 |
| `selection` | `overview`、`login`、`verify`、`logout` 管理会话。`refresh`、`info`、`counts` 查询选课数据，`select`、`drop` 提交选退课，`catalog`、`catalog-refresh` 查询或刷新全校目录。`auto list/add/start/stop/delete` 管理定时队列，`hy2 status/check` 检查代理 |
| `lab` | `status`、`login` 管理会话，`courses`、`subjects`、`slots` 查询实验课和时段，`select`、`drop` 选退课，`waitlist list/add/cancel` 管理候补 |
| `attendance` | `status`、`qr-status` 查看考勤和扫描器状态。`ketangpai login/verify/logout` 管理课堂派会话，`ketangpai sms-start/sms-captcha/sms-send/sms-verify` 完成短信登录。`attendance ketangpai sms-start --mobile <手机号> --save-captcha <图片路径>` 启动会话并保存图形验证码 |

斜杠连接的子命令表示任选其一，例如 `selection auto list`。

## 常见工作流

以下示例在项目目录运行。先设置 Python 路径。

```powershell
$py = '.\.venv\Scripts\python.exe'
```

### 读取某节录播课的转写和 PPT 合并稿

从 `courses` 结果取得课程 ID，再从 `course` 结果选出课次 ID。按需启用本地转写和 OCR 插件。`extract` 默认等任务完成，最后一条命令把 `combined.md` 的正文写到 `stdout`。

```powershell
& $py cli.py classroom courses --json
$courseId = Read-Host '课程 ID'
& $py cli.py classroom course $courseId --json
$lessonId = Read-Host '课次 ID'
& $py cli.py processing extract $courseId $lessonId --ocr --json
& $py cli.py processing outputs $courseId $lessonId --file combined.md --raw
```

### 查询全校开课并加入定时选课队列

启用 `course_selection` 插件并登录本科教务后，从 `catalog` 结果取课程的 `lesson_id`，从 `overview` 确认可用的选课批次。传入 `--batch` 后，`auto add` 从全校目录取课入队。用 `auto list` 确认任务和调度器状态，并保持守护进程运行。

```powershell
& $py cli.py daemon start
& $py cli.py --mode daemon selection catalog --q '数据结构' --json
& $py cli.py --mode daemon selection overview --json
$lessonId = Read-Host '目录中的 lesson_id'
$batchKey = Read-Host '选课批次 key'
& $py cli.py --mode daemon selection auto add $lessonId --batch $batchKey --json
& $py cli.py --mode daemon selection auto list --json
```

### 完成 CAS 短信验证

以录播登录为例，先通过 `accounts set-credentials --username <学号> --password-env <环境变量名>` 保存统一认证凭据。在守护进程内发起登录并取得 `task_id`。等 `auth challenge status` 返回 `data.challenge.id` 后，用同一个 ID 发送短信并提交验证码。最后等待原登录任务结束，确认登录结果。

```powershell
& $py cli.py daemon start
& $py cli.py --mode daemon classroom login --no-wait --json
& $py cli.py --mode daemon auth challenge status --json
$challengeId = Read-Host 'challenge.id'
& $py cli.py --mode daemon auth challenge send $challengeId --json
$smsCode = Read-Host '收到的短信验证码'
& $py cli.py --mode daemon auth challenge verify $challengeId --code $smsCode --json
$taskId = Read-Host '登录任务的 task_id'
& $py cli.py --mode daemon tasks wait $taskId --json
```
