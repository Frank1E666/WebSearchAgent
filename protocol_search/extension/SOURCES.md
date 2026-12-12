# HTTP/3 与 QPACK 中文开发问题的核验记录

仅使用 RFC Editor 发布的两份 2022 年 6 月英文规范。2026 年 12 月 12 日核对了网页与纯文本。下列 SHA-256 取自下载的原始字节。

| 规范 | 官方版本 | 纯文本 SHA-256 |
| --- | --- | --- |
| RFC 9114 · HTTP/3 | [网页](https://www.rfc-editor.org/rfc/rfc9114.html) · [纯文本](https://www.rfc-editor.org/rfc/rfc9114.txt) | `6b84555c88eeebcf5d2b2e1d9d7b58630abc97ab877b2cf62dee4cd635db34e4` |
| RFC 9204 · QPACK | [网页](https://www.rfc-editor.org/rfc/rfc9204.html) · [纯文本](https://www.rfc-editor.org/rfc/rfc9204.txt) | `926b4d7e9772b5c316fe87a1e160f5ced118101459ede5b13d11bf9a9273c931` |

## 逐题证据

`gold` 中的 `9114#6.2` 表示 RFC 9114 第 6.2 节。每节从正文标题起，到下一个任意层级的标题前为止，不含子节，也不使用目录。下表列出足以复核答案的原文行号，从官方纯文本文件第一行起按 1 计数，保留开头空行。网页链接直达相应章节。

| 题号 | 章节 | 纯文本行号 | 核验要点 |
| --- | --- | --- | --- |
| H01 | [9114 §3.3](https://www.rfc-editor.org/rfc/rfc9114.html#section-3.3) | 440–452 | 新源验证与证书留存 |
| H02 | [9114 §4.1.1](https://www.rfc-editor.org/rfc/rfc9114.html#section-4.1.1) | 593–605 | 已处理部分请求时的中止方式 |
| H03 | [9114 §4.2.2](https://www.rfc-editor.org/rfc/rfc9114.html#section-4.2.2) | 717–724 | 未压缩长度、逐字段开销与状态码 |
| H04 | [9114 §4.3.1](https://www.rfc-editor.org/rfc/rfc9114.html#section-4.3.1) | 787–791 | 转换协议时补齐 Host 的来源 |
| H05 | [9114 §5.2](https://www.rfc-editor.org/rfc/rfc9114.html#section-5.2) | 1079–1095 | 服务端通告的重试边界 |
| H06 | [9114 §6.2](https://www.rfc-editor.org/rfc/rfc9114.html#section-6.2) | 1269–1276 | 未知单向流类型的处理范围 |
| H07 | [9114 §6.2.1](https://www.rfc-editor.org/rfc/rfc9114.html#section-6.2.1) | 1297–1303 | 控制流首帧错误与重复开流 |
| H08 | [9114 §7.2.3](https://www.rfc-editor.org/rfc/rfc9114.html#section-7.2.3) | 1513–1519 | 取消后推送流才抵达时的处理 |
| Q01 | [9204 §2.1.1](https://www.rfc-editor.org/rfc/rfc9204.html#section-2.1.1) | 242–258 | 插入确认与未决引用对淘汰的限制 |
| Q02 | [9204 §2.1.3](https://www.rfc-editor.org/rfc/rfc9204.html#section-2.1.3) | 345–351 | 长指令所需的两级流控额度 |
| Q03 | [9204 §2.2.1](https://www.rfc-editor.org/rfc/rfc9204.html#section-2.2.1) | 388–400 | 多段字段共同决定解阻时机及窗口占用 |
| Q04 | [9204 §2.2.3](https://www.rfc-editor.org/rfc/rfc9204.html#section-2.2.3) | 462–470 | 引用已淘汰条目的位置与错误码 |
| Q05 | [9204 §3.2.3](https://www.rfc-editor.org/rfc/rfc9204.html#section-3.2.3) | 561–569 | 早期数据使用非零记忆值时的限制 |
| Q06 | [9204 §3.2.5](https://www.rfc-editor.org/rfc/rfc9204.html#section-3.2.5) 和 [§3.2.6](https://www.rfc-editor.org/rfc/rfc9204.html#section-3.2.6) | 611–618 和 638–641 | 两个索引体系各自的零点 |
| Q07 | [9204 §4.4.3](https://www.rfc-editor.org/rfc/rfc9204.html#section-4.4.3) | 891–896、905–908 | 零增量与超额确认 |
| Q08 | [9204 §7.1.3](https://www.rfc-editor.org/rfc/rfc9204.html#section-7.1.3) | 1345–1356 | 代理跨压缩格式保留禁止索引标记 |

## 使用范围与局限

- 两份规范各 8 题，题目为独立编写的开发场景。H01、H03、H06、Q01、Q02、Q03、Q04、Q07 的题干无英文字母，其余题保留必要的协议名称、字段、帧或标识符。题中的具体输入和数值由出题者设定，答案按规范推得。
- 15 题各由一个小节支持。Q06 同时需要两个小节，每节仅解释其中一种索引。若只命中其中一节，证据仅覆盖一半问题。其他小节也可能提及相关概念，未穷尽所有部分相关段落。
- 题目由出题者模拟开发场景编写，未使用真实用户日志，也未经第二人独立复标。样本集中在两份紧密相关的英文规范，无法单独代表全部中文开发者的查询习惯或其他技术领域。核验范围为上述发布文本，未纳入后续勘误、扩展或实现差异。
