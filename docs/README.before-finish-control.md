# WebSearchAgent：受控运行、可回溯证据与真实网页评测

2026-12-07 原生 Function Calling 真实试跑已结束并按异常关闭：实际尝试2/9个任务，0个最终模型答案；001的chunk在已有核心证据后继续阅读，用满24次调用，chunk_recall随后生成超限的 `context_chars=400`（schema上限200），执行器在Recall派发前拒绝并停止整批。prefix与第二阶段均未运行，没有修复重跑、模型切换或旧协议回退。

本轮 **31 次真实调用 / 31 份完整SDK响应**，6次Main均返回原生tool_calls，真实消息交换已验证；但任务完成与参数遵循仍失败，不能宣称策略胜负或准确率提升。输入75675、输出3553 token，官方原价折算 **0.0701331元**，保守估算0.2139156元，实付账单未核验。本轮未修改求解代码，执行源码与此前261项通过测试的版本一致。

先看 [本轮结果、失败原理和下一步](artifacts/nativerun1207/RESULTS.zh-CN.md) · [独立助手复核](artifacts/nativerun1207/assistant_review_s1.md) · [汇总](artifacts/nativerun1207/summary.json) · [停止决定](artifacts/nativerun1207/stop_decision.json) · [原始档案](artifacts/nativerun1207/raw-stage1.zip) · [保留核验](artifacts/nativerun1207/preservation-final.json)。旧记录和原比赛代码保留，[本轮前README](artifacts/nativerun1207/README.before-live.md)单独保存。

以下保留此前离线改进与真实运行历史；过去的“待授权”仅描述当时状态。

2026-12-07 最新离线改进：主循环接入原生 Function Calling，每次请求保留完整 SDK 解码响应和账本关联；原生工具调用与返回消息按 call ID 配对，严格检查 finish_reason、工具参数、实际执行和最终引用。正常运行入口和评测 CLI 默认 native，旧 XML 仅作为显式 legacy 回放，出错时不自动回退。

**261 项断网 CPU 测试、11 个真实记录回放与故障场景、3题×3组断网流程全部通过；本轮真实模型调用 0、API 新费用 0。** 两次缺标签原文仍被拒绝；原生正控使用明确标注的合成 SDK 包络，不能据此宣称供应商兼容或准确率提高。下一轮真实协议与阅读策略对照仍待新的≤5元授权。

先读 [原生工具调用与响应记录说明](docs/原生工具调用与响应记录说明.md)，包含消息结构、执行流程、真实失败解释、代码阅读顺序和复跑方案。回执：[软件测试](artifacts/native1207/tests-final/receipt.json) · [11场景回放](artifacts/native1207/replay-final/comparison.json) · [断网流程](artifacts/native1207/smoke-native/summary.json) · [文件保留核验](artifacts/native1207/preservation.json) · [本轮汇总](artifacts/native1207/summary.json)。修改前完整备份位于 `../backup/native-function-pre-20261207/`，另保留 [修改前README](docs/README.before-native-function.md)。

以下保留此前真实运行和离线修改记录，历史结论不改写。

2026-12-07 最新真实试跑已停止：第一阶段 chunk 正确完成 001 题并通过两条引用校验；chunk_recall 第一条工具请求缺结束标签，新执行器当场停止，0 次工具派发、错误后 0 次额外 API。prefix 与第二阶段未运行，不能称已完成三题三组对照，也不能评价 Recall 收益。

本轮共 8 次 API，输入 13949 / 输出 857 token，官方原价折算约 0.01347 元（实付未核验），保守估算约 0.03998 元。付费前收紧评测异常停止条件，218 项 CPU 检查通过。完整资料：[本轮结果与失败解释](artifacts/actrun1207/RESULTS.zh-CN.md) · [独立助手复核](artifacts/actrun1207/assistant_review_s1.md) · [汇总](artifacts/actrun1207/summary.json)。本轮已关闭，未重试、换模型或追加实验；源码与旧结果均保留。

以下为此前离线修复与试跑历史。

2026-12-07 最新离线修复：工具动作必须完整且唯一，执行器独立记录实际返回的来源，最终引用必须来自本任务已返回的证据。缺工具结束标签立即停止；未读取网页却作答、真实读取后伪造引文都会拒绝。批量评测不会因为执行器停止结果是合法 JSON 而继续付费调用。

**212 项 CPU 测试通过，6 个档案回放场景通过，3 题 × 3 组断网流程通过；本轮真实模型调用为 0。** 阅读 [动作执行与引用校验修复说明](docs/动作执行与引用校验修复说明.md)，包含真实故障链、流程图、代码阅读顺序、边界及待确认的两阶段复跑方案（≤5 元）。来源校验不等于答案语义正确；本轮没有新的模型质量结论。

回执：[软件测试](artifacts/actfix1207/tests-02/receipt.json) · [断网流程](artifacts/actfix1207/smoke/summary.json) · [原文件核验](artifacts/actfix1207/preservation.json) · [本轮汇总](artifacts/actfix1207/summary.json) · [修改前 README](docs/README.before-action-grounding.md)。完整本轮前备份在 `../backup/action-grounding-pre-20261207/`，只修改改进副本。

以下保留此前真实试跑和修复历史。

2026-12-07 真实复跑：本轮第一阶段完成3/9个计划任务，发现prefix中间工具请求缺结束标签且随后伪造引文，已按门槛停止第二阶段。两分块组回答有来源支撑，真实验证了一次JSON围栏解析；Recall未使用。16次API调用按原价折算约0.0272元，未核验实付账单。付款前177项CPU检查通过。详见 [本轮结果、失败链与下一步](artifacts/rwr1207/RESULTS.zh-CN.md)。



以下为此前离线修复记录。



2026-12-07 更新：根据真实试跑失败完成输入单位/输出 token 分离、JSON 围栏解析、证据标注 v2、无进展检测及结构化停止。**176 项 CPU 测试通过**；3 题 × 3 组断网流程通过；本轮真实模型调用为 0。先读 [真实试跑问题修复与复跑方案](docs/真实试跑问题修复与复跑方案.md)，包含原理图、真实失败对照、阅读顺序和待授权的 ≤5 元复跑方案。



上一轮真实模型只运行了001的三个组；003/018未执行。两个分块组答出了核心事实，但有协议、覆盖评分及表述边界问题，不能称三题对照已完成。本轮回放证明旧回复可正确处理、已知重复循环能提前停止，尚未证明新模型质量收益。



资料入口：[原始真实试跑](artifacts/rwp1207/RESULTS.zh-CN.md) · [v2标注复核](artifacts/fix1207/annotation-review.md) · [软件测试回执](artifacts/fix1207/tests-03/receipt.json) · [断网流程回执](artifacts/fix1207/smoke-final/summary.json) · [原始文件保留校验](artifacts/fix1207/preservation.json) · [本轮前README](docs/README.before-pilot-repair.md)。完整备份在 `../backup/pilot-repair-pre-20261207/`，v1、旧代码和实验均保留。



```powershell

& 'C:/Users/98341/miniconda3/python.exe' -B scripts/run_realweb_eval.py --mode validate --output artifacts/my-realweb-validate

& 'C:/Users/98341/miniconda3/python.exe' -B scripts/run_realweb_eval.py --mode smoke --output artifacts/my-realweb-smoke

```



默认使用 `web_reading_dev_v2`；验证不调用模型，`smoke` 强制断网。真实调用需要新的本轮授权和明确的 `live` 参数。旧阅读输入配置迁移为 `VISIT_MAX_INPUT_UNITS` / `VISIT_MAX_TOTAL_INPUT_UNITS`；发现旧名字会明确报错，配置不静默迁移。当前 `.env` 未修改。开发集最初设计见 [真实网页评测说明](docs/真实网页开发集与三组评测说明.md)。以下为12月6日历史能力与当时结果，不代表本轮新测量。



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
