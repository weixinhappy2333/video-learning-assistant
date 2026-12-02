# Vedio AI

本机演示版 1.8.0。上传培训录屏即可后台转写，在「字幕搜索」查词、定位和回看原视频。可以把一句字幕带到「学习问答」，也可以直接就当前视频提问。工作台支持 TED、B 站视频页面和公开音视频直链。

## 本版范围

| 范围内 | 行为 |
| --- | --- |
| 本地录屏 | MP4 / WebM，中文语音，最长 10 分钟、最大 50 MB。faster-whisper 在本机 CPU 上生成带时间的字幕 |
| 后台任务 | 单工作线程，SQLite 保存状态、字幕结果和失败原因。同一文件按 SHA-256 复用，可在失败后手动重试 |
| 字幕搜索 | 在浏览器中匹配字幕原句，按时间显示并高亮命中项，无需 API Key |
| 学习问答 | 按问题检索当前视频的合并字幕，或按选中片段 ID 优先带入上下文 |
| 问答检索 | 默认词法检索，可配置本地中文向量与词法的混合检索，向量不可用时自动回退 |
| 视频链接 | B 站普通视频、TED 演讲、公开音视频直链。优先读取字幕，缺少可用字幕时在后台下载公开音轨并转写 |
| 本地演示 | 按配置实际执行词法或混合检索，直接摘录字幕原文，模型调用标记为 `false` |
| 模型 Agent | 通过 OpenAI 兼容接口请求模型，由模型选择字幕检索工具，再生成带引用的 JSON 回答 |
| LangGraph | 可选。服务端检索，模型判断证据，必要时改写查询并补检一次，按分支作答或拒答 |
| 工具边界 | 只允许 `search_subtitles`；调用额度、模型轮数、参数和引用均受程序约束 |
| 证据与错误 | 返回字幕 ID、原文、时间和轨迹；无命中或校验失败时拒答；显示中文输入错误 |

**1.5.0 实测可读取 B 站测试视频的分 P 和字幕登录状态，也可生成真实登录二维码。** 扫码确认后的重试和字幕导入通过模拟接口验证，真实账号读取待验证。TED 导入已实测。模型调用的验证范围见 [验收记录](docs/VERIFICATION.md)。

本版按单机单进程交付。录屏、任务和转写结果保存在 `.local-data/`，可在启动前用 `RECORDING_DATA` 指定独立目录。默认转写模型是 `small`，可用 `ASR_MODEL` 指定本地 CTranslate2 模型目录。录屏仅提取中文语音，静默画面需另有讲解或字幕。重复上传按文件内容复用，换转写模型后可切换数据目录重转。问答选择在线模型时会发送问题和候选转写文字给模型平台。

## 启动

### Windows 双击启动

用 Windows 10/11 x64，安装 [Python 3.12 64 位](https://www.python.org/downloads/windows/)，保留 Python Launcher 或把 Python 加入 PATH。项目放在可写目录，首次启动需要访问 pip 软件源和 Hugging Face 模型源，建议预留至少 2 GB 空间。项目已在 Python 3.12 x64 下验收。转写和语义检索在本机 CPU 上运行，无需填写 API Key。

双击项目根目录的 `启动 Vedio AI.cmd`。窗口依次显示 Python 环境、依赖、Whisper/BGE 准备和服务启动进度。服务就绪后会用默认浏览器打开工作台。使用期间保持启动窗口开启，退出可按 Ctrl+C。再次启动复用 `.venv`、已安装依赖、模型缓存和现有 `.env`。首次生成的 `.env` 启用混合检索。

工作台顶部显示两个模型的状态。模型下载失败时，检查模型源网络后点击「一键准备模型」重试。Whisper 未就绪时仍可导入现成字幕、查词和问答。BGE 未就绪时问答回退到词法检索。若依赖安装失败，在启动窗口查看 pip 错误后再次双击。通过 ZIP 安装时，若 Windows 标记脚本为外部来源，确认来源可信后在 ZIP 的属性中解除锁定并重新解压，也可用 `git clone` 获取项目。

### 手动启动

只安装基础功能时可使用下面的 PowerShell 命令。初始化脚本优先尝试 Python Launcher，再查找 PATH 和本机可用的 Codex Python。

在项目目录打开 PowerShell，执行：

```powershell
.\setup.ps1
.\start.ps1
```

打开 <http://127.0.0.1:8002/docs>。根地址也会跳转到工作台。`setup.ps1` 创建 `.venv`、安装锁定依赖并执行 `pip check`，只在 `.env` 不存在时从 `.env.example` 复制配置。无须手动激活虚拟环境。

如果 PowerShell 提示脚本被禁止，可仅对本次进程执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
```

启动终端保持打开，Ctrl+C 停止服务。端口被占用时使用 `.\start.ps1 -Port 8003`，并打开 <http://127.0.0.1:8003/docs>；演示脚本也传入同一个端口。修改 `.env` 或 Python/页面文件后，需要停止并重新启动服务。

### 启用音轨转写

在 Windows Python 3.12 上实测以下安装和启动方式。`transcription.py` 首次下载并预加载模型，应用之后从 `.venv/whisper-models` 加载。

```powershell
.\setup.ps1
.\.venv\Scripts\python.exe -m pip install -r requirements-asr.txt
.\.venv\Scripts\python.exe -B transcription.py
.\start.ps1 -Port 8004
```

链接转写和本地上传共用这套依赖和模型。在 <http://127.0.0.1:8004/docs> 粘贴网页或音视频链接。也可以上传 `demo/training-review.mp4`，见 [培训录屏演示](docs/RECORDING_DEMO.md)。

### 启用 LangGraph

安装 `.\.venv\Scripts\python.exe -m pip install -r requirements-graph.txt`，设置 `$env:QA_WORKFLOW = 'graph'` 后启动或重启服务。进入「学习问答」选择模型平台并填入自己的 Key。`QA_WORKFLOW=tool` 为默认值，使用原有的模型工具调用。两种配置都可使用不需要 Key 的离线摘录。Graph 路径最多检索两次，检索上限仍受 `AGENT_MAX_TOOL_CALLS` 约束。真实模型复验方法与已验证范围见 [培训录屏演示](docs/RECORDING_DEMO.md)。

### 启用混合检索

在项目目录执行。向量依赖和模型本轮在 Windows Python 3.12 上实测。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-semantic.txt
.\.venv\Scripts\python.exe -B semantic_retrieval.py
$env:SUBTITLE_RETRIEVAL = 'hybrid'
.\start.ps1 -Port 8003
```

首次下载需要网络，将中文向量模型 `BAAI/bge-small-zh-v1.5` 缓存到 `.venv/subtitle-embeddings`。问答运行时只从本地缓存加载该模型。未安装可选依赖或缓存缺失时，问答会回退到词法检索，轨迹显示「回退到词法」。`SUBTITLE_RETRIEVAL` 也可写在 `.env`，同名 PowerShell 环境变量优先。用 `lexical` 切回词法模式。

## 演示步骤

用「怎样说话人们才会听」的真实中文字幕，可以演示改写问题、选段优先、无证据和回退。完整链接、题目和模型复验步骤见 [现场演示](docs/DEMO.md)。以下保留原有的关键词定位样例。

1. 在「字幕搜索」粘贴视频链接，或点「填入示例链接」，再点「获取字幕」。链接下方会显示字幕是否已导入或正在后台处理。链接任务失败时可重试，成功后可搜索。
2. 搜索「截止日期」。TED 示例实测命中 `12:42.746` 和 `12:48.662`。点一条结果下方的「带到学习问答」。
3. 在「学习问答」的「模型设置」选平台并填写自己的 API Key，输入「解释这段」或「演讲者怎么描述没有截止日期的拖延？」，再点「发送问题」。展开「检索过程」可查看模型的工具调用。切回「字幕搜索」可以继续查看同一批时间戳结果。

自动语言优先简体中文，其次英语，再尝试 TED 原始语言或 B 站列出的其他语言。显式指定字幕语言时，缺少所选文字稿可触发转写。转写识别的是音轨中的语言，不提供翻译。TED 文字稿的片段终点由程序估算。B 站链接可带 `?p=2` 选择分 P。若返回需要登录，点击「扫码登录 B 站」并在哔哩哔哩 App 确认，页面会重新读取链接。登录仅用于平台字幕请求。

实测转写样例是 [B 站短视频](https://www.bilibili.com/video/BV1fQ4y1M7U7) 和 [Sintel MP4](https://media.w3.org/2010/05/sintel/trailer.mp4)，分别搜索「君子」和 `searching`。参见 [链接验收记录](docs/VERIFICATION.md) 的 TED 音轨、音频直链和失败样例。

链接转写最长 10 分钟，单次媒体有效载荷上限 120 MB。B 站使用公开播放接口提供的音轨。TED 使用公开视频文件，或官方 HLS 清单提供的独立音轨。直链支持公开 HTTP(S) 音视频文件，可读取常见内嵌文字字幕。第三方播放器页面、任意 HLS 直链、登录后才能播放的音轨和 DRM 内容不在当前支持范围。远程媒体直连下载，要求服务端能访问来源及其 CDN。

本版 B 站请求走直连，以避开本机代理导致的连接超时。解析短链接以及先取分 P、再按播放单元读取字幕的做法参考了 [VideoToNo v1.4.8](https://github.com/like-attract/video-to-note/releases/tag/v1.4.8)。

查词使用原句的连续文字，支持单字，英文字母不区分大小写。一句字幕多次出现同一词仍显示为一条结果。查词范围是当前语言的原始字幕条目。

每次读取视频信息、字幕列表或字幕文件时，连接超时或等待响应超时会自动重试一次。页面会显示失败环节。平台限制访问时会显示上游状态码。导入失败后仍可搜索上一次成功读取的字幕。

## 离线样例

在工作台保留默认的「离线检索」，即可完成以下演示。

1. 在未读取视频的页面切到「学习问答」，点「恢复样例」。保留样例问题“虚拟环境有什么作用？”，点击“发送问题”。应命中 `segment-2`，时间为 12 到 28 秒，显示字幕原文和“本次未调用模型”。
2. 展开“检索过程”。应看到一次 `search_subtitles` 调用、命中 ID 和停止原因。原始请求/响应可以展开查看。
3. 把问题改为“火星地表温度是多少？”，再次检索。应显示“证据不足”，没有引文。
4. 恢复样例，把第二条字幕的结束时间改为 `1`，再次检索。应显示中文时间校验错误，HTTP 状态为 422。
5. 恢复样例，添加/移除一条字幕，确认可以继续提交；样例由 `example.json` 提供，是手写资料，不是真实视频转写。

另开终端也可调用真实运行的 HTTP 接口：

```powershell
.\demo.ps1
Invoke-RestMethod http://127.0.0.1:8002/health
```

`demo.ps1 -Port 8003` 可调用其他端口。健康检查包含版本、运行模式、模型参数是否齐全及工具调用额度。`llm_configured=true` **只代表参数齐全**，不能证明模型鉴权、网络或推理已经成功。

## 使用自己的模型

工作台支持 DeepSeek（`deepseek-flash`）、OpenAI（`gpt-4.1-mini`）和通义千问中国内地（`qwen-plus`）。选平台后填写对应的 API Key。也可修改模型 ID，字幕问答要求该模型支持工具调用。

学习问答把问题和工具命中的字幕发给所选平台。服务端仅为本次请求使用 Key，页面刷新或切换平台后清空。`.env` 配置 `SUBTITLE_RETRIEVAL`、`LLM_TIMEOUT_SECONDS` 和 `AGENT_MAX_TOOL_CALLS`。本轮真实供应商复验需要可用的 API Key。

通过 API 调用时，将 `model` 加入原 JSON 请求，例如 `{"provider":"deepseek","model_id":"deepseek-flash"}`。省略 `model_id` 会使用默认模型。将 Key 放在 `X-Model-API-Key` 请求头。同时省略 `model` 和 Key 时，`/analyze` 执行离线检索。

真实供应商调用的验收和版本见 [验收记录](docs/VERIFICATION.md)。

超时参数应用到每次模型请求。HTTP 客户端支持继承 HTTP/SOCKS 代理，访问本机地址时可设置 `NO_PROXY=127.0.0.1,localhost`。

## API 约定

- `GET /`：跳转工作台；`GET /docs`：中文页面；`GET /openapi.json`：接口结构。
- `GET /health`：服务状态、默认离线模式、配置的检索模式及工具调用上限。单次实际检索路径见 `trace.tool_calls[].retrieval`。
- `POST /videos/import` 接收 `url` 和可选的 `language`。即时导入返回 HTTP 200 与字幕数据。后台链接任务返回 `input_type=link`，新任务为 HTTP 202，已有终态为 HTTP 200。字幕结果包含 `transcript_source`（`subtitles` 或 `asr`）、`segments` 和 `cues`。`cues[].segment_id` 指向对应的问答上下文。导入、转写和浏览器查词无需模型密钥。
- `POST /recordings` 接收 `multipart/form-data` 中的 `file`，返回任务 ID 与状态。新任务为 HTTP 202，查到已有终态为 HTTP 200。`GET /recordings/{id}` 查询本地上传或链接任务的状态及结果。`POST /recordings/{id}/retry` 重排失败任务。`GET /recordings/{id}/media` 供本地上传的原视频按时间播放。
- `POST /analyze` 的原有请求示例见 `example.json`。带入结果时可提供 `focus_segment_id`，指向请求 `segments` 内的片段。工具把该片段放在第一条，其余结果按问题相关性检索。设置 `top_k=1` 时只返回已选片段，跳过排名。

`question` 去掉首尾空格后为 1 到 300 字符。`segments` 接收 1 到 1200 条，工作台手动编辑模式最多添加 50 条。字幕 ID 唯一，只允许字母、数字、下划线、短横线，最长 40 字符。时间为 0 到 86400 秒且结束大于开始。字幕原文最多 1000 字符。`top_k` 为 1 到 5，约束单次检索和最终展示的证据数量。

成功处理返回 HTTP 200，包括拒答：

| 字段 | 含义 |
| --- | --- |
| `mode`、`llm_called` | 本地摘录或模型路径；标识所执行的路径，不是回答质量指标 |
| `matched` | 检索曾命中候选，不保证候选足够回答问题 |
| `abstained`、`answer` | 是否拒答及被采纳的文本 |
| `evidence` | ID、开始/结束时间、全文 `text` 和引文 `quote`；拒答时可能保留检索候选，页面明确标为候选 |
| `trace` | 尝试次数、已消耗额度、工具参数、实际检索路径、命中 ID 和停止原因 |
| `notice` | 本次模式及校验的边界说明 |

输入错误或模型 Key 缺失时返回 422。网络、超时、供应商状态错误及损坏响应返回 502，`detail` 为脱敏说明。字幕模型输出或引用校验失败是 HTTP 200 的拒答，需看 `abstained` 和 `trace.stop_reason`。

## 架构与边界

```text
视频链接 -> POST /videos/import -> video_import.py -> 原始字幕 + 合并片段
       或 -> SQLite 任务 -> linked_media.py -> 内嵌字幕或 faster-whisper
                            -> GET /recordings/{id} -> 原始字幕 + 合并片段
浏览器查词 -> 原始字幕与开始时间 -> 选择结果 -> 带入合并片段 ID
学习问答 / demo.ps1
  -> POST /analyze
  -> AnalyzeRequest 校验
  -> app.analyze -> agent.run_agent
       offline -> _lookup (选段 ID / 词法 / 混合) -> 原文摘录 / 无证据拒答
       model   -> HTTP 模型请求 -> 工具请求
               -> 校验名称/参数/额度 -> _lookup
               -> 返回 ID、原文和时间给模型 -> _final_response 检查引用 / 拒答
  -> AnalyzeResponse -> 中文页面、证据和轨迹
```

词法问答检索使用英文完整单词和中文相邻双字。单个汉字查询直接匹配字幕原文，按时间返回结果。其他查询按关键词覆盖率筛选，阈值为 0.5。混合模式额外保留余弦相似度达到 0.56 的向量候选，再用 RRF 合并两路排名。RRF 只看各路名次，避免直接相加尺度不同的分数。片段向量在单次问答的多次工具调用间复用。短语改写可能受益，相近主题也可能返回缺少答案的片段。

模型引用必须来自本次已经检索的候选，引用是原文连续子串，长度为 1 到 400 字符且不能重复 ID。时间取自原字幕，不接受模型自报时间。程序无法证明回答的每一句语义都被原文支持；提示词也不能保证完全抵抗字幕中的恶意指令。

离线流程固定调用检索一次，不是模型自主规划。模型流程的调用额度为 1 到 8；非法工具/参数也消耗额度，超额尝试会记录但不执行；最多请求模型 `额度 + 2` 轮。轨迹只在本次响应中返回，不存数据库；上游异常以 502 返回时不提供完整轨迹。没有对公网开放所需的鉴权、限流和持久化能力。

## 测试与交接

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m pip check
```

`test_video_import.py` 使用模拟 HTTP 响应测试字幕解析、分 P、语言选择、访问限制和链接校验。`test_recordings.py` 覆盖后台状态、字幕优先、链接失败重试与复用。模型自动测试使用本地 HTTP 替身或脚本式模型，运行测试无需密钥。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B evaluate_retrieval.py
.\.venv\Scripts\python.exe -X utf8 -B evaluate_retrieval.py --dataset calibration
.\.venv\Scripts\python.exe -X utf8 -B evaluate_retrieval.py --dataset course
.\.venv\Scripts\python.exe -X utf8 -B evaluate_retrieval.py --dataset course --cutoff 0.66
```

评测使用已下载的向量模型，无需生成模型或密钥。真实字幕两组需要联网拉取 TED 简体中文文字稿，脚本会检查标注的片段 ID 和起止秒数。数据、指标和失败样例见验收记录。

- [本次验收记录](docs/VERIFICATION.md)：明确哪些是真实执行，哪些是模拟。
- [教学聊天交接说明](docs/TEACHING_HANDOFF.md)：代码目录、函数调用链、样例数据流和设计追问。
- [培训录屏演示](docs/RECORDING_DEMO.md)：文件、命令、验收步骤和从上传到引用的代码入口。

项目包含源码、测试和验收记录。`.env`、`.venv/` 和缓存已在 `.gitignore` 排除，`.env.example` 提供本地配置示例。
