# WebSearchAgent

一个用于多跳联网问答的 Agent：先整理搜索计划，再通过工具读取来源；在有限调用额度和时间内，保留可回溯的原文证据，最后由程序生成引用。

当前代码包含长网页分块阅读、证据 Recall、任务预算与停止控制、原生 Function Calling、完整模型响应记录，以及基于冻结网页的三组评测入口。项目由比赛版本持续改进而来，历史材料与当前实现的验证范围分别保留。

**[离线查看原文与检索对照](protocol_search/README.md)**　输入协议问题，在 8 份公开 RFC 中定位章节，核验出处与原文。可导出单个 HTML 文件，在本地浏览器中检索。40 道合成题和 13 条公开 Issue 分开评估，保留失败样本与原始排序。

## 从问题到带来源的答案

```mermaid
flowchart TD
    Q[用户问题] --> P[Decomposer 拆解问题]
    P --> C[多步计划由 Checker 检查约束与顺序]
    C --> M[主模型：根据计划与已有证据决定下一步]
    M --> G{程序检查动作与任务剩余额度}
    G -->|原生工具调用| T{执行工具}
    T -->|search| S[搜索候选网页：标题、URL、摘要]
    T -->|visit| V[读取网页快照，按预算分块抽取]
    V --> E[验证原文片段，登记证据 ID、哈希与位置]
    T -->|recall| R[从已登记快照恢复证据，无需重新抓网页]
    S --> B[按 call ID 返回工具结果]
    E --> B
    R --> B
    B --> H[保留近期交互与 Scratchpad 引用]
    H --> M
    G -->|最终回答| F[模型生成答案并选择已返回的证据 ID]
    F --> I[程序核对来源、哈希和位置，回填精确原文]
    I --> A[保存模型原始选择与带引用的最终结果]
    G -->|超时、额度耗尽或协议错误| X[停止并保存运行记录]
    L[RunContext：调用账本、截止时间、最终回答预留] -.约束外部调用.-> P
    L -.约束外部调用.-> C
    L -.约束外部调用.-> G
    L -.约束外部调用.-> T
```

正常入口默认使用 **原生 Function Calling**，工具请求与回执按 `call_id` 配对。最终回答使用 `evidence_ids_v1`：模型选择证据 ID，执行器从已校验的快照中复制原文。旧 XML 工具协议和逐字 quote 协议仅用于显式历史回放，出错时不自动回退。

- **长网页阅读**：将 Jina 返回文本保存为快照，按预算分块抽取并记录已读、未读和失败范围；不会把“读取了前缀”当成“全文已覆盖”。
- **证据 Recall**：按任务、URL、快照版本及字符位置保存证据；历史消息被压缩后，可从原快照恢复已登记的证据。它不能找回从未抽取到的事实。
- **预算和停止**：Planner、Checker、主模型、Reader、Scratchpad 及搜索/抓取尝试共用任务账本。请求前估算预留，收到服务商 `usage` 后对账，并在既有总额度内预留最终回答资源。
- **重复阅读与无进展控制**：同一任务复用已读页面，检测重复访问及无进展循环；最终回答阶段只能使用已有证据作答或明确弃答。
- **可审计输出**：保存完整 SDK 解码响应、工具执行事件、快照及调用用量；模型原始答案选择与程序回填的最终结果分开保存，评测端独立重算来源绑定。

## 先在离线环境复现

推荐 Python 3.12，在项目根目录运行。安装依赖可能需要联网；以下测试和 smoke 不需要 API Key，不调用真实模型。

```bash
git clone https://github.com/Frank1E666/WebSearchAgent.git
cd WebSearchAgent
python -m pip install -r requirements-test.txt
python -B scripts/run_offline_tests.py --output artifacts/my-tests
python -B scripts/run_realweb_eval.py --mode validate --output artifacts/my-data-check
python -B scripts/replay_evidence_id_failure.py --output artifacts/my-evidence-replay
python -B scripts/run_realweb_eval.py --mode smoke --case-id webdev_001 --case-id webdev_003 --case-id webdev_018 --output artifacts/my-smoke
```

输出目录请使用新的名字，避免覆盖已有证据。测试入口会阻断 Requests、HTTPX 和 socket/DNS；测试日志及回执写入指定目录。`smoke` 使用脚本化模型替身，执行 3 道题 × `prefix`、`chunk`、`chunk_recall` 三组共 9 个流程。它验证工具、预算、引用及结果保存能否接通，不计算真实模型准确率。

发布整理前的改进版本已通过 **360 项断网软件测试**、**7 个失败回放及合成故障场景**、**9 个断网 smoke 流程**。本次发布增加了归档路径可移植性检查，独立检出验证已通过 **364 项测试**，并再次通过 7 个回放场景与 9 个 smoke 流程；详见 [发布验收回执](docs/publication/)。原轮次的 [汇总](artifacts/evidenceid1207/summary.json) 和 [测试回执](artifacts/evidenceid1207/tests-final/receipt.json) 保留原样。

更多测试命令和验证边界见 [tests/README.md](tests/README.md)。

## 如何理解三组评测

开发集 [web_reading_dev_v2](data/web_reading_dev_v2/) 包含 8 个冻结网页来源、20 道开发题，以及单独的参考答案和证据位置标注。网页快照与标注均有哈希检查；标注由助手编写，尚未完成人工金标准复核。求解器只接收公开问题及来源信息，参考答案与标注不进入模型上下文。

三组使用同一任务预算与主循环，比较的是阅读策略：

- `prefix`：适配原先按比例截取网页前缀的阅读方式。
- `chunk`：按预算分块阅读，记录覆盖范围。
- `chunk_recall`：分块阅读，并允许主模型按需召回已登记的证据。

该评测是**给定冻结网页的问答**，不运行 Planner 或实时 Search，不能直接代表端到端联网搜索表现。评分分别检查协议/执行状态、引用来源、标注证据覆盖、答案指标、用量与时间；“引用确实来自原文”和“引用足以支持答案”分开判断。

**当前尚未完成 3 道题的完整真实模型三组对照，不能据此宣称 Recall 提升准确率或降低成本。** 最近一次真实试跑仅尝试了第一阶段的一组，因引文多出一个空格被拒绝并停止。后续改进把精确引文复制交给程序，但新协议的真实模型效果仍待验证。见 [真实失败记录与解释](artifacts/completionrun1207/RESULTS.zh-CN.md)。

## 配置和运行真实服务

[.env.example](.env.example) 仅包含配置模板，API Key 留空。复制为 `.env` 后，自行配置 `DASHSCOPE_API_KEY`、`GOOGLE_SEARCH_KEY`、`JINA_API_KEY` 和账户有权限调用的模型。示例模型名不保证当前账户可用；请先确认服务商接口与价格。

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

服务接收 `POST /`，JSON 请求体为 `{"question":"你的问题"}`；`Accept: text/event-stream` 时返回 SSE。也可用 `python run_local.py` 在终端交互。**这些入口收到问题后会调用真实服务，可能产生费用。** 普通在线入口会读取本地 `.env`，离线评测与测试入口不读取它。

真实评测使用 `scripts/run_realweb_eval.py --mode live`，还必须显式提供 `--execute-live`、`--model`、`--budget-cny`、输入/输出单价和带核验日期的 `--price-source`；API Key 通过进程环境变量提供。默认 `--mode validate` 只检查数据。不要把密钥放进命令行参数或 Git。

两阶段试验先做第一道题的三组并独立复核；只有协议、用量、引用和语义条件满足后，第二阶段才读取带原始文件哈希的复核结果。第二阶段需要 `--stage second`、`--prerequisite-stage` 和 `--stage-review`，不能用旧失败报告或 smoke 结果放行。详见 [两阶段评测验收说明](docs/两阶段真实评测验收说明.md)。

预算是请求准入与估算记账机制，不是平台金额硬封顶；超时或取消主要阻止后续请求，无法保证撤销服务端在途调用或免除计费。长网页输入使用 `VISIT_MAX_INPUT_UNITS` / `VISIT_MAX_TOTAL_INPUT_UNITS` 估算单位，输出另用 `VISIT_MAX_OUTPUT_TOKENS`，不能混作同一种 token 计数。

### 可选的 JSON 引文输出

在 `POST /` 的 JSON 中传入 `{"question":"问题","include_evidence":true}`，可按需返回 `evidence_status` 和 `citations`。这是联网服务，仍需模型和搜索配置。默认仍只返回答案、运行 ID 和状态。显式要求引文且请求 SSE 时在启动任务前返回 406。

引文来自本次任务的执行器校验结果，仅输出 ID、URL、原文、区间、位置单位与快照哈希。状态 `exact_source_only` 表示已核对原文位置，仍需判断引文是否支持答案。拒答、引用不合格或提前停止时不给出候选答案和引文，超时返回 504。此接口用离线回执和快照验证，未新增付费在线测试。

## 代码阅读顺序

1. [react_agent.py](react_agent.py)：从 `_run()` 和 `_execute_run()` 理解计划、工具执行、完成控制与停止原因。
2. [native_protocol.py](native_protocol.py)、[model_requests.py](model_requests.py)：请求结构、原生动作解析、call ID 配对与完整响应保存。
3. [tool_visit.py](tool_visit.py)、[page_reader.py](page_reader.py)：抓取、快照、分块、重叠和逐字证据检查。
4. [evidence_store.py](evidence_store.py)、[tool_recall.py](tool_recall.py)、[final_answer.py](final_answer.py)：证据登记、召回与最终原文回填。
5. [run_context.py](run_context.py)、[read_reuse.py](read_reuse.py)、[progress_tracker.py](progress_tracker.py)：任务预算、并发预留、页面复用和无进展检测。
6. [web_eval/](web_eval/)：开发集隔离、三组执行、评分和两阶段验收。

机制说明：[长网页阅读](docs/长网页阅读改进说明.md) · [运行预算与 Recall](docs/运行预算与证据召回说明.md) · [原生工具调用](docs/原生工具调用与响应记录说明.md) · [完成控制](docs/完成控制与预算预留说明.md) · [证据 ID 与原文回填](docs/证据ID引用与原文回填说明.md)。

## 原始证据和历史版本

本次发布保留 147 个必要的原始归档文件，包括回归所需响应、运行记录、网页快照及最新汇总，字节与原始记录一致；[SHA-256 清单](docs/publication/retained-evidence-sha256.json) 可核对。部分原记录包含历史机器的绝对路径，测试专用解析器将明确的归档路径映射到当前检出目录，不改写记录本身或放宽哈希断言。

本机配置、凭证、完整 ZIP 备份及重复运行输出不进入仓库；完整本地实验档案继续保留。历史说明中可能引用未打包的运行目录或备份，不能据此把缺少的材料当成已随仓库发布。

[原 GitHub README](docs/history/README.initial-github.md) 和 [WebSearchAgent.pptx](WebSearchAgent.pptx) 用于了解比赛时期实现，不代表当前代码与验证结果。架构设计参考 [Alibaba-NLP/DeepResearch](https://github.com/Alibaba-NLP/DeepResearch)，本项目的预算、证据管理与回归流程按各轮实际失败持续改进。
