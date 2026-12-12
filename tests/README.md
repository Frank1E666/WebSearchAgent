# 离线软件测试与失败回放

在仓库根目录使用 Python 运行。测试和 smoke 不读取 `.env`，无需 API Key；先安装 `requirements-test.txt`。`run_offline_tests.py` 在测试发现和执行期间阻断 Requests、HTTPX 与 socket/DNS，真实模型由受控替身替代。

```bash
python -m pip install -r requirements-test.txt
python -B scripts/run_offline_tests.py --output artifacts/my-tests
```

输出为 `tests.log` 和 `receipt.json`，包含测试总数、失败/错误/跳过数、网络保护状态及源码哈希。查看 [12 月 12 日验收记录](../docs/experiments/validation.json) 和 [12 月 7 日原始归档](../docs/publication/)。历史回执只代表对应源码版本。

## 测试覆盖什么

- 网页快照、分块与重叠、原文偏移、未读范围、抽取失败和中断记录。
- 任务级调用额度、输入估算与输出预留、服务商用量对账、并发准入、超时和最终回答预留。
- 原生工具请求与回执配对、参数与结束状态校验、完整 SDK 响应保存。
- 重复阅读、无进展循环、历史压缩后的证据 Recall，以及未知/越界参数拒绝。
- 最终证据 ID 的任务归属、已返回状态、快照哈希、原文回填和评测端独立重算。
- 固定网页开发集的哈希、标注边界、评分与两阶段验收。
- 归档路径迁移：更换检出目录后从当前仓库读取原始材料，同时拒绝越界路径；不修改原记录和哈希。

这些都是软件行为检查。正控中的合成答案、合成原生调用包络、预录 token 用量不是新真实模型结果，不能据此计算策略胜负或 API 成本收益。

## 复现最新引用失败回放

```bash
python -B scripts/replay_evidence_id_failure.py --output artifacts/my-evidence-replay
```

此脚本执行 7 个场景：原始逐字引用失败、新 schema 拒绝旧格式、合成合法 ID，以及未知 ID、跨任务 ID、未返回 ID、快照被改等变体。原始失败仍应失败；合成 ID 正控仅证明程序可以正确恢复原文。`comparison.json` 分别记录场景预期、输入来源、原始证据哈希与真实调用数。

此前问题也保留了独立回放入口：

```bash
python -B scripts/replay_reader_failures.py --output artifacts/my-reader-replay
python -B scripts/replay_action_failures.py --output artifacts/my-action-replay
python -B scripts/replay_native_failures.py --output artifacts/my-native-replay
python -B scripts/replay_finish_failures.py --output artifacts/my-finish-replay
```

每次使用新的输出目录，保留既有结果。必要材料位于 [fixtures](fixtures/) 和仓库的 `artifacts/`，原文件字节由 [保留清单](../docs/publication/retained-evidence-sha256.json) 记录；旧记录内的机器路径仅作为历史字段，不能直接用于访问另一台电脑。

## 检查开发集与三组完整流程

```bash
python -B scripts/run_realweb_eval.py --mode validate --output artifacts/my-data-check
python -B scripts/run_realweb_eval.py --mode smoke --case-id webdev_001 --case-id webdev_003 --case-id webdev_018 --output artifacts/my-smoke
```

`validate` 检查网页和标注，不调用模型。`smoke` 为三道题各执行 `prefix`、`chunk`、`chunk_recall`，共 9 个流程，强制断网并使用脚本回复；正常弃答可用于验证终止路径，不能视作正确回答了开发题。

完整的真实模型三组比较尚未完成。真实调用必须显式选择 `live` 并配置模型、价格和预算，不能用 smoke 替代真实阶段验收。

## 依赖未发布备份的历史对照

`scripts/compare_longread_offline.py` 与 `scripts/compare_runtime_recall_offline.py` 会加载旧版源码 ZIP；这些完整备份没有包含在公开仓库里。如果拥有对应备份，可通过脚本的 `--baseline` 参数显式指定。它们不属于“刚克隆即可复现”的以上测试入口，也不能在缺少基线时编造对照结果。
