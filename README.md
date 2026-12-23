# WebSearchAgent

[![ci](https://github.com/Frank1E666/WebSearchAgent/actions/workflows/ci.yml/badge.svg)](https://github.com/Frank1E666/WebSearchAgent/actions/workflows/ci.yml)

多跳联网检索 Agent。它把问题拆成必须满足的条件，逐条找证据，经过独立核验后再作答，并给出每条证据的网页原文。

![准确率对比](docs/准确率对比.svg)

在 [BrowseComp-Plus](https://github.com/texttron/BrowseComp-Plus) 的 125 道保留题上，准确率 75.2%，全程使用更强模型、同一检索库、同样 token 上限的朴素 ReAct 为 51.2%，单题费用低四成。全部约束有证据的 51 个答案里 50 个正确。评测方法和局限见 [评测报告](docs/评测报告.md)。

## 它怎么工作

1. **规划**：把问题拆成约束清单，由另一个模型独立复核一次。
2. **检索与阅读**：并行搜索，小模型对照约束筛选结果，自动打开值得看的网页，摘出逐字证据并登记到对应约束。
3. **独立核验**：提交答案后，一次全新的请求只看答案和引文，逐条判断约束是否成立。
4. **补查或加码**：缺哪条补哪条。仍不够就换更强的模型，并行启动几次独立尝试，谁先通过核验就采用谁。
5. **作答**：给出答案、核验状态、标定过的把握，以及可以逐字回溯到网页快照的引用。

只有这一条策略，没有模式选项。设计理由见 [设计说明](docs/设计.md)，每个环节是否有用见 [评测报告](docs/评测报告.md)。

## 快速开始

需要 Python 3.11 以上，以及阿里云百炼和 Serper 的密钥。

```bash
git clone https://github.com/Frank1E666/WebSearchAgent.git && cd WebSearchAgent
pip install -e ".[web,service,mcp]"
cp .env.example .env            # 填写两个必填的密钥
set -a; source .env; set +a     # 加载到当前终端
wsa ask "提出 BM25 的 Stephen Robertson 是哪一年获得 Gerard Salton 奖的？"
```

| 用法 | 命令 |
|---|---|
| 回答一个问题，保存完整轨迹 | `wsa ask "问题" --run-dir runs/demo` |
| 继续一次中断的任务 | `wsa resume runs/demo` |
| 启动服务和网页界面 | `wsa serve` |
| 作为 MCP 工具给其他 Agent 使用 | `wsa mcp` |
| 容器运行 | `docker build -t websearch-agent . && docker run -p 127.0.0.1:8000:8000 --env-file .env websearch-agent` |

在代码里使用：

```python
from websearch_agent.agent import Agent
from websearch_agent.backends.web import WebBackend
from websearch_agent.llm import LLM

result = await Agent(LLM(), WebBackend()).run("问题")
print(result.answer, result.status, result.confidence, result.citations)
```

检索来源只需要实现 `search` 和 `fetch` 两个方法，换成企业内部文档不用改主循环。`backends/corpus.py` 是一个本地语料的例子。

## HTTP 接口

| 接口 | 说明 |
|---|---|
| `POST /v1/runs` | 提交问题，立即返回任务编号。带 `Idempotency-Key` 重复提交时返回同一个任务 |
| `GET /v1/runs/{id}` | 状态和结果 |
| `GET /v1/runs/{id}/events` | 过程事件（SSE），断线后带 `Last-Event-ID` 续传 |
| `DELETE /v1/runs/{id}` | 取消 |
| `GET /metrics` | Prometheus 指标：各状态任务数、耗时分布、token 和费用 |

同时运行和排队的任务有上限，满了返回 429。

服务默认只监听本机。对外开放时请设置 `WSA_API_TOKEN`，设置后所有接口都需要令牌，自带的网页界面不带令牌，只适合本机使用。

## 复现评测

[逐题结果](evals/测试集逐题结果.csv) 已公开，只有题号、对错和用量。不需要密钥和数据，就能用它重算报告里的主要数字：

```bash
python -m evals.testset
```

完整重跑要先下载语料和题目，步骤见 [评测报告](docs/评测报告.md#复现)。题目和答案按基准作者的要求不进入仓库。

```bash
pip install -e ".[eval,dev]"
python -m evals.build_index 语料目录 索引目录
export WSA_COST_LIMIT=45   # 全部评测合计的费用上限，单位元
python -m evals.run full --split test --n 140 --minutes 90
python -m evals.run base --split test --n 140 --minutes 90 --arm baseline --set main_model=qwen3.8-flash
python -m evals.judge full base
python -m evals.testset full base
```

## 目录

```
websearch_agent/
  agent.py        调度：首次尝试、升级、并行与择优
  attempt.py      一次尝试的主循环
  planner.py      约束规划与复核
  scout.py        搜索结果筛选
  reader.py       读页与逐字证据抽取
  verifier.py     独立核验与置信度标定
  ledger.py       约束账本
  evidence.py     网页快照与证据编号
  context.py      上下文追加与折叠
  tools.py        工具校验、并发、去重和报错
  checkpoint.py   中断恢复
  llm.py cost.py  模型调用、重试、计费与上限
  backends/       联网、本地语料、缓存与回放
  service.py cli.py mcp_server.py static/   服务、命令行、MCP、网页界面
evals/            基准评测、对照组、消融、判分与归因
tests/            全部离线运行，不花钱
```

## 局限

- 程序保证引文是网页原文，不保证引文一定支持结论。核验由模型完成，会有误判，准确程度见评测报告。
- 难题会用完预算，单题可能需要几分钟。
- 联网搜索依赖 Serper，需要登录或验证码的网站打不开。

## 来源

项目起源于阿里云天池 Data+AI 工程师全球挑战赛的 Agent 赛题，参赛版本基于 Qwen-Agent，参考了 [Alibaba-NLP/DeepResearch](https://github.com/Alibaba-NLP/DeepResearch) 的 ReAct 模式。5.0 重写了主循环和全部核心模块，不再依赖 Agent 框架。之前的代码、实验和演示文稿保留在标签 [pre-5.0](https://github.com/Frank1E666/WebSearchAgent/tree/pre-5.0)。评测使用 [BrowseComp-Plus](https://github.com/texttron/BrowseComp-Plus)。
