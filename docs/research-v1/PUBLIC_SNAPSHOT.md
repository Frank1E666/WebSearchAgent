# 公开版如何核验

## 哪些结论可以独立复查

- 用 `python -B -X utf8 -S scripts/check_evidence.py` 从逐题记录复算首页数据，并检查两处开发题的 ID、选段是否全覆盖的判定和留出题的逐题字符限制。
- 用 `python -B -X utf8 -S scripts/verify_retention.py` 检查归档哈希、片段位置、字符数及配对统计。55,010 行包括重复测量和无答案对照。
- 按[原始资料复算说明](retention/reproduce.md)准备指定版本的公开文档和 Parquet 后，可以从原始标注独立算分，也可以重跑两阶段的选段、摘录和打分。脚本先核对冻结代码包的提交标识及每个文件的 SHA-256。
- [依赖升级工具](../../upgrade_review/README.md)可单独运行。Starlette 的上游变更用于回放，项目范围是分析工具和回归检查。

## 哪些资料留在本机

这是从研究分支选取的公开快照。文档和索引中的短提交号对应原始实验。为避免公开私有过程文件，公开 Git 历史没有包含这些本地对象。复跑需要的原始算法和辅助文件随 [frozen](../../frozen) 的两个限选包提供。包内包含先前发布的 Python 文档快照及[授权文本](../../data/web_reading_dev_v2/snapshots/python_license.txt)，不含外部问答数据集原文或模型权重。

历史模型实验只保留回放需要的结构化片段和统计信息。公开的拒绝请求样例仅以摘要校验规范化参数，不保留请求正文、提供商 ID 或精确审计时间。旧版本验证记录中的文件摘要用于标识本地实验输入，脱敏后的文件摘要见[公开字段 public_sha256](results/provider-v12/verification.json)。缺失用量与零用量分开统计。未完成的实验没有配对答案得分。

## 来源与使用范围

- HotpotQA 与 2WikiMultihopQA 的固定来源和版本见[输入清单](retention/inputs.json)。公开复核材料以题号、候选序号、文本位置和分数为主。请遵守上游数据使用条款。
- 回放所用的两处公开 README 节选来自 [LangGraph](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/README.md) 和 [Pydantic AI](https://github.com/pydantic/pydantic-ai/blob/59aacf86c534c86e7b11979978acd668c672761f/README.md)。附 [LangGraph MIT 许可](../../tests/fixtures/research1212/langgraph.LICENSE) 和 [Pydantic AI MIT 许可](../../tests/fixtures/research1212/pydantic.LICENSE)。
- 离线模式不发送资料。运行联网功能前请确认数据可发送给相应服务，私有资料、密钥和运行目录不应提交。
