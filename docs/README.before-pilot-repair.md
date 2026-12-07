# WebSearchAgent：受控运行、可回溯证据与真实网页评测

2026-12-07：新增 [真实网页开发集与三组评测说明](docs/真实网页开发集与三组评测说明.md)。8 份冻结官方网页、20 道开发题、25 条逐字证据，三组统一预算的阅读对照复用真实 Agent 循环。128 项 CPU 测试通过；60 次断网脚本替身运行完成，真实模型质量评测尚未执行，不能据此声称准确率提升。

资料入口：[标注与局限](data/web_reading_dev_v1/annotation_notes.md) · [独立助手复核](data/web_reading_dev_v1/review.json) · [离线流程回执](artifacts/realweb-eval-20261207/smoke-01/summary.json) · [上一版 README](docs/README.before-realweb-eval.md)。本轮前完整备份在 `../backup/realweb-eval-pre-20261207/`；旧代码和实验结果仍保留。

```powershell
& 'C:/Users/98341/miniconda3/python.exe' -B scripts/run_realweb_eval.py --mode validate --output artifacts/my-realweb-validate
& 'C:/Users/98341/miniconda3/python.exe' -B scripts/run_realweb_eval.py --mode smoke --output artifacts/my-realweb-smoke
```

默认验证不调用模型；`smoke` 强制断网。真实调用需要单独的本轮预算授权和明确的 `live` 参数。完整使用方法、默认限制与评分边界见上面的说明。以下保留上一阶段的实现与结果，避免把离线软件验证混同真实质量实验。

2026-12-06 更新。工作发生在改进副本，原比赛项目与此前实验均保留。

**先读 [运行预算与证据召回说明](docs/运行预算与证据召回说明.md)**：包含整体流程、预算预留/结算、超时语义、Recall 原理、代码阅读顺序和实验边界。

当前能力：

- Planner、Checker、主模型、Scratchpad、Visit、Search/Fetch 与重试共用任务级账本。
- 锁内检查与预留防止并发超额准入；供应商 usage 可用时对账，不明用量保留估算。
- 截止时间/取消信号阻止后续调用；已返回内容和在途调用的记录继续保留。
- 长网页按块阅读，保存 Jina 原文快照、精确引用、覆盖状态和中断检查点。
- 证据 ID 绑定任务、URL、版本和字符位置；Recall 支持目录与正文分页，历史裁剪后可读旧快照。
- Scratchpad 保留结构化引用，来源材料与模型摘要处于 user 数据消息，system 规则保持不变。

验证结果：

- [本轮基线](artifacts/runtime-recall-20261206/baseline/receipt.json)：57/57。
- [最终软件测试](artifacts/runtime-recall-20261206/validation-final/receipt.json)：99/99，无跳过，网络保护下执行。
- [旧版与新版对照](artifacts/runtime-recall-20261206/comparison-final-v2/comparison.md)：13/13 检查。HTTP504后的新增请求1→0；共享请求上限4时旧版11次、新版4次停止；裁剪后新版可恢复原文且没有重新抓网页。
- Recall 场景总外部调用18→24，本轮未证明节省成本。所有回复为脚本替身，不是模型质量评测。
- [长网页组件回归](artifacts/runtime-recall-20261206/longread-regression/comparison.md)：之前8页合成数据的结果保持一致。
- [保留校验](artifacts/runtime-recall-20261206/preservation.json)：最初原项目42文件、此前产物与配置106文件均未变。本轮前148文件已完整备份并核验。

离线运行：

```powershell
& 'C:/Users/98341/miniconda3/python.exe' -B scripts/run_offline_tests.py --output artifacts/my-runtime-check
& 'C:/Users/98341/miniconda3/python.exe' -B scripts/compare_runtime_recall_offline.py --output artifacts/my-runtime-comparison
```

对照输出请使用新目录。在线入口仍为 app.py/run_local.py，会调用真实服务，本轮没有运行。任务配置在 [.env.example](.env.example)，真实 .env 没有改动。

当前边界：输入计数是文本大小估算，实际回执再按 provider token 对账，不是货币硬封顶；Search/Fetch只统计调用数。在途请求不保证外部撤销或退款。Recall只读取已登记引用，不保证找回未抽取事实，也不证明引用支持结论。保存的是Jina返回文本，不是浏览器完整DOM。当前没有自动任务恢复或SQL队列，没有非SSE TCP断开监听。

历史资料：[12月5日README](docs/README.before-runtime-recall.md) · [长网页说明](docs/长网页阅读改进说明.md) · [最初项目说明](docs/README.before-longread.md)。旧资料的代码行号与“未实现Recall”等描述属于对应旧版。
