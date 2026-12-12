# 证据在哪里丢失了？

[回到项目](../../README.md) · [下载离线演示](https://github.com/Frank1E666/WebSearchAgent/raw/refs/heads/main/docs/experiments/WebSearchAgent-demo.zip) · [断网验收记录](validation.json)

三项实验关注同一个问题。**需要的原文能否进入有限的候选集合？** 阅读器选的是文本块，RFC 检索器选的是章节，公开 Issue 的参考位置由发帖人提供。三组的标注和分母各自独立。

## 1. 长网页里，证据排在第几块？

[冻结数据](../../data/web_reading_dev_v2/) 包含 8 份 Python 官方文档、16 道可答题和 4 道不可答题。这里仅对可答题计分。共 25 段标注，每一道题的每段依据都必须完整出现在某次阅读输入里，跨块丢失或只读到一部分都不计。标注由 AI 辅助制作，尚未逐题人工复核。

| 每页块数上限 | 顺序读，覆盖题数 | 关键词优先，覆盖题数 | 实际选块数，顺序 / 关键词 |
| ---: | ---: | ---: | ---: |
| 1 | 3/16 | 12/16 | 16 / 16 |
| **2** | **7/16** | **14/16** | **32 / 32** |
| 3 | 7/16 | 15/16 | 48 / 48 |
| 8 | 14/16 | 15/16 | 73 / 75 |

[调度回放](../../scripts/reader_order.py) 调用真实 PageReader，用固定空响应代替抽取模型。顺序基线复用相同分块、输入估算和页级上限。两块时，顺序阅读覆盖 11/25 段，关键词优先覆盖 21/25 段，估算输入量分别是 261,541 和 260,000 单位。按每次消息内容 UTF-8 字节数加 32 估算，每页上限 48,000。它们不能换算成实付费用。[全部 128 条选块记录](reader-order.json)

![阅读顺序案例](reading-example.png)

- [001 的两段标注](../../data/web_reading_dev_v2/cases.jsonl#L1) 都在块 3。首次阅读所选的块从 0 变成 3，解释超时和取消的两段原文都提前进入了输入。
- [002 的两段标注](../../data/web_reading_dev_v2/cases.jsonl#L2) 都在块 5。同一页中不同块得分相同。即使将每页上限调到 8 块，第 6 次请求也会超过整页输入上限，只能读完编号 0 到 4 的块。下一步可以独立验证短语或字段名的区分能力。

## 2. 只找到一半依据，算不算命中？

在 8 份规范的 546 个章节上做对照。40 道合成题中 5 道需要两节，必须全部进入前五。英文 BM25 找全 25 题，只增加标题权重为 26 题，继续加入中英术语扩展为 34 题。[评分条件与消融](../../protocol_search/README.md) · [24 道 QUIC 题](../../protocol_search/results.json) · [16 道 HTTP/3 与 QPACK 题](../../protocol_search/extension/results.json)

![Q10 排名对照。两侧都找到握手确认依据，改进后还找到密钥丢弃条款。](rfc-example.png)

在 QUIC Q10 上，判断握手是否确认需要 [RFC 9001 §4.1.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.1.2)，判断密钥何时丢弃还要读 [§4.9.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.9.2)。后一节在改进后排到第 4。扩展集 Q06 则仍然漏掉普通相对索引的定义，找到了 post-Base 定义也只算部分命中。

**基线的语言限制值得单独看。** 8 道没有英文字母的题，英文 BM25 与完整策略分别命中 0 和 4 题。其余 32 题分别为 25 和 30 题。没有与多语言向量检索做比较。这里的 34/40 不能解释成开放域问答准确率。

## 3. 换成开源开发者的原始标题，收益有多大？

仅用 4 个协议栈中 13 条公开 Issue 的英文标题检索，首帖所引章节进入前五的数量从 9 增至 10。标题全部是英文，所以额外命中来自标题加权。首帖链接可能仅作为背景材料，不能据此判断问题得到解决。

[逐条查看原帖链接、排名及 3 条漏检](../../protocol_search/public_issues/README.md) · [来源指纹](../../protocol_search/public_issues/manifest.json) · [原始排序](../../protocol_search/public_issues/results.json)

## 4. 候选原文能否按位置取回？

校验全部 546 个章节的字符区间，再对 53 次检索的候选执行登记、重新打开任务目录和原文回填。[核验记录](quote-check.json) 包含 120 + 80 + 62 = **262** 条引文。候选不足五条时不补齐，同一章节在不同查询下重复出现会分别计数。检查原文位置、链接与哈希，未判定语义是否支持回答。

## 自行复现

直接体验时，完整解压演示包。先开 `01-reading.html` 查看选块，再开 `02-comparison.html` 查看 40 道合成题。点击候选将打开同目录的 `WebSearchAgent-RFC.html` 定位原文。检索不需要联网，主动点击官方来源链接才会访问外部页面。公开 Issue 的原始标题不随包分发。

从源码重新计算时，在仓库根目录用 Python 3.10+ 运行。首条命令使用仓库中的网页快照。第二条命令首次需联网下载校验过的 RFC。离线包生成器会复算网页对照和两批合成题，结果与归档不一致时停止。

```bash
python -B scripts/reader_order.py
python -B -m protocol_search fetch
python -B -m protocol_search.check_quotes
python -B scripts/build_offline_demo.py --output artifacts/my-demo.zip
```

复核公开 Issue 需要 GitHub 公开 API，或者使用当时保存的 [输入快照](../../protocol_search/public_issues/README.md)。按以下命令可在本地生成包含三组问题的对照页。请使用新的输出目录。

```bash
python -B -m protocol_search.public_issues --output artifacts/my-public-issues
python -B -m protocol_search.check_quotes --probe artifacts/my-public-issues
python -B -m protocol_search export artifacts/my-public-issues/WebSearchAgent-RFC.html
python -B -m protocol_search.report --probe artifacts/my-public-issues --output artifacts/my-public-issues/comparison.html
```

[真实模型停止记录](../../artifacts/completionrun1207/RESULTS.zh-CN.md) 与这些离线对照分开保存。模型的最终作答、可支持的事实比例、线上费用与用户采纳仍需要另行评估。
