# QUIC 技术资料定位题 · 来源与标注

2026 年 12 月 12 日（北京时间）核对 RFC Editor 的 HTML 与 UTF-8 纯文本正文。三份规范均发表于 2021 年 5 月。本次只依据发布版正文，未把后续扩展、勘误、草案或某个具体协议栈的差异写入标准答案。

## 使用范围

- 24 道中文工程情境题均由 AI 按公开规范构造并对照正文复核。问题并非用户日志，未进行独立人工双标。所有题都能在给定材料中作答，不能评估无依据拒答或开放互联网搜索。
- 20 题需要单节，4 题需要两节，合计 28 个标注章节。Q11 需要跨两份 RFC 才能把密钥丢弃时点和恢复状态处理讲全。合成问题按主题排列，编号与题号分布不应作为检索输入。
- 在未查看待测检索代码与结果的情况下先定题。只将 question 交给检索模块，id 仅供对齐记录。gold、answer、why 与这份说明仅供评分和复核。题目正式用于迭代后，下一轮泛化结论应另取未参与调优的新题。
- 标注采用“文档号#小节号”。每节正文从标题开始至下一个同级、上级或下级标题前结束，不包含子节。一个问题里的 gold 是同时需要的章节集合，按精确章节号判断。多处重复说明、替代依据及语义正确但未命中该节的情形仍需人工复核。
- 标注理由中涉及强制、建议和可选时，按原文的 MUST、SHOULD、MAY 区分。数字题允许按条款公式推算。定位到正确章节不能直接证明已正确解读条款。
- 题目首次锁定时，原始 UTF-8 文件 [cases.json](cases.json) 的 SHA-256 为 `ce6102133d1fb8390c09c8e125fc5a0a36c3e8a7ea17d4a71562190b4bc89522`。换行符或重排格式会改变字节哈希。

## 官方原文

| 规范 | 纯文本 | 下载字节数 | SHA-256（下载字节，未清理 BOM 或换行） |
|---|---|---:|---|
| [RFC 9000 · QUIC 传输](https://www.rfc-editor.org/rfc/rfc9000.html) | [TXT](https://www.rfc-editor.org/rfc/rfc9000.txt) | 403442 | `f88aae47f8b18e102024916e975e919201d8dde689cba79b01079eaedd402e22` |
| [RFC 9001 · QUIC 与 TLS](https://www.rfc-editor.org/rfc/rfc9001.html) | [TXT](https://www.rfc-editor.org/rfc/rfc9001.txt) | 126175 | `3bbaecdf5afd278052a2c48348ce118c4ff8d0cf6b9915549858171b3f98a591` |
| [RFC 9002 · 丢包检测与拥塞控制](https://www.rfc-editor.org/rfc/rfc9002.html) | [TXT](https://www.rfc-editor.org/rfc/rfc9002.txt) | 89071 | `3a8a54eea1ad5d1c134a548bf15edfa0e21bfb4106dbd7db3c09cace842099af` |

## 逐题复核入口

| 编号 | 精确条款 |
|---|---|
| Q01 | [RFC 9000 §2.1](https://www.rfc-editor.org/rfc/rfc9000.html#section-2.1) |
| Q02 | [RFC 9000 §4.5](https://www.rfc-editor.org/rfc/rfc9000.html#section-4.5) |
| Q03 | [RFC 9000 §4.1](https://www.rfc-editor.org/rfc/rfc9000.html#section-4.1) |
| Q04 | [RFC 9000 §8.2.2](https://www.rfc-editor.org/rfc/rfc9000.html#section-8.2.2)、[RFC 9000 §8.2.3](https://www.rfc-editor.org/rfc/rfc9000.html#section-8.2.3) |
| Q05 | [RFC 9000 §10.2.2](https://www.rfc-editor.org/rfc/rfc9000.html#section-10.2.2) |
| Q06 | [RFC 9000 §12.2](https://www.rfc-editor.org/rfc/rfc9000.html#section-12.2) |
| Q07 | [RFC 9000 §13.2.1](https://www.rfc-editor.org/rfc/rfc9000.html#section-13.2.1) |
| Q08 | [RFC 9000 §14.1](https://www.rfc-editor.org/rfc/rfc9000.html#section-14.1) |
| Q09 | [RFC 9000 §13.2.7](https://www.rfc-editor.org/rfc/rfc9000.html#section-13.2.7) |
| Q10 | [RFC 9001 §4.1.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.1.2)、[RFC 9001 §4.9.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.9.2) |
| Q11 | [RFC 9001 §4.9.1](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.9.1)、[RFC 9002 §6.4](https://www.rfc-editor.org/rfc/rfc9002.html#section-6.4) |
| Q12 | [RFC 9001 §4.6.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.6.2) |
| Q13 | [RFC 9001 §4.8](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.8) |
| Q14 | [RFC 9001 §4.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-4.2) |
| Q15 | [RFC 9001 §8.2](https://www.rfc-editor.org/rfc/rfc9001.html#section-8.2) |
| Q16 | [RFC 9001 §6.1](https://www.rfc-editor.org/rfc/rfc9001.html#section-6.1) |
| Q17 | [RFC 9002 §5.1](https://www.rfc-editor.org/rfc/rfc9002.html#section-5.1) |
| Q18 | [RFC 9002 §5.2](https://www.rfc-editor.org/rfc/rfc9002.html#section-5.2) |
| Q19 | [RFC 9002 §6.1.1](https://www.rfc-editor.org/rfc/rfc9002.html#section-6.1.1)、[RFC 9002 §6.1.2](https://www.rfc-editor.org/rfc/rfc9002.html#section-6.1.2) |
| Q20 | [RFC 9002 §7.2](https://www.rfc-editor.org/rfc/rfc9002.html#section-7.2) |
| Q21 | [RFC 9002 §6.3](https://www.rfc-editor.org/rfc/rfc9002.html#section-6.3) |
| Q22 | [RFC 9002 §7.7](https://www.rfc-editor.org/rfc/rfc9002.html#section-7.7) |
| Q23 | [RFC 9002 §7.8](https://www.rfc-editor.org/rfc/rfc9002.html#section-7.8) |
| Q24 | [RFC 9002 §7.6.2](https://www.rfc-editor.org/rfc/rfc9002.html#section-7.6.2) |
