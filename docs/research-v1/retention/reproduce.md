# 从零核对证据保留结果

以下命令从项目根目录运行。先解压可携带包，或检出含有 [manifest.json](manifest.json) 的仓库。所有验证默认只读本地文件。不需要模型密钥、搜索服务、显卡或 Docker。使用 Python 3.10+，原实验环境为 Windows、Python 3.13.5、PyArrow 23.0.1。

## 一、不下载任何资料

- 打开 [overview.html](overview.html)，默认是首轮 HotpotQA 留出题和逐题实耗限制。向下看 5 个按原文坐标绘出的例子。
- 执行以下命令。第一条检查绑定的 107 个文件、18 次复现作业、所有摘录位置与预算、各组完整覆盖、赢输与配对区间。它复算的是归档分数与坐标之间的一致性。第三节才会拿原文标注重新评分。
- 两个新测试文件共 21 项。第一个用穷举核对随机小问题的选择结果，第二个包括相邻半句不能拼分、跨来源误引、预算超支与错记等检查。

~~~powershell
python -B -X utf8 -S scripts/verify_retention.py
python -B -X utf8 -S scripts/build_retention_report.py --check
python -B -X utf8 -S -m unittest discover -s tests -p "test_research_excerpts.py"
python -B -X utf8 -S -m unittest discover -s tests -p "test_research_retention.py"
~~~

校验末行应含 `55010 archived rows`。这是两轮归档记录数，包含重复测量和无答案对照。去掉重复轮次，四组百科题共 29,981 条，另有 24 条技术任务。此项检查无需下载外部原文，不能代替原始资料复算。

## 二、运行一次真实的离线摘录

~~~powershell
python -B -X utf8 -S -m research serve --port 0 --open
~~~

在「资料范围」选择「Python 文档」，点「参数与约束」。保持「分题轮读」与「读 4 段」。依次选原滑窗、多片段或「盲评 · 滑窗与多片段」。盲评先提交一票再揭晓结果，页面只监听本机 127.0.0.1。资料、反馈和引用快照留在本地。保持浏览器打开时在终端按 Ctrl+C 可停止服务。

也可以用命令行。想复核该反例时，请直接使用下方完整问题，删去一个条件也可能改变选择。

~~~powershell
$q = 'dataclass 的 frozen=True 是否意味着对象真正不可变？为什么生成的 __init__ 会有一点性能损耗？ sqlite3 参数替换的 qmark 和 named 两种占位符，对传入参数的类型、数量或键有什么不同要求？'
python -B -X utf8 -S -m research run $q --strategy plan --reads 4 --excerpts sliding
python -B -X utf8 -S -m research run $q --strategy plan --reads 4 --excerpts multi
python -B -X utf8 -S -m research run $q --strategy plan --reads 4 --excerpts matched
python -B -X utf8 -S -m research.feedback
~~~

每次会打印报告位置。打开 report.html 查看引文和上下文，或对该目录运行 `python -B -X utf8 -S -m research verify <目录>`。默认工作台没有即时对答案打分的入口。配套 [technical/scores.jsonl](recheck/technical/scores.jsonl) 可查 python-04。模型与联网模式不允许开启这些实验摘录策略。

## 三、用公开原始资料重新计算

若已具备固定版本的四份 Parquet 和九份 README，用其目录替换下面的 cache。文件名与摘要在 [inputs.json](inputs.json) 和 [frameworks.json](../../../data/research_v1/frameworks.json)。原始文档和数据版权归相应作者。

**仅准备数据这一步可选联网**。显式执行下面两条命令会从 Python 包源安装 PyArrow，并从 Hugging Face 与 GitHub 下载约 389 MB 的公开数据。建议使用独立 Python 3.13 环境。已安装且已有缓存时跳过。

~~~powershell
python -m pip install pyarrow==23.0.1
python -B -X utf8 -S scripts/retention_inputs.py cache --download
~~~

之后可断网执行。下面的复算脚本不导入项目的摘录器或评分器。它读取原始标注、逐句还原起止点，重新计算命中、字符数、片段数和带位置的 UTF-8 字节数，检查两轮窗口与原分句对照一致，输出新的诊断文件。PowerShell 最后一项应是 True。

~~~powershell
python -B -X utf8 -S scripts/retention_inputs.py cache
python -B -X utf8 scripts/recount_retention.py --inputs cache --output recount-new.json
(Get-FileHash recount-new.json).Hash -eq (Get-FileHash docs/research-v1/retention/recount.json).Hash
~~~

## 四、从冻结版本重新生成预测再评分

~~~powershell
python -B -X utf8 scripts/replay_retention.py --inputs cache --output replay-new
~~~

- 目标目录须为新目录，保留每轮源代码、数据副本、预测、评分与进程回执。只需一组时附加 `--stage recheck --split replication`。发布版的 frozen 目录保留了两次实验用到的文件。复跑按清单逐项校验哈希，解压后在独立目录生成预测。文中历史提交号用于标识原始实验，公开仓库不依赖本地 Git 历史。
- 两个阶段分别为 results 和 recheck。每阶段先生成全部预测，再独立启动评分进程。两阶段分别复用 9cc5201、0a61277 的提取与计分逻辑。旧版本 Windows 生成的 selection.json 和 metrics.json 换行符按 Git 归档规整为 LF，计算摘要前完成。预测和逐题评分文件保持原字节。压缩字节的严格比较推荐使用原实验环境。
- 已见开发集原始历史坐标逐题检查。正式汇总使用同一阅读逻辑的快速回放，每隔 500 题抽一题再走三种方法的完整 run_once，技术资料全部走正式路径。重复回放可核查确定性，不能当作新样本。

## 五、在完整仓库里补做软件与界面验证

~~~powershell
python -B -X utf8 scripts/run_offline_tests.py --output artifacts/my-qa-retention
node tests/retention_ui.cjs artifacts/my-report-qa
~~~

全仓测试需要原项目环境。界面检查需要 Playwright 与 Chromium，PILOT_CHROME 可指向本地浏览器可执行文件。工作台的脚本另需用 research fetch 与 research.examples 在缓存目录准备开源框架与 3 个 HotpotQA 案例，使用独立的临时输出启动服务，执行 `node tests/research_ui.cjs http://127.0.0.1:端口/ 截图目录`。不要把界面测试的模拟投票并入正式反馈。可携带包仅含最小子集。


本次结论对应[证据索引](evidence_bundle/index.json) SHA-256 `2b51c3a32830de401c0a90787732ff9b8e5c8f49cd1d71a4309336e5d53bf316`，以及[首轮协议](protocol.md) SHA-256 `9fe32644b3949e3109bb21139549a815128914583750556da02d40b3cc16908c`。增补实验使用[第二份预案](followup.md) SHA-256 `a931bb16f1b20e48308c8999fbb0175aa39d3914ad9f65accd3918f6c36109a0`。
