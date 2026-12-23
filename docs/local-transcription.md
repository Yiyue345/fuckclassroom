# 本地课堂语音转写

课程平台的“转写”导出可能为空、过短，或者只包含课程元信息。FuckClassroom 在存在课堂录像时会优先使用本地 `faster-whisper`，平台转写只在本地 ASR 失败时作为兜底。录像尚未发布时无法发起提取，发布后刷新课次即可选择。旧的空白转写和占位文件不会计为已转写。

## 实现方式

- 使用 `faster-whisper`。
- 默认模型：`small`。
- 默认设备：CPU。
- 默认计算精度：CPU 使用 `int8`，CUDA 可使用 `float16`。
- 默认语言：中文（`zh`）。
- 默认启用 VAD 和 batched transcription。
- 默认 ASR CPU 线程数：4。
- 默认 ASR worker 数：2。
- 默认最多同时运行 2 个本地 ASR 任务。
- 批量提取默认提前准备 2 节音频。
- 转写结果会缓存在课次输出目录的 `local_transcript.txt`，再次提取时直接复用。
- 最终可读结果会同时写入 `transcript.md`。

## 远程录像处理

程序不会把数 GB 的完整课堂录像保存到本地。

课程录播插件按请求到达顺序下载整节音频，解码为临时的 16 kHz 单声道 WAV（每小时约 115 MB）。远程媒体可能包含视频流，实际网络流量可能大于音频大小。已有本地转写缓存时跳过下载。

批量提取时，首节音频就绪后，后台按顺序预下载后续课次。设置中的「最多提前下载录播课次数」范围为 0–8，设为 0 可关闭预下载。预下载失败的课次会在转写时重试。转写与课件识别并行执行，默认各处理 2 节，可分别调整「同时转写课次数」与「同时 OCR 课次数」。环境变量 `FUCKCLASSROOM_BATCH_AUDIO_PREFETCH_COUNT` 和 `FUCKCLASSROOM_OCR_MAX_CONCURRENT_TASKS` 可覆盖预下载数量和并行 OCR 课次数。

在「任务」或「文字提取与输出」点击「暂停转写」，当前下载、下一课次预下载和语音识别会在下一个检查点等待。解码器停止读取新数据包，网络缓冲区可能短暂接收在途数据。点击「继续转写」后沿用当前音频和连接，若远端已断开则按下载重试规则处理。暂停期间可以取消任务。批量提交前打开「暂停排队」，可先排队，点击继续后才开始下载。暂停状态仅在本次后台运行期间有效。

“单课分段解码预取队列”只对直接调用引擎的旧分块模式生效。

连接超时 15 秒，单次读取超时 30 秒。连续 90 秒没有新音频或单次下载超过 30 分钟时终止解码子进程。下载失败或音频短于标注时长的 98% 时清除未完成文件，分别等待 2 秒、4 秒重试，最多尝试 3 次。全部失败后沿用平台转写兜底流程。任务正常结束、失败或取消时清理临时音频。

## 首次使用

安装项目依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

第一次进行本地转写时，faster-whisper 会下载所需模型到：

```text
data/models/faster-whisper/
```

模型下载完成后会在后续任务中复用。

## 配置

推荐直接在“设置 > 文字提取”中调整本地语音识别参数。

也可以使用环境变量覆盖：

```text
FUCKCLASSROOM_ASR_MODEL=small
FUCKCLASSROOM_ASR_DEVICE=cpu
FUCKCLASSROOM_ASR_COMPUTE_TYPE=int8
FUCKCLASSROOM_ASR_LANGUAGE=zh
FUCKCLASSROOM_ASR_CPU_THREADS=4
FUCKCLASSROOM_ASR_NUM_WORKERS=2
FUCKCLASSROOM_ASR_MAX_CONCURRENT_TASKS=2
FUCKCLASSROOM_AUDIO_PREFETCH_QUEUE_SIZE=3
FUCKCLASSROOM_ASR_BATCH_SIZE=8
FUCKCLASSROOM_ASR_USE_BATCHED=true
FUCKCLASSROOM_ASR_SIMPLIFIED_CHINESE=true
```

有可用 NVIDIA CUDA 环境时可以尝试：

```text
FUCKCLASSROOM_ASR_DEVICE=cuda
FUCKCLASSROOM_ASR_COMPUTE_TYPE=float16
```

模型也可以改成 `base`、`medium` 等 faster-whisper 支持的模型。模型越大通常准确率越高，但首次下载、显存/内存占用和推理时间也会增加。

## 平台转写兜底

如果本地 Whisper 运行失败，程序会尝试读取平台转写。

平台转写不会无条件采用。程序会去掉课程名称、教师、日期、节次等常见元信息后检查剩余正文长度；内容过短时会视为低质量结果并拒绝使用，避免把“只有标题和元数据”的文档当成有效课堂转写。
