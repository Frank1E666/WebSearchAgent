# WebSearchAgent

面向多跳问答的搜索 Agent。模型分解问题、选择搜索或阅读工具，程序按请求 ID 核验执行状态，保留原文坐标与调用账本。赛后用两个独立实验定位检索和摘录阶段的信息损失。

[运行主循环](react_agent.py) · [多跳检索](research/retrieval.py#L139) · [摘录算法](research/excerpts.py#L46) · [独立复算](docs/research-v1/retention/reproduce.md) · [依赖升级评审 MCP](upgrade_review/README.md)

**[证据留住之后，答案也会更准吗？](docs/research-v1/answer/README.md)**　另用固定的年份比较程序做离线问答。在新选出的 43 题中，完整保留证据从 35 题增至 38 题，答案和引用同时通过从 16 题增至 17 题，未达到预设的改善标准。保留原有默认策略。用 `python -B -S scripts/verify_answer_probe.py` 可核对归档，无需模型或密钥。

## 一分钟复核实验

克隆或下载仓库后，在根目录运行以下命令。只需要 Python 3.10+ 的标准库，不读密钥、不调用模型。

~~~sh
python -B -X utf8 -S scripts/check_evidence.py
~~~

| 观察的问题 | 固定的条件 | 整题证据覆盖 |
|---|---|---|
| 第二跳能否找全依据 | HotpotQA distractor 验证集，每题最多读两个窗口 | 标题增强 BM25 3,508/7,405 → 沿首段提及的候选标题追查 5,209/7,405 |
| 阅读后损失了多少 | 同一批已选窗口，每段滑窗保留至多 520 字符 | 5,209 题中剩 4,232 题，977 题在摘录时丢失依据 |
| 同样的正文用量能否保留更多 | 另留 5,000 题，固定所读窗口，逐题不超过旧滑窗实用字符数 | 3,061/5,000 → 3,538/5,000，新增 511 题，退步 34 题 |

所有标注支持句都完整落在同源摘录中才算覆盖。若只固定每题 1,040 字符总上限，允许多用正文，第三行新方法为 3,599 题。两种约束分开比较。上述指标都不测最终答案、token 用量或线上成本。

[逐题分数与假设](docs/research-v1/retention/findings.md) · [公开范围与第三方资料](docs/research-v1/PUBLIC_SNAPSHOT.md)

## Research Agent V1.3 · 只读两段，怎样把关键依据留下来？

**[交互演示，下载后打开](docs/research-v1/retention/overview.html)** · [逐题对照与失败案例](docs/research-v1/retention/findings.md) · [断网复核](docs/research-v1/retention/reproduce.md) · [算法和实例](docs/research-v1/retention/interview.md)

一份资料介绍演员，另一篇把剧集简介放在开头、演员名单放在末尾。旧滑窗从中间截取 520 个字符，两头都被切断。现在可以按句选择，把字符额度分给更需要的那篇，给同一篇保留两处有独立出处的引文。这道题的四句依据全部留下，两篇合计从 943 减至 886 个字符。

**实测改善发生在摘录环节。** 从 HotpotQA 训练分片另留 5,000 题，排除与开发集重复的问题及候选全文。固定每题两处已读原文，逐题限制摘录正文字符数不超过旧滑窗的实际用量，全部标注支持句的整题覆盖率从 **61.22% 增至 70.76%**，补回 511 题，另有 34 题退步。[首轮计分](docs/research-v1/retention/results/heldout/metrics.json) · [原文独立复算](scripts/recount_retention.py)

**为何继续保留简单方案？** 在另一批 2Wiki 留出题中，允许共享额度的多片段选法保住 4,304/5,000 题，简单的前缀借额保住 4,311 题。在已见的技术文档上，多片段从 6/20 退到 5/20。因此工作台默认原滑窗，可在「保留证据」里选择多片段、逐题限额或随机顺序盲评。结果只衡量离线证据覆盖，未测模型答对率、费用或用户收益。

~~~sh
python -B -S -m research serve --port 0 --open
python -B -S scripts/verify_retention.py
~~~

第一行启动仅监听本机的离线工作台，第二行可在另一终端独立运行。需要 Python 3.10+，无需密钥。直接核对 [摘录器](research/excerpts.py) · [归档校验](research/audit.py) · [预先写下的评分规则](docs/research-v1/retention/protocol.md)。

## 从搜索到引文的执行过程

**[使用说明](docs/research-v1/README.md)**　·　[系统架构与三家技术调研](docs/research-v1/architecture.md)　·　[实验与失败分析](docs/research-v1/findings.md)　·　[交互报告，下载后打开](docs/research-v1/overview.html)

**[一次实际中断的修复过程](docs/research-v1/observation-repair.md)**　·　[离线交互讲解](docs/research-v1/observation-v11.html)。重放 frame-02 的三次历史响应，修复超长备注导致原文丢失的问题。入库原文覆盖的参考句从 1/2 恢复到 2/2。录制在写作前结束，尚无真实模型的配对成绩。

第一段读到的电影名，能不能帮助选对第二份资料？在 HotpotQA distractor 验证集的 7,405 题上，每题最多读 2 段，从**标题增强**切换到**沿已读原文追查候选标题**，完整覆盖全部支持句的题数从 **3,508 增至 5,209**，提高 **22.97 个百分点**。在比较两个明确对象的 1,487 题里，后一种策略少覆盖 34 题。每段压成最多 520 字符后，5,209 题中只剩 4,232 题的短摘录仍覆盖全部支持句。

本轮用原来的 7,405 题逐一复现了选段和旧摘录坐标。多片段把 4,232 道完整覆盖恢复至 5,098 道，仍低于选段阶段的 5,209 道。遗漏的上游资料需要继续检索。另见 [V1.2 失败分类和预算对账](docs/research-v1/provider-errors-v12.md)。

## 既有应用与问答实验

**[打开 Python 依赖升级评审](https://websearchagent-review.wiolletagorica76.chatgpt.site/)**　·　[复现实验](https://websearchagent-review.wiolletagorica76.chatgpt.site/#bench)　·　[本地 CLI 与 MCP](upgrade_review/README.md)

依赖检查通过，客户端为什么仍会在启动时失败？在三个隔离环境复现 OpenAI SDK 与 HTTPX 的兼容问题，并用 Starlette 的真实补丁验证构造参数定位。网页可检查自己的 Python 代码，点击行号核对改动，再导出附上游证据的评审单。

**在有限预算内做多跳搜索，让每条引文都能回到原文。** Agent 拆解问题、搜索网页、按目标选读正文。历史被压缩后，模型可以按证据 ID 召回原文。最终引文由程序从快照中取出。

[**下载离线演示（约 924 KB）**](https://github.com/Frank1E666/WebSearchAgent/raw/refs/heads/main/docs/experiments/WebSearchAgent-demo.zip)　·　[实验与失败案例](docs/experiments/README.md)　·　[13 条公开 Issue 逐条核对](protocol_search/public_issues/README.md)　·　[Agent 主循环](react_agent.py)

## 同样只读两块，能多找到多少证据？

在 16 道有答案的 Python 文档题上，改用问题关键词选块后，阅读器输入包含全部标注证据的题数从 **7 道增至 14 道**。两组各选了 32 块。

[![三项独立的离线对照。长网页覆盖 7/16 → 14/16，RFC 合成题 25/40 → 34/40，公开 Issue 9/13 → 10/13。](docs/experiments/coverage.svg)](docs/experiments/README.md)

独立的 [RFC 检索实验](protocol_search/README.md) 在英文 BM25 上加入标题权重和中英术语扩展。前五条结果找全标注章节的合成题从 **25/40 提高到 34/40**。只用公开 Issue 的英文标题时，找回原帖引用的记录从 **9/13 提高到 10/13**，增益来自标题权重。

三项实验分别计数，衡量证据覆盖。模型能否利用这些证据答对问题，还需要单独评估。

### 看一次具体的阅读决策

> `asyncio.wait_for(aw, timeout)` 超时后会怎么处理 `aw`？为什么实际等待时间可能超过 `timeout`？

两段依据都在第 4 块（编号 3）。顺序读取选了 0 和 1，关键词排序把包含 `wait_for` 的块 3 提到首位。橙色下划线标出依据所在的位置。

[![同一份 asyncio 文档的七块原文。按顺序读取遗漏两段，目标排序覆盖两段。](docs/experiments/reading-example.png)](docs/experiments/README.md)

**何时仍会失败？** 换成 [`Task.cancel()` 那道题](data/web_reading_dev_v2/cases.jsonl#L2)，七块都命中 `task` 和 `cancel`，同分时先读靠前的块。编号 5 的证据落在输入预算之外。Recall 只能恢复已经登记的原文，补不回从未读到的段落。

[下载演示包](https://github.com/Frank1E666/WebSearchAgent/raw/refs/heads/main/docs/experiments/WebSearchAgent-demo.zip) 后完整解压，打开 **`01-reading.html`** 切换阅读上限，或打开 **`02-comparison.html`** 逐题对比 40 道协议问题的排名。点击候选即可在同目录的检索器里核对原文。无需安装 Python 或配置 API Key。

## Agent 如何执行一次任务

![计划交给主模型，工具结果按调用 ID 返回下一轮。作答时单独核验证据 ID，再回填网址、引文和位置。](docs/experiments/execution.svg)

- **规划与执行**　[Decomposer 和 Checker](react_agent.py) 给出搜索计划，多步计划额外校验。主模型在 ReAct 循环中决定下一步，原生 Function Calling 按调用 ID 匹配请求与回执。[工具协议](native_protocol.py)
- **搜索、阅读与召回**　[`search`](tool_search.py) 获取候选页面，[`visit`](tool_visit.py) 保存快照并[分块阅读](page_reader.py)，记录未读范围。[`recall`](tool_recall.py) 从本次任务的快照读取已有证据，无需重新抓取。
- **预算与停止**　[RunContext](run_context.py) 在发出请求前预留额度，收到用量后对账。出现[重复阅读](read_reuse.py)、[没有新证据](progress_tracker.py)或探索预算不足时，保留最后一次作答机会。没有合格来源时停止。
- **引文核验**　模型选择本次工具实际返回过的证据 ID。[执行器](final_answer.py) 核对 ID 与来源后，由 [EvidenceStore](evidence_store.py) 校验快照哈希、按字符区间复制原文。是否足以支持答案仍需单独判断。

### 一处空格改变了引用协议

[一次真实调用](artifacts/completionrun1207/RESULTS.zh-CN.md)中，模型已经给出候选答案，但第六条引文多写了一个空格，逐字校验拒绝了结果。原计划的 9 组试跑在第 1 组停止。

随后将“模型抄写引文”改为“模型选择 ID，程序取回原文”。保留原失败记录，并用 [7 个回放场景](docs/experiments/validation.json) 检查合法 ID、未知 ID 和被改写的快照。**新协议尚未完成真实模型的三组配对实验**，目前没有 Recall 提高答案准确率或降低线上成本的结论。

本轮通过 [374 项断网软件测试和 9 个模拟流程](docs/experiments/validation.json)。另对 53 次 RFC 检索返回的 [262 条候选引文](docs/experiments/quote-check.json) 逐条核对，均可从任务记录还原到快照原文。

## 复现与运行

Python 3.10+ 即可复现长网页对照，使用仓库里的冻结文档，不需要密钥。结果可与 [逐题记录](docs/experiments/reader-order.json) 对比。

```bash
git clone https://github.com/Frank1E666/WebSearchAgent.git
cd WebSearchAgent
python -B scripts/reader_order.py
```

**检索规范原文**　首次下载并核验 8 份 RFC，之后可断网查询。检索器与联网 Agent 复用证据存储，独立运行。[逐题排名、消融与复现命令](protocol_search/README.md)

```bash
python -B -m protocol_search fetch
python -B -m protocol_search search "QUIC 发生丢包时如何计算 PTO"
python -B -m protocol_search.check_quotes
```

<details>
<summary><strong>离线验收</strong> · 软件测试、失败回放、冻结网页三组流程</summary>

建议 Python 3.12 或 3.13，安装依赖需要联网。运行以下命令不调用真实模型。请给每次运行指定新的输出目录。

```bash
python -m pip install -r requirements-test.txt
python -B scripts/run_offline_tests.py --output artifacts/my-tests
python -B scripts/run_realweb_eval.py --mode validate --output artifacts/my-data-check
python -B scripts/replay_evidence_id_failure.py --output artifacts/my-evidence-replay
python -B scripts/run_realweb_eval.py --mode smoke --case-id webdev_001 --case-id webdev_003 --case-id webdev_018 --output artifacts/my-smoke
```

[本轮验收记录](docs/experiments/validation.json) · [测试说明](tests/README.md) · [上一版验收记录](docs/publication/README.md)

`prefix`、`chunk`、`chunk_recall` 分别测试前缀截取、分块阅读和分块加召回。smoke 使用脚本替身，只验证流程。冻结网页问答不运行 Planner 和实时搜索。[评分代码](web_eval/)

</details>

<details>
<summary><strong>联网服务</strong> · FastAPI、SSE 和带出处的 JSON</summary>

联网入口会调用外部服务，可能产生费用。安装 `requirements.txt` 后，复制 [配置模板](.env.example) 为本地 `.env`，配置 `DASHSCOPE_API_KEY`、`GOOGLE_SEARCH_KEY`、`JINA_API_KEY` 和可用模型。不要提交密钥。

```bash
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

向 [`POST /`](app.py) 发送以下 JSON 即可按需返回原文、URL、位置、哈希和证据 ID。

```json
{"question":"asyncio.wait_for 超时后，为什么等待有时会超过设定时长？","include_evidence":true}
```

默认 JSON 返回 `answer`、`run_id` 和 `status`。请求引文时额外返回 `citations` 与 `evidence_status`。`exact_source_only` 表示已核对出处。拒答、校验不通过或提前停止时不给出候选答案和引文。超时返回 504。请求 SSE 时应省略 `include_evidence`，两者同时启用会在调用前返回 406。

使用 `python run_local.py` 可启动命令行交互。真实评测需显式启用 live 模式，设置价格与预算，通过阶段审核才能继续，详见[两阶段验收说明](docs/两阶段真实评测验收说明.md)。超时可以阻止后续请求，无法撤回服务端在途调用。输入估算单位不能直接当作计费 token，任务预算也无法保证平台账单硬封顶。

</details>

## 设计笔记与项目沿革

项目源自阿里云天池的多跳问答比赛，初版参考 [Alibaba-NLP/DeepResearch](https://github.com/Alibaba-NLP/DeepResearch)。赛后围绕长网页漏读、请求预算和引用失真持续迭代。当前入口使用原生工具调用和 `evidence_ids_v1`，旧 XML 与逐字引文协议仅用于显式历史回放。

[长网页阅读](docs/长网页阅读改进说明.md) · [预算与 Recall](docs/运行预算与证据召回说明.md) · [原生工具调用](docs/原生工具调用与响应记录说明.md) · [停止与作答预留](docs/完成控制与预算预留说明.md) · [证据 ID](docs/证据ID引用与原文回填说明.md)

[比赛版 README](docs/history/README.initial-github.md) · [历史演示文稿](WebSearchAgent.pptx) · [147 份原始归档校验清单](docs/publication/retained-evidence-sha256.json)
