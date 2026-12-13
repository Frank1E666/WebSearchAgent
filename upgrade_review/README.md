# WebSearchAgent · Python 依赖升级评审

[在线评审](https://websearchagent-review.wiolletagorica76.chatgpt.site/) · [运行证据](https://websearchagent-review.wiolletagorica76.chatgpt.site/#bench) · [两分钟试用](https://websearchagent-review.wiolletagorica76.chatgpt.site/#trial)

**当代码评审里只有一行依赖变动时，怎样发现调用方会在运行时失败？** 给出升级前后两份精确版本和 Python 文件，返回需要改动的行、条件风险、弃用项、官方原文与复查动作。网页可导出 Markdown。CLI 和 MCP 可以在本机使用同一套规则。浏览器不会运行输入源码，也不会将源码和文件名上传到反馈接口。

## 用一个问题读懂输出

把 `httpx==0.27.2` 换成 `httpx==0.28.1`，保留 `openai==1.30.5`。打开网页默认示例。先点第 7 行，再读下方依赖组合的证据。

- 业务代码直接向 `httpx.Client` 传入 `proxies`。HTTPX 移除了这个参数，单代理和多路由需要分别迁移。
- SDK 的依赖声明允许安装，但它的默认构造路径也转发了该参数。只有版本信息时给出条件风险，不虚构业务文件行号。自带同步 HTTP 客户端的对照可以构造成功。
- 三个锁定环境的 `uv pip check` 都通过。中间组同步与异步默认构造均失败。改用已验证的 SDK 1.55.3 组合后两者恢复，业务代码直接传旧参数仍失败。**这是指定版本的历史复现，不是推荐生产版本。** 详见 [运行记录](matrix.json)、[上游问题](https://github.com/openai/openai-python/issues/1915) 与 [修复说明](https://github.com/openai/openai-python/releases/tag/v1.55.3)。用例只构造并关闭客户端，没有验证线上请求。

## 怎么接入研发工作流

1. 离线构建时，[sources.py](sources.py) 按人工选择的位置读取 9 个上游版本文件。复用 WebSearchAgent 的 [EvidenceStore](../evidence_store.py)，按 SHA-256 和字符区间回查原文，产生有来源的 [15 个证据片段](sources.json)。更新前应对比快照哈希。审批时使用本地证据包，缺少所需证据 ID 时停止生成报告。
2. [engine.mjs](engine.mjs) 做轻量词法和作用域分析，识别别名、括号续行、局部覆盖、部分模型类型和直接继承的 HTTPX 构造转发。不会导入待检查项目。[review.mjs](review.mjs) 依据精确版本启用对应规则，返回文件、行号、证据和不在覆盖范围内的部分。
3. [cli.mjs](cli.mjs) 从标准输入接收 UTF-8 JSON。[mcp_server.py](mcp_server.py) 对外提供一个只读工具 `review_upgrade`，通过 stdio 接收内联数据，不接收本机路径指令，不执行用户代码。MCP 客户端如何处理源码仍受其自身策略约束。
4. 网页将评审和反馈分开。选择反馈后才提交枚举、数量和随机编号，内置样例与用户输入分开统计。编辑样例也属于用户输入，不能由此推断企业使用量。自愿参与的限时题另行分组，记录判断和用时，独立于离线定位指标。

```json
{
  "before": "httpx==0.27.2\nopenai==1.30.5",
  "after": "httpx==0.28.1\nopenai==1.30.5",
  "files": [{"name":"gateway.py","source":"import httpx\nhttpx.Client(proxies=url)"}]
}
```

保存为 UTF-8 的 `request.json`，在仓库根目录运行。将同一对象作为 MCP 工具参数也可。

```powershell
Get-Content -Raw -Encoding utf8 request.json | node upgrade_review/cli.mjs
```

## 验证口径

- [合成对照](first-run.json) 使用 [30 个独立构造的文件](holdout.json)，共 24 个标注点。逐行正则和静态分析都知道目标库。按文件、规则 ID、调用起始行严格匹配，逐行搜索命中 18、误报 18、漏报 6，F1 为 0.600。静态分析命中 23、误报 0、漏报 1，F1 为 0.979。去掉行号要求后，前者 F1 为 0.724，后者仍为 0.979，见 [宽松匹配](by-file.json)。没有与成熟类型检查工具做优劣比较。
- [已知故障回归](https://github.com/Kludex/starlette/pull/2526) 取自 Starlette PR 的父提交和合并提交。按同一 HTTPX 升级假设读取两份完整的 `starlette/testclient.py`。首版遗漏了 `super().__init__` 的参数转发。[改进前](starlette-initial.json) 两边均未命中。[改进后](starlette-fixed.json) 在原文件第 455 行定位到调用，上游删除 app 参数后告警消失。这是公开的第三方 PR，用于事后回归，不代表我们提交了该补丁，也未据此计算实际项目泛化率。
- [修改后重跑](regression.json) 保留原有 23/24。漏项仍为 `mirror_encoder.py` 第 6 行，中间变量绑定了 `sdk.Embedding`。不支持完整数据流、多继承分派、跨文件类型推导、依赖求解和任意版本语义。未命中返回 `inconclusive`，不能批准合并。
- 当前覆盖 HTTPX 0.27.2 → 0.28.1 的 app 与 proxies，OpenAI 0.28.1 → 1.30.5 的两类旧调用，Pydantic 1.10.13 → 2.7.4 的 BaseSettings、parse_obj 和模型 dict，共七类规则，另有一组 SDK 组合检查。后两种模型方法为弃用项。网页最多 40 个文件，512 KiB。该模块提供可接入 Agent 的确定性工具，网页本身不运行大模型或实时全网检索。

## 复跑

使用 Node.js 22+、Python 3.10+ 和 uv。以下命令均从仓库根目录运行，换一个新输出目录即可保留上轮结果。首次安装依赖和下载公开源码需要联网。构造实验使用锁定版本，探针不请求模型。

```powershell
$out = "artifacts/review-01"
New-Item -ItemType Directory -Path $out
node --test upgrade_review/engine.test.mjs upgrade_review/inheritance.test.mjs upgrade_review/review.test.mjs
node upgrade_review/benchmark.mjs upgrade_review/holdout.json "$out/strict.json"
node upgrade_review/sensitivity.mjs "$out/relaxed.json"
python -B -m upgrade_review.sources "$out/upstream" "$out/evidence.json"
python -B upgrade_review/replay_pr.py "$out/examples" "$out/starlette.json"
python -B upgrade_review/matrix.py "$out/envs" "$out/matrix.json"
```

宽松口径从首轮冻结记录重计，不运行新的检测。首轮引擎和失败回执保存在本地提交 `0ae8388`。MCP 测试使用独立环境，在 Windows 下可运行以下命令。其他系统将 Scripts/python.exe 换成 bin/python。

```powershell
uv venv --python 3.13 "$out/mcp"
uv pip install --python "$out/mcp/Scripts/python.exe" -r upgrade_review/requirements-mcp.txt
& "$out/mcp/Scripts/python.exe" -B upgrade_review/test_mcp_server.py -v
```

在支持 stdio 的客户端将 command 设为该环境 Python 的绝对路径，args 设为仅包含本项目 `upgrade_review/mcp_server.py` 绝对路径的数组。系统 PATH 需能找到 node。测试包括真实的初始化、工具发现、调用、参数拒绝和超时响应。
