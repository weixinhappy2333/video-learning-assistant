# 培训录屏复查演示

演示素材为 51 秒 MP4，画面记录实际工作台上的导入、查词和提问操作，讲解由 Windows 中文语音合成，视频只有画面和音轨。 [training-review.mp4](../demo/training-review.mp4)

## 启动

在项目目录运行。前六行是首次安装和下载，已有缓存时可以直接设置环境变量并启动。默认 `QA_WORKFLOW=tool`，此处启用 LangGraph，离线摘录仍可用。

```powershell
.\setup.ps1
.\.venv\Scripts\python.exe -m pip install -r requirements-asr.txt
.\.venv\Scripts\python.exe -B transcription.py
.\.venv\Scripts\python.exe -m pip install -r requirements-semantic.txt -r requirements-graph.txt
.\.venv\Scripts\python.exe -B semantic_retrieval.py
.\.venv\Scripts\python.exe -B -m pip check
$env:SUBTITLE_RETRIEVAL = 'hybrid'
$env:QA_WORKFLOW = 'graph'
.\start.ps1 -Port 8004
```

打开 <http://127.0.0.1:8004/docs>。已有同一文件的结果时会复用。如果需要现场看到首次转写，可启动时给 `RECORDING_DATA` 指定一个新的目录，例如 `Join-Path $PWD '.local-data\demo-new'`。服务端从原视频本地转写，运行时可脱离网络。

## 上传和复查

1. 在「字幕搜索」的「本地录屏」上传 `training-review.mp4`。页面显示任务编号，自动查询状态。本轮实际转写得到 8 条原始字幕和 4 段问答上下文。
2. 搜索「截止日期」。点击「跳到 00:17.62」，在「原录屏」播放，能听到「在字幕搜索框里输入截止日期，然后点击搜索」。这条 ASR 字幕范围为 `00:17.620–00:22.800`。
3. 点击「带到学习问答」后选择「离线检索」，把「最多返回」设为 1，发送「解释这段」。展示 `segment-2` 的整段引文和 `00:17.620–00:31.240`。点击引文的跳转按钮回到原录屏。展开检索过程可看「仅选中片段」。
4. 再上传同一个文件。页面显示「已复用字幕」，仍是同一任务编号。失败任务保留原因和原文件，解决失败原因后点「重试转写」。本轮曾遇到 PyAV 接口不兼容，安装 `requirements-asr.txt` 锁定的版本并重启后，同一任务第 2 次尝试成功。

## 模型路径

在「模型设置」填所选平台的 Key。要观察完整视频检索，先从「字幕搜索」顶部切到「学习问答」，避免带入已选片段。若此前已选片段，可刷新页面，工作台会根据会话中的任务编号恢复字幕并清除选段。

| 提问 | 本地 HTTP 模型替身的既定输出与实际检索结果 |
| --- | --- |
| 截止日期 | 首次实际命中 `segment-2`，判断足够后作答 |
| 从哪里可以看出那句话在片子里何时出现？ | 首次无候选，替身改写为「搜索框 关键词 时间戳」，补检实际命中 `segment-2` 后作答 |
| 室内消防器材多久需要维护一次？ | 替身改写为「灭火器检修周期」，两次实际检索都为空，返回 `no_evidence` |

展开「检索过程」核对检索方式、命中 ID、补检查询和停止原因。用自己的 Key 复验时，模型自行判断证据并提出改写，实际分支以这次调用的轨迹为准。本轮实际运行了 Whisper、BGE、LangGraph 和 HTTP 客户端，生成回答及证据判断由 HTTP 替身提供。真实生成模型复验需要可用凭据。 [验收记录](VERIFICATION.md)

## 代码入口

| 环节 | 文件与入口 |
| --- | --- |
| 上传后返回什么 | `app.py::upload_recording()` 接收 `file`，调用 `recordings.py::RecordingJobs.submit()` 按 SHA-256 去重，返回任务 ID、状态和尝试次数 |
| 后台生成什么 | `recordings.py::RecordingJobs._work()` 领取任务并把结果写进 SQLite。`transcription.py::transcribe_recording()` 用 faster-whisper 生成起止带时间的语句，交给 `video_import.py::_caption_data()` 生成 `cues` 和 `segments` |
| 网页怎么查 | `app.py::recording_status()` 返回进度。`workbench.html::showRecording()` 轮询，`activateVideo()` 载入字幕，`renderSearch()` 在 `cues` 里查词，`addRecordingJump()` 用起始时间跳到原视频 |
| 模型拿到什么 | `workbench.html` 提交 `question`、`segments`、`top_k` 和可选的 `focus_segment_id`。`agent.py::_lookup()` 先取选段再找相关片段。`qa_graph.py::run_graph()` 的 `model_content()` 交给模型问题及候选的 ID、原文、起止时间。原工具模式通过 `agent.py::_openai_agent()` 返回相同的证据字段 |
| 如何核验引文 | `agent.py::_final_response()` 检查引用 ID 属于实际候选，引句是对应字幕的连续原文，引用 ID 不重复。服务端从原片段填充时间戳，原录屏可用于复核转写本身 |
