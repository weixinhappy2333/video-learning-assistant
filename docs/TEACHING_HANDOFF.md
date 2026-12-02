# Vedio AI 1.7.0 教学交接

培训录屏的上传、后台转写、网页查词、模型编排和引文校验已汇总到 [录屏演示与代码入口](RECORDING_DEMO.md#代码入口)。下面保留字幕链接导入和工具调用路径的阅读说明。

## 给教学助手的上下文

学习者已经完成第一轮 Python 基础，接下来希望从真实代码调用链逐步理解项目。开发与教学分开进行；请基于本目录当前实现讲解，不假设已经掌握 Web 后端、Pydantic、HTTP 或 Agent，不把本地摘录讲成 AI 推理，也不要边教学边扩建功能。

本文中的源码路径均相对于项目仓库根目录。

当前是 FastAPI 加单文件 HTML/JavaScript 的本地应用。问答默认使用词法，可在服务启动时启用本地混合检索。1.6.0 实际运行了真实 TED 字幕、BGE 检索和引用校验，生成模型使用本地 HTTP 替身。供应商实测属于历史版本，本轮复验待提供可用 Key。演示与验证范围见 [现场演示](DEMO.md) 和 [验收记录](VERIFICATION.md)。

## 建议阅读顺序

1. `workbench.html` 的 `/analyze` 提交事件。跟踪 `question`、`segments`、`top_k` 和从选段来的 `focus_segment_id`。
2. `models.py` 的 `AnalyzeRequest` 和 `app.py` 的 `analyze()`。看请求校验、模型配置如何进入 `run_agent()`。
3. `agent.py` 的 `_lookup()`、`search_subtitles()` 和 `semantic_retrieval.py` 的 `HybridRetriever.search()`。用同一个问题比较按 ID 取回、词法、混合及词法回退。
4. `agent.py` 的 `_openai_agent()` 和 `llm_client.py` 的 `chat_completion()`。按轮次看模型先收到问题和工具定义，再通过 `role=tool` 收到候选 ID、原文和时间。
5. `agent.py` 的 `_final_response()`。跟踪候选映射如何约束引用，原样引句如何通过，改写引句如何被拒绝，时间如何从原始片段填回响应。

## 文件地图

| 文件 | 责任 | 首先关注 |
| --- | --- | --- |
| `start.ps1` | 使用项目解释器启动 uvicorn | 进程如何加载 `app:app` |
| `setup.ps1` | 创建虚拟环境、安装锁定依赖、保留本机配置 | `.venv` 和系统 Python 的关系 |
| `app.py` | 创建应用、工作台、健康检查、输入错误和模型错误映射 | `settings`、`docs()`、`analyze()` |
| `models.py` | 输入/输出的数据结构和校验 | `Segment`、`AnalyzeRequest`、`AnalyzeResponse` |
| `config.py` | 环境变量/`.env` 与配置约束 | `Settings`、`load_settings()` |
| `agent.py` | 检索、离线路径、模型工具循环、引用校验 | `run_agent()`、`_lookup()`、`search_subtitles()`、`_openai_agent()` |
| `semantic_retrieval.py` | 用本地 BGE 排序，并用 RRF 合并词法与向量排名 | `HybridRetriever.search()`、词法回退和向量复用 |
| `llm_client.py` | OpenAI 兼容 HTTP 请求与错误归一化 | `OpenAICompatibleClient.chat_completion()` |
| `video_import.py` | 从平台读取公开字幕，保留原始时间并归组上下文 | `import_video()`、`_caption_data()` |
| `bili_auth.py` | 生成 B 站登录二维码并查询扫码状态 | `start_login()`、`poll_login()` |
| `workbench.html` | 视频导入、查词定位、带入学习问答、证据展示 | `loadVideo()`、`renderSearch()`、`renderContext()`、`showResponse()` |
| `example.json`、`demo.ps1` | 手写样例及 HTTP 请求演示 | 用户输入如何变成 JSON |
| `test_app.py` | 配置、输入、接口与真实本地检索测试 | `APIContractTests`、`OfflineAgentTests` |
| `test_agent.py` | 脚本式模型响应和 Agent 边界测试 | `ScriptedClient`，它不是真实模型 |
| `test_llm_client.py` | 通过 patch 检查请求和网络异常 | 真实 HTTP 与模拟响应的区别 |
| `test_integration.py` | 本地 HTTP 模型替身 + 完整后端处理 | 替身在哪里，真实项目代码在哪里 |

## 从启动走到一次请求

视频链接走 `POST /videos/import`。`video_import.import_video()` 读取公开字幕后，`_caption_data()` 生成原始条目 `cues` 和合并上下文 `segments`。浏览器在 `cues` 中按原文查词，显示每条的开始时间。选中一条后，页面用 `cue.segment_id` 找到对应的合并片段，并在问答请求中把这个 ID 放到 `focus_segment_id`。`_lookup()` 将该片段放在工具结果第一条，因此「解释这段」也能拿到选中的上下文。

1. `start.ps1` 执行 `.venv\Scripts\python.exe -m uvicorn app:app`。
2. Python 导入 `app.py`，`load_settings()` 读取检索模式、调用额度和超时，加载 HTML 和样例，再创建 FastAPI 应用。
3. 浏览器访问 `/docs`。`docs()` 把转义后的样例 JSON 和模型平台预设注入模板。`restoreSample()` 把样例填入可编辑表单。
4. 用户在学习问答页点击“发送问题”。JavaScript 用 `fetch` 提交 `/analyze`，发送问题和导入片段或手动样例字幕。选模型时，请求正文增加 `model` 字段，Key 放在 `X-Model-API-Key` 请求头。
5. FastAPI 把 JSON 交给 `AnalyzeRequest` 和 `Segment` 校验；失败直接返回 422，不进入 `analyze()`。错误响应只提供字段位置和中文错误，不回显正文。
6. `request_settings()` 为每次请求组装配置。`analyze()` 根据配置调用离线检索或模型 Agent。
7. 返回 `AnalyzeResponse` 后，FastAPI 序列化为 JSON，页面用 `showResponse()` 显示本次模式、回答或拒答、证据和工具轨迹。用户/模型文字通过 `textContent` 渲染，不当作 HTML 执行。

## 离线路径

以下默认以 `lexical` 模式跟踪。切到混合模式后，`_lookup()` 会通过 `HybridRetriever` 排名，加载失败就返回词法结果。`top_k=1` 且有已选片段时，按 ID 取回后跳过排名。`trace.tool_calls[].retrieval` 对应本次实际执行路径。

```text
app.analyze(request)
  -> agent.run_agent(request, settings)
  -> _offline_agent(request, settings)
  -> _lookup()，按需带入所选上下文
  -> search_subtitles(question, segments, top_k)
       -> keyword_units(question)
       -> keyword_units(每条字幕)
       -> 交集 / 问题关键词数 >= 0.5
       -> 排序并取 top_k
  -> _evidence() + _trace()
  -> AnalyzeResponse
```

用默认样例逐个跟踪值：

- 问题是“虚拟环境有什么作用？”。预设问句被移除，核心中文双字包括“虚拟”“拟环”“环境”。
- 第二条字幕包含这些关键词，因此命中；ID 是 `segment-2`，开始 12、结束 28 秒。
- 返回 `mode=offline_mock`、`llm_called=false`、`matched=true`、`abstained=false`。
- `quote` 为原文，回答只是“找到以下匹配字幕原文”加摘录；没有语言模型组织答案。
- 工具轨迹记录一次检索。离线的轨迹由固定流程产生，不是模型决定调用工具。
- 改问“火星地表温度是多少？”应无命中，返回 `abstained=true`、空证据及 `stop_reason=no_evidence`。

不要把“无命中会拒答”扩展成“关键词命中后一定能正确理解问题”。离线版只做相关片段定位，不能判断所有语义关系。

## 模型路径：再读循环和约束

```text
run_agent()
  -> OpenAICompatibleClient(settings)
  -> _openai_agent()
       -> system 规则 + user 问题
       -> chat_completion(messages, tools, tool_choice)
       -> 模型返回 tool_calls
       -> _tool_call_fields() + _tool_arguments()
       -> 检查工具白名单、参数、调用额度
       -> _lookup() 带入所选片段，按配置进行词法或混合检索
       -> 把命中字幕累积到 candidates
       -> 将工具结果作为 role=tool 消息发回模型
       -> 下一轮 chat_completion()
       -> _final_response() 检查 JSON、回答和 citations
       -> 合法：AnalyzeResponse
          不合法/无证据/模型拒答：_model_refusal()
```

模型只收到问题和工具定义，字幕由工具检索后才进入后续消息。工具不是模型在自己运行 Python：模型提出名字和参数，项目程序决定是否执行，再把结果发回模型。

`search_subtitles` 是唯一允许的工具。未知工具、非法参数都会消耗调用额度并记录；超过额度的调用只记录 `budget_exceeded`，不执行。额度耗尽后不再提供工具定义；模型若继续提出工具请求，程序仍会拒绝。整个循环最多执行 `agent_max_tool_calls + 2` 轮模型请求，防止模型一直不结束。没有自动 HTTP 重试。

多个检索结果在 `candidates` 中按 ID 合并。最终引用必须来自这个集合，而不是所有输入字幕；引文必须是对应原文的连续子串、最多 400 字符、ID 不重复，最终引用数量不超过请求的 `top_k`。时间始终从原始 `Segment` 取，不相信模型生成的时间。

程序验证的是引用来源与原文一致性，无法完全验证回答的语义。模型可以引用真实句子却给出错误解释，因此不能把这套校验描述为“绝不会幻觉”。字幕和问题被当作不可信内容写入提示词，但仍没有完整提示注入防御保证。

## 数据结构和容易混淆的状态

- `CaptionCue` 保留原始字幕的开始时间，`segment_id` 指向合并上下文；`EvidenceItem` 同时保留全文 `text` 与被引用的 `quote`。
- `ToolCallTrace` 表示一次工具请求状态；`AgentTrace` 包含调用额度、尝试次数和停止原因。
- `matched=true` 表示有候选；`abstained=true` 仍可能同时成立，因为模型可以判断候选不足或引文校验失败。此时页面把证据标为候选，不宣传为已采纳回答。
- `tool_call_count` 是已消耗额度，包括非法工具/参数尝试；`tool_call_attempt_count` 还包含超额尝试。不能把两者都说成成功执行次数。
- `llm_configured` 只看参数；`llm_called` 表示走了模型返回路径。测试注入替身也会产生 `llm_called=true`，必须结合测试来源判断是否真实模型。
- HTTP 200 可以是回答或拒答。输入错误、选了模型却缺少 Key 时为 422，模型服务请求失败时为 502。

## 建议的教学方式

先让学习者用样例运行接口，再从 `AnalyzeRequest -> analyze -> run_agent -> _offline_agent -> search_subtitles -> AnalyzeResponse` 逐步定位真实数据。每次只看一小段，让学习者预测结果、自己改一个输入并运行测试，然后解释实际结果。完成离线链路后再读模型消息和工具循环。只补当前代码所需的 Python/HTTP 知识，不把本文件扩展成全面课程。

练习应在教学时另行选择，不要求学习者声称已经完成这些独立实现。开发由 AI 辅助完成，阅读解释不等于独立掌握。

## 面试可能追问的设计点

1. 为什么保留离线摘录？本轮本地 HTTP 替身验证了模型路径上的哪些行为？
2. 一次 HTTP 请求如何从 JSON 变成 Python 对象，再变回 JSON？
3. 为什么用 RRF 合并排名？调低相似度门槛对改写命中和无答案误返回各有什么影响？
4. 模型请求工具与程序执行工具的边界在哪里？为什么白名单和参数校验不能只靠提示词？
5. 调用额度与循环轮数为什么都要限制？非法请求是否消耗额度？
6. 为什么只能引用已经检索的 ID？时间戳为什么由服务端填写？
7. 引文原样匹配能保证什么，不能保证什么？
8. `matched`、`abstained`、HTTP 错误如何区分？
9. 模拟测试覆盖哪些边界，为什么不能据此宣称模型质量或线上性能？
10. 如果将来要公网部署，目前缺少哪些能力？不要把这些列为已实现成果。

实际验收证据见同目录的 `VERIFICATION.md`，运行命令和范围以根目录 README 为准。教学时请让另一个聊天读取本文件和对应源码。
