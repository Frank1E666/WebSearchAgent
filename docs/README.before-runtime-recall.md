# WebSearchAgent：长网页阅读与证据保留改进副本

本轮日期：2026-12-05。原项目 `C:/Users/98341/PAI_EAS_submit/WebSearch_3_10` 保持不变，42 个文件在工作结束后再次核对 SHA-256。完整备份和清单位于本目录上一级的 `backup/`，包括原来的本地配置，均留在本机。

**先读 [原理与实现说明](docs/长网页阅读改进说明.md)。** 它包含流程图、逐段代码阅读顺序、预算口径和实验限制。

## 本轮结果

- 原版软件测试：34 项，32 通过、1 失败、1 错误。[原始回执](artifacts/validation-baseline/receipt.json)
- 新版软件测试：57 项全部通过，含真实 Agent 主循环与新 Visit 集成。[回执](artifacts/validation-final/receipt.json) · [完整日志](artifacts/validation-final/tests.log)
- 8 个合成网页的固定标记证据：原版 4/8，新版匹配估算额度 8/8；抽取调用 8 次与 43 次。新版仍明确报告 7 页 partial，不能把找到标记解释成读完全文。[最终对照](artifacts/offline-comparison-final/comparison.md)
- 充足预算组同样 8/8，78 次调用，8 页 complete。每份快照与输入一致，证据位置逐条核对。

这是软件行为与证据可见性对照，**不是模型准确率或线上费用提升**。没有真实模型调用、训练或新费用。

## 运行离线检查

在本目录打开 PowerShell：

```powershell
& 'C:/Users/98341/miniconda3/python.exe' -B scripts/run_offline_tests.py
& 'C:/Users/98341/miniconda3/python.exe' -B scripts/compare_longread_offline.py
```

命令阻断网络，不加载 .env。F5 默认配置也是离线测试；在线入口仍需真实服务并会消耗额度，本轮未运行。

## 代码入口

- `tool_visit.py`：保留原 Visit 工具入口，单次 SDK 调用、网页获取与阅读器集成。
- `page_reader.py`：快照、带小范围重叠的分块、关键词排序、精确引用验证、覆盖记录、预算和有界重试。
- `tests/test_page_reader.py`：核心 20 项边界测试。
- `tests/test_visit_pipeline.py`：真实派发和下一轮消息集成、下载失败、多网页独立记录。
- `scripts/compare_longread_offline.py`：从备份加载真实旧源码，与新实现做离线对照。

## 当前边界

预算默认使用 UTF-8 字节估算与消息封装预留，不是 Qwen 专用 tokenizer 或供应商金额硬上限；作用域为单网页阅读。保存的是 Jina 返回文本，不是原始 HTML。引用存在不等于支持结论。关键词排序与 128 字符重叠都不能保证所有语义被理解。原 Scratchpad 裁剪和历史压缩未改变，尚无自动 Recall 工具。

原项目说明保存在 [历史 README](docs/README.before-longread.md)，原测试说明保存在 [历史测试说明](docs/TESTS.before-longread.md)。历史说明不代表当前实现。
