# WebSearchAgent Research V1.3

**[从两段原文到可追溯摘录](retention/overview.html)** · [两轮对照和局限](retention/findings.md) · [逐题复现](retention/reproduce.md) · [逐步读代码](retention/interview.md)

V1.3 在固定阅读窗口下比较保留原文的方式。工作台可直接选择摘录法或只对摘录做盲评。CLI 在离线模式下接受 `--excerpts multi`、`--excerpts matched`、`--excerpts lead_share` 和 `--excerpts local`。默认 `sliding`。与真实模型的分段阅读路径分开，未改变历史付费实验。

先输入一个问题和资料范围，系统把阅读机会分配给子问题，保存原文与可追查的引用。网页默认离线，支持比较检索结果。真实模型可在 CLI 上负责研究计划、逐步判断、改写查询及带引文的综合。网页搜索是额外开关。

[三家调研与架构](architecture.md) · [结果与失败分析](findings.md) · [离线交互图表](overview.html) · [V1.1 修复与复跑预算](observation-repair.md) · [运行记录](EXPERIMENT_LOG.md)

**V1.2　失败时怎样查原因和费用**　从 [一条被拒绝的规划请求](provider-errors-v12.html) 看完异常传递与三种预算情形。[实现和离线验证](provider-errors-v12.md) 附原始证据节选、模拟边界和复现步骤。执行 `python -B -S -m research budget <运行目录或阶段目录>` 仅从本地账本重算。没有用量回执的调用保留预算，总费用估计留空。

第一次真实模型试跑在第 3 次响应后停止。可以先看 [交互讲解](observation-v11.html)，然后用下方命令重放三个历史响应。回放只需要标准库，禁用网络，输出目录必须是新目录。[V1 首轮方案](pilot.md) 保存了当时的独立规划设计及估价。当前两阶段试验已改为每题只规划一次。

~~~powershell
python -I -S -B tests/replay_research_failure.py --output artifacts/my-first-replay
python -S -B -m research.trial
~~~

## 五分钟体验

在项目根目录用 Python 3.10 以上版本运行。离线阅读器、HTTP 工作台和报告导出只依赖标准库。以下命令不会读取供应商密钥。

~~~powershell
python -B -m research serve --port 0 --open
~~~

1. 已有资料时，可选择开源框架或 Python 文档，输入问题后点「开始研究」。从 Git 新建的检出仅内置 Python 资料。需要开源框架库时，用下一节的 fetch 下载固定版本。试试 Python 的「参数与约束」，检查两种摘录方式有没有漏掉占位符的限制。
2. 在「资料范围」选择「粘贴自己的材料」，填入标题、HTTPS 出处与公开正文。程序不会打开所填网址。每次最多 6 份，每份最多 12 万字符，合计请求体不超过 1,500,000 字节。中文问题查英文资料，建议保留专有名词。英文缩写或中文单字可能无法分词。
3. 如果已安装案例，选「案例 · 沿线索找作品」。程序使用 10 份固定百科段落和 2 个阅读名额。点击证据编号检查来源，点开逐字原文查看黄色标记。然后改选「盲评 · 标题与追查」。两边顺序随机，提交后显示策略名。再看「案例 · 比较两部电影」，观察追查的失败。
4. 导出 HTML 可断网打开，Markdown 便于做笔记。结束时在启动窗口按 Ctrl+C。程序只监听 127.0.0.1。本机地址不供其他电脑使用。本版没有部署到公共网络。
5. 运行、正文和可选反馈保存在本机 artifacts/my-research。请勿粘贴私密文档。盲评保存顺序、运行 ID、选择和主动填写的备注，不记录浏览器指纹。关掉服务器后仍可打开保存的文件，未提交的页面不能跨进程恢复。一次选择不等于一名独立用户。初次运行没有真实反馈。

反馈汇总命令如下，输出按策略、材料库和预算分组，分开记录开始、未完成、完全相同、有效选择。网页验收采用独立目录，禁止与实际试用合并。

~~~powershell
python -B -m research.feedback --root artifacts/my-research
~~~

## 命令行与输出

~~~powershell
python -B -m research run "Task.cancel() 是否一定成功？Executor.shutdown(wait=False) 会阻止程序等待未完成任务吗？" --library python --strategy plan --reads 4
python -B -m research run "Who wrote Example film?" --library my_sources.json --strategy linked --reads 2
python -B -m research verify "artifacts/my-research/替换为上面输出的运行目录名"
~~~

本地 JSON 文件可按以下结构编写。title 应是有意义的来源名。正文由你提供，URL 只用于标注出处，示例为合成数据。

~~~json
[
  {"id":"article","title":"Example film","url":"https://example.org/film","text":"Example film was written by June Smith."},
  {"id":"person","title":"June Smith","url":"https://example.org/person","text":"She also wrote the closing number."}
]
~~~

- **plan** 将明确写成多句的问题拆开轮读。**adaptive** 在离线模式降低已见词权重，并优先补缺。启用模型后，两组都跳过已完成或已停止的目标，并保留冲突。自适应组还能按本任务的观察修改查询。离线不会自动理解同义表达。
- **legacy** 复现旧版按关键词重合的打分原则。**flat** 直接按整题 BM25 排序。**titles** 在此基础上加强标题匹配。**linked** 将已读正文中出现的候选标题用于下一轮。**named_first** 暂缓追查，优先处理问题点名的来源。这三种检索策略使用整题，便于隔离检索机制。
- 每次使用不同的运行目录。run.json 保留预算与调用状态，events.jsonl 记录决策，snapshots 存已读材料的原文快照，evidence.json 保存引用索引，report.json 存结构化结果。report.html 与 report.md 从复核后的内容导出。模型响应的原始 SDK 解码结果只保存在本地 model_responses 中。
- 引用检查核对任务、来源、快照、区间、哈希、返回记录和模型最终请求。覆盖范围限于存档内部一致性。程序没有可信签名，不能证明第三方网站一定正确，也不能证明原文一定支持某个推论。网页预览可折叠 Markdown 链接，逐字原文和字符位置以展开内容为准。

## 复现实验

下面用全新目录演示。命令不会覆盖已有结果。重复实验时应更换输出目录。fetch 下载固定 URL 的公开文件，不调用模型或搜索服务。普通阅读不需要 PyArrow，HotpotQA 准备及评分在 Python 3.13.5 和 PyArrow 23.0.1 上验证。

~~~powershell
python -B -m research fetch
python -B -m research.evaluate --output artifacts/my-repro-library
python -B -m research.card_audit --output artifacts/my-lab/repro-card.json

python -B -m research.hotpot fetch
python -B -m research.examples
python -B -m research.hotpot predict --output artifacts/my-repro-hotpot
python -B -m research.hotpot score --output artifacts/my-repro-hotpot

python -B -m research.hotpot_diagnostics predict --output artifacts/my-repro-order
python -B -m research.hotpot_diagnostics check --output artifacts/my-repro-order
python -B -m research.hotpot_cards --output artifacts/my-repro-short
python -B -m research.hotpot score --output artifacts/my-repro-short
python -B -m research.study
~~~

最后两组诊断默认以随仓库保留的首轮外部预测为参照。可加 --base artifacts/my-repro-hotpot 对照新预测。study 读取固定结果目录并重新生成交互页。外部数据按 [HotpotQA 许可](https://hotpotqa.github.io/) 处理。各组原始题目、标注与计分标准见 [内部计划](evaluation-plan.md)、[外部计划](hotpot-plan.md) 和 [事后诊断](hotpot-diagnostics.md)。

## 测试

~~~powershell
python -B -m unittest discover -s tests -p "test_research*.py"
python -B scripts/run_offline_tests.py --output artifacts/my-repro-suite
~~~

第一个命令覆盖本模块。第二个命令需原项目的测试依赖，它还运行所有已有测试，并阻止外部网络请求。可选网页检查需要 Node.js、Playwright 以及 Chrome，在另一个窗口用独立目录启动工作台，需提前准备好开源文档库和三个重放案例。

~~~powershell
# 以下三步仅在未准备缓存时需要。前两步会下载固定公开资料，第三步在本机提取案例。
python -B -m research fetch
python -B -m research.hotpot fetch
python -B -m research.examples
# 确认输出包含 screen、names 和 films 后启动工作台。如果指定 --cache，提取和启动必须用同一目录。
python -B -m research serve --port 18765 --output artifacts/my-ui-sandbox
# 在另一个终端运行
node tests/research_ui.cjs http://127.0.0.1:18765/ artifacts/my-ui-run
~~~

交互图表的统计来自 [归档记录](results/)。未提交的选择不能计入偏好，同结果配对应单列。上面示例中的软件检查会生成模拟反馈，默认产品目录不包含这些数据。
