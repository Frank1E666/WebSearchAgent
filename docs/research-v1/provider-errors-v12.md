# 一次 HTTP 400，如何判断该查账号还是查代码

[交互讲解](provider-errors-v12.html) · [脱敏失败样例](../../tests/fixtures/research1213/frame-02-arrearage.json) · [旧代码回放](results/provider-v12/before.json) · [新代码回放](results/provider-v12/after.json) · [预算](results/provider-v12/budget.json) · [验证记录](results/provider-v12/verification.json)

2026 年 12 月 13 日，`frame-02` 要对比两种阅读策略。它们依赖同一份计划。实际运行在第一个规划请求就停止了，两个阅读器都未启动。百炼审计显示 HTTP 400 和业务码 `Arrearage`，应先核对账号和计费状态。就这一条记录，无法得知具体欠费金额、最终扣款或当前账号状态。

## 1　我们手里到底有什么

**原始本地记录。** 服务拒绝了 `research_plan`。V1.1 账本的 `stop_reason` 还能读到 `model_BadRequestError_400`，请求文件的 `error` 却只剩 `ProtocolError`，里面的状态码和请求 ID 都是 `null`。那次没有可解析的计划，也没有用量回执。

**单独保存的百炼审计节选。** 条目写明 `Arrearage`。公开样例省略了时间、请求正文和所有上游 ID。当时在该时间段中只匹配到这一个模型和状态相符的请求。时间、模型和状态能相互印证，无法做完整 ID 的精确关联。

**本轮离线回放。** 程序重新构造规划请求，移除动态超时后，对规范化参数的 SHA-256 与历史值做比较。让本地替身抛出带已知状态码和业务码的异常。旧代码再次丢失字段，新代码留下 `BadRequestError / 400 / Arrearage / billing`。完整的历史 Request ID 仍为空，公开数据省略了历史审计尾号。没有原始 HTTP 错误报文，不能声称重放了原始网络字节。

## 2　沿一笔调用走一遍

1. [trial.py 的 generate_plan](../../research/trial.py#L45) 建立一次规划预算，允许一次请求、4,000 个估算单位、30 秒。[policy.py 的 ask](../../research/policy.py#L173) 构造消息，进入共享请求函数。
2. [run_context.py 的 external_call](../../run_context.py#L192) 先检查预算和截止时间。获准后生成本地 `request_id`，格式为 `运行编号:序号`，在 `run.json` 写入 `in_flight`。程序会在发请求前保存用于推理的消息和参数。
3. [runtime.py 的 client](../../research/runtime.py#L34) 接住 SDK 异常。旧版在这里拼出通用字符串。V1.2 用 [ProviderError](../../model_errors.py#L85) 提取允许落盘的字段，在异常离开 SDK 边界前完成分类。上游 Request ID 优先取 SDK 的 `request_id`，然后查指定响应头、结构化错误字段和已缓冲 JSON。某些 SDK 只保留内层 `error`，外层同级的 `request_id` 还能从已缓存内容里取出。若字节已丢弃，就保留已知信息。
4. [model_requests.py](../../model_requests.py#L150) 把诊断写进 `model_responses/*.json` 的 `error`，再向外抛出异常。这里的 `error.request_id` 对应账本里的 `calls[i].provider_request_id`。本地流水号、模型回答 ID、上游请求 ID 互不替代。错误处理不会把完整报错、授权头、API Key 或响应头集合写入文件。原有请求消息和正常模型回答仍会保留，分享前应检查其中的业务数据。
5. [run_context.py 的 _settle](../../run_context.py#L261) 在锁内把这一笔从在途状态转成已知用量或未知预留。`outcome` 解释调用如何结束，`status` 说明是否有用量可结算。服务拒绝时可以同时出现 `outcome=failed` 与 `status=usage_unknown`。
6. [trial.py 的 run_stage](../../research/trial.py#L97) 在正常退出或异常返回时汇总已产生的账本。阶段目录里的 `budget.json` 允许描述不完整的运行。只有顺利走完，才会生成 `receipt.json`。第二阶段的原有验收条件仍然生效。若进程被强制终止，可能来不及写阶段汇总，下面的只读命令可从现存账本重新计算。

## 3　同为失败，应该分别查什么

- 碰到 `Arrearage`，归到 `billing`。单独的 HTTP 400 只说明请求被拒，缺少业务码时标为 `bad_request`，不能据此推断欠费。没有分类字段的历史账本保留 `unclassified`。
- `authentication` 对应认证问题，`permission` 对应授权问题。`quota` 和 `rate_limit` 分开统计。`context_length` 指明输入长度问题。
- `timeout`、`connection`、`rate_limit`、`server` 可能是临时故障。`retryable` 仅供判断。本轮和当前试验路径均不重试，SDK 设置 `max_retries=0`。超时后的请求可能已到达服务商。
- 本地截止时间归为 `deadline`，本地额度拦截归为 `budget`。请求被本地拦下时不会多产生一条服务调用。
- 收到回答后的 JSON、结构或引用错误归为 `protocol`。用量字段检查失败归为 `usage`。两者都停止继续生成。无法信任的计数保留额度，结构有效但不符合预期的模型名称保留用量并暂停计价。

## 4　三个例子看懂预算

`occupied_units = known_usage_tokens + unknown_reserved_units + in_flight_reserved_units`

这条式子统计模型调用对本地预算的占用。一次请求在任一时刻只属于其中一项。`accounted_tokens` 是旧版兼容字段，包含已结算的未知预留。在途预留单独计算。搜索和抓取不参加模型费用换算。

**[本次历史拒绝](results/provider-v12/v11-usage.json)**　950 个输入估算单位来自消息 UTF-8 字节数加每条消息的格式开销，输出上限是 800 token。程序保留 1,750 个单位，规划额度还余 2,250 个单位。本次没有使用第二次调用的权限。按项目配置的较高单价折算，1,750 × 2.7 ÷ 1,000,000 = 0.004725 元。它是预留的参考价值，真实总用量、总费用估计和实付金额均保持 `null`。

**[上次三个真实回包](results/provider-v12/v1-usage.json)**　规划 370、阅读 843、阅读 1,110，合计 2,323 token。最后一步因备注超过当时的长度限制而停止。输入 1,886、输出 437，按项目冻结的单价计算得到 (1,886 × 0.8 + 437 × 2.7) ÷ 1,000,000 = 0.0026887 元。可估价，实付仍需账单核对。

**[合成的混合场景](results/provider-v12/mixed.json)**　规划返回 120 个 token，第一次阅读被拒，保留 1,236 + 550 个单位。两笔合计占用 1,906。已知部分估价为 0.000134 元，总费用估计保持空值。不能将第二笔记为零，也不能把第一笔最初预留的 1,750 再加一遍。

单价沿用这次实验配置，单位为元每百万 token。没有联网查价或核对最终账单。模型定价存在变化的可能，估算不能替代服务端费用限制。

## 5　自己复核

在项目根目录执行。第一行只从本地账本取数，可把目录换成旧的 `stage1` 或包含 `run.json` 的目录。第二行使用全新的输出目录，依赖随复现包提供的 9 份固定文档。第三行需要本机已装 OpenAI SDK 和 httpx，使用内存传输并禁止外部连接。第四行只用标准库运行研究模块测试。

~~~powershell
python -B -X utf8 -S -m research budget artifacts/my-v12-after/stage1
python -I -B -X utf8 -S tests/replay_arrearage.py --output artifacts/my-first-billing-replay
python -I -B -X utf8 tests/probe_provider_sdk.py --output artifacts/my-first-sdk-check
python -B -X utf8 -S -m unittest discover -s tests -p "test_research*.py"
~~~

[SDK 模拟检查](results/provider-v12/sdk-probe.json) 使用合成 ID，覆盖 SDK 响应头、与 error 同级的 ID、厂商响应头、非 JSON 服务异常、超时和断连。每个场景只在内存中模拟一次。完整仓库可用 `python -B scripts/run_offline_tests.py --output artifacts/my-offline-check` 重做全量检查。

仓库的 requirements.txt 约束 OpenAI SDK 1.x，上一轮真实运行使用 3.8.0。本机已有两套环境，分别跑了 [1.109.1](results/provider-v12/sdk-probe-1x.json) 与 [3.8.0](results/provider-v12/sdk-probe.json) 的六个相同场景，提取字段和分类均一致。另在 1.109.1 下重跑 15 项响应记录测试。它们属于重复核验，没有加到 454 项测试的总数里。没有更改依赖声明。

## 6　能得出什么结论

这次验证了错误字段传递、未知用量预留、失败停止和本地重算。首轮较长备注对应的 3 份历史响应也单独重放，2 个标注目标都能在证据库中找到。没有新模型回答，没有两份完整报告，无法比较阅读策略胜负。即使本地测试全部通过，也不能据此认定账号限制已经解除。
