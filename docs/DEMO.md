# 视频字幕检索与问答助手现场演示

## 启动工作台

首次在项目目录执行以下命令。环境和向量缓存已就绪时，从设置变量的命令开始。

```powershell
.\setup.ps1
.\.venv\Scripts\python.exe -m pip install -r requirements-semantic.txt
.\.venv\Scripts\python.exe -B semantic_retrieval.py
$env:SUBTITLE_RETRIEVAL = 'hybrid'
.\start.ps1 -Port 8003
```

打开 <http://127.0.0.1:8003/docs>。本机已有服务时可直接打开页面，或用 `-Port 8004` 启动独立实例并访问对应端口。`/health` 的 `subtitle_retrieval` 给出启动配置，实际路径请展开问答的「检索过程」。

## 三分钟演示

1. 在「字幕搜索」粘贴 [怎样说话人们才会听](https://www.ted.com/talks/julian_treasure_how_to_speak_so_that_people_want_to_listen)，选「简体中文」后点「读取字幕」。本轮导入 246 条原始字幕、35 段问答上下文。网页搜「语速」能看到原句和时间。
2. **先不选片段**，直接点顶部「学习问答」，设「最多返回」为 3，问「讲话要强调时，可以怎样改变说话的快慢？」。本轮离线模式实际用混合检索找到 `segment-23`，时间为 `06:05.820–06:22.555`，其中原文为「或者我能慢下来强调」。展开「检索过程」，显示「混合」。离线模式直接展示原文，`llm_called=false`。同一个问题在本次词法评测里找不到候选。
3. 需要生成回答时，在「模型设置」选择 DeepSeek、OpenAI 或通义千问，输入自己的 API Key，并选用支持工具调用的模型 ID。重发上题。查看「检索过程」中的模型工具查询、候选 ID，再核对答复原句与时间。真实模型可自行改写工具查询，实际命中顺序与引句由本次运行决定。已配置但还没调用时，无法从 `/health` 判断该 Key 是否有效。
4. 回到「字幕搜索」，把「语速」结果「带到学习问答」。设「最多返回」为 1，问「解释这段」。程序用 `focus_segment_id=segment-23` 直接取回上下文，轨迹显示「仅选中片段」。模型模式仍要实际发出工具调用，程序才会返回该片段。
5. 刷新后重新导入，保持离线检索且不选片段，问「校准麦克风应该用什么软件？」。本轮实际返回 `no_evidence`、空证据。换一个相关但字幕没明确回答的问题时，混合检索也可能命中候选，具体案例见 [验收记录](VERIFICATION.md)。

## 复跑对照和边界

- 加 `--dataset calibration` 或 `--dataset course` 运行 `evaluate_retrieval.py`，命令见 [README](../README.md)。离线演示不需要生成模型 Key，真实字幕导入和评测仍需要网络访问 TED。
- 回退用例可以在独立环境中仅安装 `requirements.lock.txt`，启用 `hybrid` 后用「语速」提问。展开轨迹应显示「回退到词法」。本轮在独立进程将模型缓存指向空目录后实测过，现有缓存可以保留。
- 引用边界可复跑 `.\.venv\Scripts\python.exe -B -m unittest -q test_integration.ModelHTTPIntegrationTests.test_hybrid_candidate_is_sent_to_model_and_citation_is_checked_against_original`。测试使用本地 HTTP 模型替身。
- TED 源不可访问时，可切到「学习问答」并点「恢复样例」，问「虚拟环境有什么作用？」。内置样例是手写字幕，`segment-2` 为 12 到 28 秒。
