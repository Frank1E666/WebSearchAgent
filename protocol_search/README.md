# 在 QUIC、HTTP/3 和 QPACK 规范中定位原文

给定一个开发问题，最多返回 5 个候选章节。原文、出处、字符区间与文件指纹一起保存。这个独立的离线检索器复用 WebSearchAgent 的证据存储，供读者核对规范，不生成答案。

## 复现

从仓库根目录使用 Python 3.10+，只依赖标准库。第一条命令从 RFC Editor 获取缺少的公开规范，校验 [8 个 SHA-256](sources.json)。已有同名文件发生变化会停止。缓存齐全后以下命令可离线执行。为保护归档，导出前请选一个尚未使用的文件名。

```console
python -m protocol_search fetch
python -m protocol_search search "QUIC 发生丢包时如何计算 PTO"
python -m protocol_search export WebSearchAgent-RFC.html
python -m protocol_search.report --output comparison.html
python -m protocol_search.benchmark --output quic-local.json
python -m protocol_search.benchmark --cases protocol_search/extension/cases.json --output extension-local.json
```

双击 comparison.html。左右对比同题的两份排序，点击候选打开同目录中的 WebSearchAgent-RFC.html。检索器也可以单独使用，内嵌规范全文及版权声明，检索不向远程发送问题。核对官方网页需联网。用户点击反馈后，记录只留在当前页面内存，手动导出时包含查询序号、策略、排名、章节、评价和响应时长，不记录输入文本。响应时长从检索显示起算到点击评价，不能当成人工节省时间。

命令行检索通过仓库的 EvidenceStore 登记候选，输出独立运行目录中的 result.json、evidence.json。字符区间为按 Unicode 码点计算的左闭右开区间，包含 UTF-8 文件头标记，读取时不要去 BOM。下载的引文对照的是发布版快照，未计入后续勘误。来源匹配与语义是否足以支持判断需要分开核验。

## 从同一组章节开始对照

索引将 8 份规范切出有正文的 546 节，父节不拼接子节。仅把问题文本传给排序器。评分器要求所有标注章节同时进入前 5 条结果，双节题只找到一节时全题记 0。检索用词项倒排表，BM25 的 k1 为 1.2、b 为 0.75。标题命中额外加权 1.35，117 条中英映射按最长匹配扩展，扩展词权重 0.78，原词权重 1。分数相同按固定的文档顺序排列。

| 问题集 | 字符串命中 | 英文 BM25 | 加标题 | 加标题与中英术语 |
| --- | ---: | ---: | ---: | ---: |
| [QUIC · 24 题](SOURCES.md) | 13 | 19 | 21 | 24 |
| [HTTP/3 与 QPACK · 16 题](extension/SOURCES.md) | 4 | 6 | 5 | 10 |
| 合计 40 题 | 17 | 25 | 26 | 34 |

- [预定方案](PLAN.md) 与排序器先于问题文件提交。两批问题由 AI 分别依据规范编写，未使用用户日志、人工双标或第三方模型裁判。第二批问题未用于调词表和排序权重。扩展检查触发了一次索引纠错，见下文。40 题中有 5 道双节题。两批有相同题号，复核时要同时注明组别。
- 逐题对比英文 BM25 与完整策略，25 题两侧找全，9 题新增，0 题丢失，6 题均未找全。[QUIC 明细](results.json) 和 [扩展明细](extension/results.json) 有全部前十名和缺失章节。纯中文无英文字母的 8 题由 0 变 4，带英文字符的 32 题由 25 变 30。英文基线无法直接处理中文语义，结果不应外推到通用检索或端到端问答。
- QUIC 的 Q10 同时需要判断握手确认和密钥丢弃。英文 BM25 只找到 RFC 9001 §4.1.2，完整策略在第 4 位补到 §4.9.2。扩展集 Q06 需要两个索引定义，两侧都找到 §3.2.6，却漏掉 §3.2.5。扩展集 Q05 单加标题时反而掉出前五。没有按失败样本调整权重。
- [初版 545 节快照](initial-545.json) 来自首次 24 题验收。后续核对原文字节时修正了文件开头 BOM 导致的字符偏移。扩展集标签检查又发现 RFC 9204 §2.2.3 “Invalid References” 被书目过滤器误删，现仅按完整书目标题排除。重新计算了两组的所有基线。24 题 × 4 种策略共 96 组的前五名完全相同，前十名有 2 组发生变化。初版文件来自提交 189c7e3，原始排序代码见 b5d6a88。

## 外部问题的单独检查

2026-12-12 从 quic-go/quic-go、cloudflare/quiche、aws/s2n-quic、mozilla/neqo 中筛选 2021-05-27 至 2025-12-31 的公开 Issue。两次检索在正文匹配 RFC Editor 与 IETF Datatracker 域名，去重后 56 条。按创建时间排序，限定首帖链接明确指向上述目标规范的单一数字章节、英文标题未泄露章节号等条件，保留 13 条。只用英文标题检索，按首帖引用章节是否入选前五计数。全部英文标题不触发中文扩展。

英文 BM25 找回 9/13，加标题后为 10/13。新增一条 [quic-go #3319](https://github.com/quic-go/quic-go/issues/3319)，RFC 9000 §8.1 从前五名之外进入第 5 位。[quic-go #3727](https://github.com/quic-go/quic-go/issues/3727)、[quic-go #4958](https://github.com/quic-go/quic-go/issues/4958) 和 [neqo #2577](https://github.com/mozilla/neqo/issues/2577) 都没找回原帖链接。标题可能信息不足，首帖链接也可能只提供背景。它们是弱标签，不能和合成题合算，更不能计为用户试用或问题已解决。

查看 [13 条原帖、逐项排名与筛选方法](public_issues/README.md)。`python -B -m protocol_search.public_issues` 通过 GitHub 公开 API 重建题目，核验标题、章节链接、输入文件与原始排名。默认的对照页只包含两组合成题。若要加入 Issue，重建成功后运行 `python -m protocol_search.report --probe artifacts/my-public-issues --output comparison-with-probe.html`。若要核验所有候选的引文与出处，执行 `python -m protocol_search.check_quotes --probe artifacts/my-public-issues`，结果见[快照核验记录](../docs/experiments/quote-check.json)。

## 单独复现长网页排序对照

`python -B scripts/reader_order.py` 使用仓库中 data/web_reading_dev_v2 的网页快照。对 16 道可答题运行真实 PageReader 调度，抽取接口用固定空结果替代。同分块、同上限下模拟按文档顺序读取，核对目标排序时每个实际请求的输入。每页最多读两块时，两侧各 32 次模拟读取，完整证据进入阅读器输入的题数为 7/16 与 14/16。输入大小按消息内容的 UTF-8 字节等估算，非 API 计费 token。没有执行答案生成或评估在线业务收益。
