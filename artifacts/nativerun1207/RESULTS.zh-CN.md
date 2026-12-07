# 2026-12-07：原生 Function Calling 真实试跑结果

本轮按用户新授权运行 `qwen3.8-flash` 原生 Function Calling，两阶段总上限5元。**第一阶段发生参数协议异常，整轮已关闭；第二阶段未运行。** 实际尝试2/9个任务，两个都由执行器停止，没有有效最终模型答案；其余7个任务未启动。

## 一、实际执行与费用

固定使用 `web_reading_dev_v2`，数据指纹 `4cd93d6a24e5493f553496e6c256ac4e8273c2a0032dda410079500572bc1d98`。第一阶段计划001×三组，顺序为 chunk → chunk_recall → prefix。模型、native协议、temperature=0、关闭思考和测试通过的源码均保持不变。每任务120000总token预算估算、24次模型请求、180秒；Main和Reader单次输出1024 token。

本轮仍是“给定冻结网页后的阅读与证据引用”评测，没有启用Planner、实时Search或Jina抓取。不能把它说成完整开放网络多跳问答结果。

- chunk：24次真实调用，65.33秒；输入60825、输出2900，共63725 token；原价折算0.05649元。
- chunk_recall：7次真实调用，18.79秒；输入14850、输出653，共15503 token；原价折算0.0136431元。
- 合计31次，输入75675、输出3553，共79228 token；原价折算 **0.0701331元**；全量按较高输出单价计的保守估算 **0.2139156元**。

价格在2026-12-07再次查阅[阿里云官方页面](https://help.aliyun.com/zh/model-studio/qwen3-8-flash)：北京输入0.8元/百万token，输出2.7元/百万token，未假设计缓存折扣。页面未显示可靠发布日期。**平台实付账单未核验，上述金额是API回执与原价的计算值。** 低于总预算不代表允许追加实验；本轮的停止回执已禁止重试、换模型、回退协议或继续第二阶段。

## 二、这次验证了原生调用的真实链路

31次真实调用均有完整SDK解码响应档案和一一对应的账本。6次Main全部返回 `finish_reason="tool_calls"`，工具请求位于 `message.tool_calls`；24次Reader和1次Scratchpad的结束原因为 `stop`。返回模型名、响应ID、请求ID和usage均已核验。

Visit的实际返回经 `role="tool"` 和 `tool_call_id` 进入下一轮请求；已完成的工具回执ID与执行事件一致。这是本轮新获得的真实接口证据，不再只是离线合成SDK包络。

但有一个参数不符合schema。因此应分别表述：原生接口及消息交换可以工作；模型生成的工具参数并非都合法。Function Calling不会自动保证任务完成，也不能替代本地参数检查。

## 三、chunk 为什么没答出来：已有答案证据，仍继续探索

001题询问 `asyncio.wait_for(aw, timeout)` 超时后如何处理aw，以及实际等待为什么可能超过timeout。第一次Visit已经返回了两个必要事实的原文：

1. 字符区间 `[23169,23229)`：超时会取消aw并抛出TimeoutError。
2. 字符区间 `[23288,23461)`：函数会等待future实际取消，因此总等待时间可能超过timeout；取消期间异常会传播。

以上是证据的中文概括；逐字英文与准确偏移保存在页面result.json中。独立助手复核确认这些内容已足以支持原题，而不是只出现在完整网页、从未交给主模型。

随后主模型没有输出最终答案，而是连续请求同一页面，goal依次扩大到函数签名、timeout=None、示例、其他timeout机制和调度粒度。共4次Visit开始：前三次各有5次Reader并正常返回；第4次内部完成4次Reader，在准备下一次时被24次全任务调用上限拦截。

```mermaid
flowchart LR
    A[Main 1 请求 Visit] --> B[Reader 5次：两条核心证据已找到]
    B --> C[Main 2 再读签名等：Reader 5次]
    C --> D[Main 3 再读示例等：Reader 5次]
    D --> E[Scratchpad 1次]
    E --> F[Main 4 再读其他timeout机制]
    F --> G[Reader完成4次；下一请求被调用预算拦截]
    G --> H[执行器停止；没有最终答案]
```

调用数为 `4 Main + 19 Reader + 1 Scratchpad = 24`。不是24次网页访问，也不是超出了24次上限。第四次Visit有中间证据落盘，但未完成一次正常工具返回。

现有无进展检测不能解决所有过度探索：它依据新增已读字符和新增证据区间判断。在第三次Visit中，`new_checked_characters=0`，但 `new_evidence_spans=5`，仍判为progress。这符合当前代码，却说明“找到了新的文本区间”与“解决问题所需的信息增加了”是不同指标。

这一观察支持改进终止决策、证据充分性判断和重复阅读复用；不能单凭这一次运行确定哪个改动一定提高成功率。

## 四、chunk_recall 为什么停止：400超过200

该组第一次Visit也已返回两个必要事实，5次Reader均成功。第二次Main给出真正的原生Recall调用，其参数原文是：

```json
{"evidence_id": "ev_1fb449b3b406c9b9b84ce927", "context_chars": 400}
```

该ID确实来自刚才返回的证据，不是假ID。问题在于请求中已发送的schema明确规定 `context_chars` 最大值为200。

```mermaid
flowchart LR
    A[Main请求Visit] --> B[5次Reader成功：证据已返回]
    B --> C[Main请求Recall：context_chars为400]
    C --> D[本地参数检查：最大200]
    D --> E[invalid_tool_arguments；不派发Recall]
    E --> F[关闭本轮；不启动prefix和第二阶段]
```

响应结束原因为 `tool_calls`，JSON也完整，不是缺标签或输出截断。执行器在工具派发前拒绝，Recall实际执行次数为0；此后没有任何新API请求。

这也说明JSON Schema告知模型的约束并不等于模型必然遵守。此处本地检查和异常停止发挥了作用，但不能把一次被正确阻止的非法调用算成模型完成任务。

## 五、一个统计口径问题需要另行修复

chunk第四次Visit的PageReader结果写了5个阅读尝试、`provider_usage_unknown_calls=1`。逐层核查后可以确定：第五个尝试在RunContext准入前就因调用预算不足被拦截，没有发给供应商、没有响应原文；4个已发出的Reader请求都有完整usage。

因此：

- 页面层的5个尝试不等于5次已计费API。
- 这个unknown计数不代表真实API用量丢失。
- 全任务账本中chunk为24次、本轮总计31次，31份usage全部已知。

自动审计的 `reader_usage_unknown`、`reader_request_failure` 以及第四次工具无returned告警保留在原报告，独立复核说明了它们与受控预算中断的关系，未改写原始记录。下一轮应区分attempted/admitted/completed，避免页面层指标误导成本分析。

## 六、与旧结果能比较什么

旧的 rwr1207 曾缺工具结束标签后跳过执行并继续回答；actrun1207已在第一次缺标签时停止。本轮获得真实原生tool_calls和完整结束原因，能够定位到具体参数越界，而不是只有正文。

旧actrun1207的chunk曾用7次调用得到有效答案；本轮chunk用了24次但没有答案。这是必须保留的失败事实。由于工具协议、提示和实际模型输出均有变化，且样本只有一题的一次运行，不能据此推断原生Function Calling导致性能下降，也不能说项目准确率已经提高。

本轮没有prefix结果，没有003或018结果，也没有真正执行Recall。因此没有有效的三组完整配对对照，不能得出阅读策略胜负、Recall收益或总体准确率。

## 七、建议下一轮先做的离线工作

1. **证据充分后如何结束。** 从问题建立必要信息清单，把每项已有的原文证据映射进去；在已有信息足够时进入最终答案与引用验证。清单来自问题本身，不给求解器开发集gold标注。预算调度也应为最终回答保留空间，避免全被探索消耗。
2. **限制重复阅读的价值判断。** 同一快照和重叠内容优先复用已有阅读结果；区分新增片段与新增的答题信息。用本轮前三次Visit的记录构造回归，特别覆盖“零新增已读字符但新增旁支片段”的情形。
3. **简化Recall的可生成参数。** 考虑由执行器控制上下文扩展上限，让模型选择有限的阅读模式；保留原400越界样例，验证新接口和本地约束的一致性。此方案尚未实现，不能用静默修改本轮参数来补造成功结果。
4. **统一尝试数、真实调用数与未知用量。** 被准入拒绝的阅读尝试单独计数，不混入实际供应商请求的unknown usage。

本轮只执行和分析批准的试验，没有修改求解代码，也没有修复后追加付费运行。

## 八、结果入口和保全

- [本轮汇总](summary.json)、[第一阶段最终门槛](s1_final_gate.json)、[停止决定](stop_decision.json)。
- [独立助手复核](assistant_review_s1.md)及[结构化复核](assistant_review_s1.json)，不是人工盲评。
- [chunk完整记录](s1/runs/webdev_001__chunk/record.json)、[chunk_recall完整记录](s1/runs/webdev_001__chunk_recall/record.json)。
- [实际执行源码](source-executed.zip)、[第一阶段原始档案67文件](raw-stage1.zip)、[逐文件SHA](raw-stage1-sha256.json)、[保留核验](preservation-final.json)。

本轮原始档案、旧实验和比赛原代码均保留；README只在开头增加本轮结果，旧段落不改写。第二阶段目录不存在，没有待执行的模型请求。
