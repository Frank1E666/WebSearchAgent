# WebSearchAgent Research V1.1　一次真实中断怎样变成回归测试

2026-12-13 · [离线交互讲解](observation-v11.html) · [修复前](results/observation-v11/before.json) · [修复后](results/observation-v11/after.json) · [软件验收](results/observation-v11/verification.json)

**同一条历史记录里，模型已经找到两问的依据。旧程序只保存了第一问的证据。** 这次修复恢复了另一个已选中的段落。现有记录没有模型写作、最终答案或自适应组的真实输出。

## 1. 从第三条回包开始

[frame-02](../../data/research_v1/questions.json) 问 LangGraph 故障后如何恢复，以及 Pydantic AI 接入 Temporal 时哪些调用会成为 durable activity。用 [脱敏录制文件](../../tests/fixtures/research1212/frame-02.json) 的 calls 数组可以还原三次历史请求。

1. 规划器拆成四个目标，其中两项涉及更细的实现或示例。若预算只有四次阅读，四个目标都要首读，就没有再次查缺的余地。
2. 第一次阅读选中了 LangGraph 的第 1 段。模型认为还需继续，建议把两个框架都写进后续查询。固定策略不改词。
3. 第二次阅读选中了 Pydantic AI 的第 5 段。备注前半段说证据已经回答了当前目标，末尾却转到 LangGraph，给出查 LangGraph 的后续建议。指令字段是 `status="more"`。模型返回的 JSON 可解析，历史结束原因均为 `stop`。

旧版用一条条件同时检查状态和备注长度。备注有 359 个字符，超过 340，抛出 `invalid_observation`，于是第 5 段还没等到登记就中断了。原回包、对应窗口仍在，丢的是证据索引中的那条记录。三次历史用量共 2323 token，不计入本轮。

## 2. 分清楚哪些信息有权改变执行

从 [policy.py](../../research/policy.py) 的 `parse_note` 读起。段号从 1 开始，长度按去除首尾空白后的 Python 字符数计算。提示词和校验器从同一组常量取约束。

- `select` 决定程序可以去原文中找哪些段落。最多两个不重复的整数，不能越界。`true`、`"5"` 和 `5.0` 都不是整数段号。
- `status` 和 `next_query` 控制接下来做什么。`enough` 需要非空选择和空查询。`more`、`conflict` 需要 1 到 160 字符的后续查询，冲突还需要选中原文。重复 JSON 字段或无效控制值都停止。
- `note` 只是人读的备注。缺失、类型错误或空白仍然失败。仅当其他字段已通过且有效备注过长时，原始响应完整留档，当前状态不保留这条长备注，事件记 `note_too_long` 与 `omitted_chars=359`。**省略的是整段 359 个字符，超出的部分为 19 个字符。** 截取前 340 字可能切掉否定、范围或限制，因而没有采用截断。
- 写作响应最多十条结论，每条最多 550 字符，逐条绑定本次实际提供的证据编号。超长结论、未知编号、重复编号或没有引用仍会终止，备注的处理规则不适用于结论。

[边界结果](results/observation-v11/boundaries.json) 来自两版解析器直接执行。`actual` 用原文，`at340` 用原备注前 339 字符加一个感叹号，`at341` 取前 341 个字符。原第 340 字符是空格，直接取前 340 个字符再 strip 只有 339。另两项仅改 status 为 done 或段号为 6，原窗口共 5 段。

## 3. 保住资料，同时阻止无效引用

看 [agent.py](../../research/agent.py) 的 `_read`，接着看 [evidence_store.py](../../evidence_store.py) 的 `add_page` 和 `materialize_citation`。

- 阅读前先保存文档快照和窗口边界。[model_requests.py](../../model_requests.py) 在业务解析前先保存 SDK 解码响应，原始文件不作为模型的新输入。
- 段号合法且指令通过后，程序用实际分段定位。Pydantic AI 的阅读窗口从 7120 开始，第 5 段相对偏移 1802，所以全篇字符范围是 `[8922, 9433)`，实际包含参考句 `[9245, 9297)`。LangGraph 证据 `[1742, 2227)` 包含 `[2093, 2226)`。这些标注只用于事后评分。
- 入库前比对文档 SHA-256 与切片原文，按运行 ID、URL、快照哈希和起止位置生成证据 ID。跨任务重合的同一段只发给写作模型一次，同时记录哪些任务真的选过它。写作时按任务轮流取证，放不下的整条略过，事件记下未提供的 ID。
- 当段号合法、控制字段错误时，`rejected_observation` 只保存快照哈希和待核查位置，既不给新证据 ID，也不发下一次请求。越界段号没有可信坐标可留。之前已入库的材料仍在。坏 JSON、重复键等在定位之前被拒绝，只保留可用的请求、回包和现场记录。
- [audit.py](../../research/audit.py) 导出前重放请求、选段、归属、状态、实际发送的引文与写作结果，重新核对快照、账本和报告。旧格式仍能核验历史字段。该校验能发现记录间的不一致，不能证明未签名的全部文件从未一起被改过，也不能替代语义判断。

## 4. 什么时候算一个任务做完了

阅读器看到当前目标、当前查询、本任务最近两条证据原文、来源和新分段。写作器才重新看完整原题。这样做需要规划器把约束写进各目标。若拆解漏掉关键条件，阅读器不会自动补回它。这是下一轮重点观察项。

~~~text
pending    收到有效观察后，根据状态进入下面的分支
more       还有缺口，可继续阅读
conflict   出现矛盾，可以继续找证据，保留冲突标志
enough     有选中原文，且没有历史冲突，停止调度这个目标
conflict_pending  曾经冲突，后来又说足够，停止调度并保留缺口
stalled    连续两次没有新证据且仍要求继续，暂停这个目标
exhausted  没有新候选，也没有待打开的结果，停止这个目标
~~~

[Task.observe 和 Task.rewrite](../../research/agent.py) 处理单任务状态，`_explore` 只调度还可执行的目标。固定组维持原查询，优先阅读尝试次数少的目标。自适应组还会考虑冲突、尚未覆盖的词和查询改写。重复查询或明显切换到其他目标时保留原查询并记原因。这里依赖规范化后的查询和原题中显式分配的英文专名等线索，对中文同义词和合法的跨实体比较可能误判。没有禁止追查首次出现的新实体。

写作后，任务仍需有被实际引用的证据才算没有缺口。没有结论记 `insufficient`，有结论但存在缺口记 `partial`，其余为 `draft`。即使是 draft，也只表示程序层面通过，仍需人工查证。

## 5. 怎样自己复现

在副本根目录运行下列命令。Python 3.13.5 已验证。每次回放换一个新的输出目录，防止覆盖记录。前三个脚本都禁用套接字。第一条只使用两段实际阅读窗口，第二条使用完整九份固定文档，要求本地具备 `artifacts/my-lab` 的九个 Markdown 文件。随附的本地复现包已包含这些公开快照。

~~~powershell
python -B -I -S tests/replay_research_failure.py --output artifacts/my-demo-mini
python -B -I -S tests/replay_research_failure.py --cache artifacts/my-lab --output artifacts/my-demo-full
python -B -I -S tests/probe_research_schedule.py --output artifacts/my-demo-schedule
python -B -S -m unittest discover -s tests -p "test_research*.py"
python -B -S -m research.trial
~~~

[录制回放](../../tests/replay_research_failure.py) 先逐项核对问题、目标、检索词、来源、分段内容和响应摘要，随后才把历史响应交给当前实现。新提示下模型是否仍会生成这些响应未知。回放以 `end_of_recording` 停止，禁止编造第四次响应。

- **真实记录回放。** [修复前](results/observation-v11/before.json) 和 [修复后](results/observation-v11/after.json) 都使用九份文档。落库的两个片段覆盖两条参考句。当前四个目标为 more、more、pending、pending。没有完成报告，没有给模型打分。
- **控制器故障注入。** 在第二条命令里指定 `--strategy adaptive` 并更换输出目录，使用同一批固定组回包，[两个跨任务改写](results/observation-v11/injected.json) 被拦截。真实自适应组没有运行。
- **独立的合成例子。** [调度脚本](../../tests/probe_research_schedule.py) 给两个策略相同的两问题场景和确定性回答规则。`--project` 可以指向旧版根目录复核旧逻辑。固定组 [旧序列](results/observation-v11/schedule-before.json) 为 T1 → T2 → T1 → T2，[新序列](results/observation-v11/schedule-after.json) 为 T1 → T2 → T2。计入规划和写作后模拟请求从 6 次变成 5 次。自适应组前后均为 5 次。不能据此承诺真实成本降低。
- **软件检查。** 新增 [26 项测试](../../tests/test_research_observations.py)，研究模块 63 项包含在全仓 437 项之中。24 道固定题 × 3 档阅读预算 × 4 个检索策略得到 288 条离线结果。逐题文件与 [旧存档](results/sliding/paired.jsonl) 逐字节一致。仅证明这些负载没有出现检索回退。另有工作台 24 项浏览器状态检查，无真人反馈。

## 6. 下一轮真实对照的建议方案，尚未执行

[trial.py](../../research/trial.py) 无参数只打印估算。[参数和输入摘要](results/observation-v11/rerun-estimate.json) 已留存。与 [首轮计划](pilot.md) 相比，本次让两组共享一份通过校验的目标清单，避免分别规划造成额外差异。仅共享目标与查询，每侧单独保存运行标识、阅读历史、证据和账本。问题、模型、公开资料库、每组四次阅读上限一致。两组差异仍包括调度优先级、检索权重、查询改写，无法从一次对比归因给其中单一机制。

1. **阶段一，只做 frame-02。** 一次规划限 30 秒、4,000 预算单位。plan 和 adaptive 每组 150 秒、60,000 单位，最多四次阅读和一次综合。各侧预留一次写作、23,000 单位和 20 秒。先看规划是否覆盖两问、有没有多余实现细节和目标漂移。两侧均需产出含引用的 draft 才能进入下一阶段。核对 LangGraph 是否从中断处恢复，以及 Pydantic AI 的模型和工具调用是否都成为持久活动，不得把文档没提的实现方式写成事实。
2. **阶段二，人工检查通过、获得相应授权后单独启动。** frame-10 检查委派机制能否按项目找到对应来源。unknown-003 检查缺资料时是否明确保留不确定性，不能给出文档未规定的精确毫秒数。执行入口会重新验证阶段一计划、输入摘要、输出和账本。语义审核由人进行，不会由程序自动推断。
3. **统一停止规则。** 权限、接口、模型身份、用量、超时、无效控制或引用异常立即停，不换模型、不重试、不补跑、不连接 Serper 或 Jina。超长有效备注可警告后继续。每组单独记录引用数、遗漏证据、改词拦截、有效回包、耗时和费用。任何失败都保留原始目录，不能只挑成功样本。三对样本只够验证执行与定位问题。

2026-12-13 查阅 [阿里云百炼 qwen3.8-flash 北京站价格](https://help.aliyun.com/zh/model-studio/qwen3-8-flash)，普通输入每百万 token 0.8 元，输出 2.7 元。按更高的输出单价估算，不依赖赠送或缓存折扣。每题最多 11 次模型请求、124,000 预算单位，估算 0.3348 元。另两题最多 22 次、0.6696 元，三题最多 33 次、1.0044 元。建议**第一阶段不超过 0.35 元，两阶段累计不超过 1.05 元**。后一项已经包含前一项。实际花费按模型返回的输入和输出用量分别计算，再对照账单。程序按输入估算与输出上限准入，不能替代供应商账户级金额硬限额。真实运行前重新核价，只有获得新的明确授权后才启动。
