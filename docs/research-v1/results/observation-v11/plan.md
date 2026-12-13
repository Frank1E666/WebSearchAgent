# frame-02 离线回归预案 · 2026-12-13

本次只排查阅读协议、证据入库和任务状态。基线来自 a50531a 的真实中断。原实验在固定组首次运行中停止，动态组未运行。旧存档包含全部原请求、回包、原文快照、完整运行账本。给测试使用的 [脱敏节选](../../../../tests/fixtures/research1212/frame-02.json) 只保留三个响应正文、原始用量、结束原因、窗口与校验信息。窗口来自 [LangGraph](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/README.md) 和 [Pydantic AI](https://github.com/pydantic/pydantic-ai/blob/59aacf86c534c86e7b11979978acd668c672761f/README.md) 的固定版本，来源和哈希见 [文档清单](../../../../data/research_v1/frameworks.json)。

1. 修改前，使用真实回包与 9 份快照重放。预先冻结的两个参考句中，入库证据只覆盖第一个，停止原因 invalid_observation。见 [基线回执](before.json)。
2. 修改后，按相同次序重放这三个响应，校验问题、目标、检索词、来源、完整分段内容。更换系统提示词后原模型会输出什么，离线回放无法回答。预期可复查两条精确引文，原 359 字符说明留在回包并标记超限，控制状态仍为 more。录制结束即停，不补造后续响应。
3. 另用该组固定策略回包对动态策略的控制逻辑做故障注入，只检查两次跨任务改写是否被阻止。不得将其视为真实动态输出或独立样本。用模拟响应检查报告、引用来源和状态转换。
4. 控制错误必须保留原始响应与已定位的待查片段，且阻止后续调用和报告。覆盖段号越界、重复、错误状态、无依据的完成声明、无效后续查询、冲突、回退到已完成目标及证据篡改。既有全仓测试和冻结文档检索结果不能倒退。

所有离线结果单列，不计算模型正确率。单次运行需独立新目录。默认使用两个原始窗口，附加 --cache artifacts/my-lab 时使用经 SHA-256 验证的 9 份文档。

~~~powershell
python -I -S -B tests/replay_research_failure.py --output artifacts/my-replay-01
~~~
