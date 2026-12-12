# 只用 Issue 标题，能否找回原帖引用的 RFC 章节？

选取 4 个开源协议栈的 13 条公开 Issue。检索器只接收英文标题，首帖引用的章节作为弱标签，仅用于评分。下表统计该章节在 546 个候选章节中进入前 K 名的记录数。

| 排序 | 前 1 | 前 3 | 前 5 | 前 10 |
| --- | ---: | ---: | ---: | ---: |
| 关键词匹配 | 3 | 4 | 5 | 6 |
| 英文 BM25 | 3 | 7 | 9 | 11 |
| BM25 + 标题加权 | 5 | 7 | 10 | 11 |
| BM25 + 标题加权 + 中英术语扩展 | 5 | 7 | 10 | 11 |

新增的 1 条命中来自 I04，原帖引用的 RFC 9000 §8.1 从第 8 位升到第 5 位。I11 虽从第 8 位升到第 7 位，仍未进入前五。I05、I10 的引用均未进入前十。所有输入都是英文，中文术语扩展没有触发。完整四组排名见 [results.json](results.json)，各标题的 SHA-256 与来源见 [manifest.json](manifest.json)。

## 逐条复核

数字表示参考章节的排名，横线表示前十名中没有该章节。点击链接可在原帖中核对引用，再对照规范原文。

| ID | 原帖 | 首帖引用 | 英文 BM25 | 加标题与术语 |
| --- | --- | --- | ---: | ---: |
| I01 | [cloudflare/quiche #1112](https://github.com/cloudflare/quiche/issues/1112) | [RFC 9000 §8.1.3](https://www.rfc-editor.org/rfc/rfc9000.html#section-8.1.3) | 3 | 4 |
| I02 | [aws/s2n-quic #1056](https://github.com/aws/s2n-quic/issues/1056) | [RFC 9000 §21.6](https://datatracker.ietf.org/doc/html/rfc9000#section-21.6) | 1 | 1 |
| I03 | [aws/s2n-quic #1067](https://github.com/aws/s2n-quic/issues/1067) | [RFC 9000 §9.6](https://datatracker.ietf.org/doc/html/rfc9000#section-9.6) | 2 | 1 |
| I04 | [quic-go/quic-go #3319](https://github.com/quic-go/quic-go/issues/3319) | [RFC 9000 §8.1](https://datatracker.ietf.org/doc/html/rfc9000#section-8.1) | 8 | 5 |
| I05 | [quic-go/quic-go #3727](https://github.com/quic-go/quic-go/issues/3727) | [RFC 9000 §8](https://datatracker.ietf.org/doc/html/rfc9000#section-8) | — | — |
| I06 | [quic-go/quic-go #3855](https://github.com/quic-go/quic-go/issues/3855) | [RFC 9114 §7.2.4.2](https://datatracker.ietf.org/doc/html/rfc9114#section-7.2.4.2) | 5 | 5 |
| I07 | [quic-go/quic-go #4423](https://github.com/quic-go/quic-go/issues/4423) | [RFC 9114 §7.2.8](https://datatracker.ietf.org/doc/html/rfc9114#section-7.2.8) | 2 | 1 |
| I08 | [aws/s2n-quic #2378](https://github.com/aws/s2n-quic/issues/2378) | [RFC 9000 §9.5](https://www.rfc-editor.org/rfc/rfc9000.html#section-9.5) | 2 | 2 |
| I09 | [mozilla/neqo #2408](https://github.com/mozilla/neqo/issues/2408) | [RFC 9002 §7.3.2](https://www.rfc-editor.org/rfc/rfc9002.html#section-7.3.2) | 1 | 1 |
| I10 | [quic-go/quic-go #4958](https://github.com/quic-go/quic-go/issues/4958) | [RFC 9001 §5.8](https://www.rfc-editor.org/rfc/rfc9001#section-5.8) | — | — |
| I11 | [mozilla/neqo #2577](https://github.com/mozilla/neqo/issues/2577) | [RFC 9114 §8.1](https://datatracker.ietf.org/doc/html/rfc9114#section-8.1) | 8 | 7 |
| I12 | [mozilla/neqo #2858](https://github.com/mozilla/neqo/issues/2858) | [RFC 9002 §7.3.1](https://datatracker.ietf.org/doc/html/rfc9002#section-7.3.1) | 1 | 1 |
| I13 | [quic-go/quic-go #5408](https://github.com/quic-go/quic-go/issues/5408) | [RFC 9000 §8.2.2](https://www.rfc-editor.org/rfc/rfc9000.html#section-8.2.2) | 5 | 3 |

## 重建实验

从仓库根目录使用 Python 3.10+。第一条命令获取或核验 8 份公开 RFC。第二条命令从 GitHub 公开 API 逐条读取清单中的 13 条 Issue，无需密钥，不调用模型。输出目录应尚不存在。

```console
python -B -m protocol_search fetch
python -B -m protocol_search.public_issues --output artifacts/my-public-issues
python -B -m protocol_search export WebSearchAgent-RFC.html
python -B -m protocol_search.report --probe artifacts/my-public-issues --output comparison-with-probe.html
```

打开 comparison-with-probe.html 可逐题对照。原始英文标题只写入本地生成的 cases.json 和报告。检索器内嵌 RFC 原文，不需要 Issue 数据。建议把报告和检索器保存在同一目录，并为每次导出使用新文件名。

若 GitHub 限流、链接失效、标题变化、首帖不再包含原引用，或任意一组排序与归档不符，重建停止。脚本不补题、不跳过失败记录，不覆盖已有目录。已持有原始 cases.json 且 RFC 已缓存时，以下命令可完全离线复核。

```console
python -B -m protocol_search.public_issues --cases artifacts/my-public-issues/cases.json --output artifacts/my-issue-replay
```

标题按原始 UTF-8 字节计算 SHA-256。为兼容首次评测的输入文件，重建时保留两个空格缩进和 CRLF 换行，文件末尾有一个 CRLF。脚本先核对整份 cases.json 的 SHA-256，再逐项比对全部排名与评测源码、词表和文档清单的哈希。

## 数据来源

2026-12-12 03:07 UTC 通过 GitHub REST API 读取公开 issue。查询使用原始英文标题，弱标签取自提问者或报告者在首帖正文中放置的章节链接。数据可用来观察检索能否找回原帖引用的位置，不用于评价回答正确性。

## 固定范围与排序

使用 [quic-go/quic-go](https://github.com/quic-go/quic-go/issues)、[cloudflare/quiche](https://github.com/cloudflare/quiche/issues)、[aws/s2n-quic](https://github.com/aws/s2n-quic/issues) 和 [mozilla/neqo](https://github.com/mozilla/neqo/issues) 四个仓库。纳入创建日期从 2021-05-27 至 2025-12-31 的公开 issue，包含已关闭及未关闭记录，排除 PR。分别对以下两条查询调用 `GET /search/issues`，参数为 `sort=created&order=asc&per_page=100`。

```text
is:issue is:public repo:quic-go/quic-go repo:cloudflare/quiche repo:aws/s2n-quic repo:mozilla/neqo created:2021-05-27..2025-12-31 in:body "datatracker.ietf.org"
is:issue is:public repo:quic-go/quic-go repo:cloudflare/quiche repo:aws/s2n-quic repo:mozilla/neqo created:2021-05-27..2025-12-31 in:body "rfc-editor.org"
```

第一次查询返回 44 条，第二次 16 条。两次的 `incomplete_results` 均为假，均在第一页取完。按 issue API URL 去重后有 56 条。合并后按创建时间升序排列，同一时间按 issue 网页 URL 升序排列。依次取前 20 条符合规则的记录，本次共 13 条，全部保留。没有使用被测系统的检索得分或返回结果筛选。

## 逐步筛选

| 顺序 | 规则 | 本步剔除 | 剩余 |
| --- | --- | ---: | ---: |
| 1 | 排除有 PR 标记或作者账户类型不是 User 的记录 | 0 | 56 |
| 2 | 首帖原始正文至少有一处下列格式的 HTTPS 数字章节链接，不读取评论 | 38 | 18 |
| 3 | 对所有匹配的链接按规范编号和章节号去重，必须只有一组，重复引用取首个原始链接 | 2 | 16 |
| 4 | 规范编号限定为 9000、9001、9002、9114、9204 | 2 | 14 |
| 5 | 标题过滤，排除直接给出编号、带账号标记或网址等情况，细则见下 | 1 | 13 |

正文使用区分大小写的正则表达式匹配，扫描原始文本。正文中的纯文字章节号、草案地址、附录锚点和无章节链接未计入唯一性判断。

```text
https://(?:(?:www\.)?rfc-editor\.org/rfc/rfc|datatracker\.ietf\.org/doc/html/rfc)([0-9]+)(?:\.html)?#section-([0-9]+(?:\.[0-9]+)*)(?![\w-]|\.[0-9])
```

标题须包含至少三个连续英文字母，且不含 U+3000 至 U+9FFF 范围的字符。以下任一模式匹配即排除。保留的英文标题均按 API 返回值原样写入，未改写或翻译。

```text
(?i)\bRFC[\s-]*\d+|(?:^|\b)(?:sec(?:tion)?\.?|§)\s*\d|\b\d+(?:\.\d+)+\b|[@§]|https?://|\b(?:9000|9001|9002|9114|9204)\b
```

## 复核与限制

- 按入选 issue 的独立 API 地址再次读取，核对标题、公开 URL、首帖原始链接和筛选条件。逐一访问链接指向的官方网页，确认各章节锚点存在。逐条出处见 [manifest.json](manifest.json) 的 `issue_url` 和 `section_url`。未保存用户名、首帖正文或评论。
- 清单共 13 条。RFC 9000 有 7 条，9001 有 1 条，9002 有 2 条，9114 有 3 条，9204 有 0 条。标题包含问题、缺陷报告及功能请求。部分标题需要首帖上下文才能确定所指规范，链接也可能仅提供背景，无法据此断言其对应唯一或最佳答案。
- 样本只覆盖明确链接规范的报告者。标题过滤可能误排含版本号的记录，账户类型也无法证实撰写者身份。GitHub 搜索索引及帖子可变化。四个仓库的少量英文标题无法代表真实中文提问的整体分布。
- 本次 `cases.json` 的 SHA-256 为 `924e088c5a936efc6d7cbb1dec9b4c9621290d6283acb4772e9e21f730cf860d`。
