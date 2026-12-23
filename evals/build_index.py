"""为 BrowseComp-Plus 语料建立本地检索库。

用法：python -m evals.build_index <语料目录> <输出目录>

- 正文按段落边界切成约 1600 字符的片段，前后重叠 200 字符，用 BM25（tantivy，英文词干）建索引。
  片段级索引能命中长文中间的内容，并且可以直接把命中的那一段返回给模型。
- 全文压缩后存进 SQLite，供阅读工具按文档编号取用。
"""

import glob
import re
import sqlite3
import sys
import time
import zlib
from pathlib import Path

import pyarrow.parquet as pq
import tantivy

SIZE, OVERLAP = 1600, 200


def title_of(text: str, url: str) -> str:
    m = re.search(r"^title:\s*(.+)$", text[:600], re.M)
    if m:
        return m.group(1).strip().strip("\"'")[:200]
    for line in text.splitlines():
        if line.strip(" #-*\t"):
            return line.strip(" #-*\t")[:200]
    return url


def split(text: str, size: int = SIZE, overlap: int = OVERLAP) -> list[tuple[int, int]]:
    """返回片段的 [起, 止) 字符区间，尽量在换行或句号处断开。"""
    out, a, n = [], 0, len(text)
    while a < n:
        b = min(a + size, n)
        if b < n:
            cut = max(text.rfind("\n", a + size // 2, b), text.rfind(". ", a + size // 2, b))
            b = cut + 1 if cut > 0 else b
        if text[a:b].strip():
            out.append((a, b))
        if b >= n:
            break
        a = max(b - overlap, a + 1)
    return out


def main(src: str, dst: str) -> None:
    t0, out = time.time(), Path(dst)
    (out / "bm25").mkdir(parents=True, exist_ok=True)
    s = tantivy.SchemaBuilder()
    s.add_text_field("title", stored=True, tokenizer_name="en_stem")
    s.add_text_field("body", stored=False, tokenizer_name="en_stem")
    s.add_text_field("docid", stored=True, tokenizer_name="raw")
    s.add_unsigned_field("start", stored=True)
    s.add_unsigned_field("end", stored=True)
    index = tantivy.Index(s.build(), path=str(out / "bm25"))
    writer = index.writer(heap_size=600_000_000, num_threads=3)
    db = sqlite3.connect(out / "docs.db")
    db.execute(
        "create table if not exists docs(docid text primary key, url text, title text, chars integer, body blob)"
    )
    docs = parts = 0
    for path in sorted(glob.glob(f"{src}/*.parquet")):
        for batch in pq.ParquetFile(path).iter_batches(batch_size=500):
            rows = []
            for r in batch.to_pylist():
                text, title = r["text"], title_of(r["text"], r["url"] or "")
                rows.append((r["docid"], r["url"], title, len(text), zlib.compress(text.encode(), 6)))
                for a, b in split(text):
                    writer.add_document(tantivy.Document(title=title, body=text[a:b], docid=r["docid"], start=a, end=b))
                    parts += 1
                docs += 1
            db.executemany("insert or replace into docs values(?,?,?,?,?)", rows)
        db.commit()
        print(f"{Path(path).name} 累计 {docs} 篇 {parts} 段 {time.time() - t0:.0f}s", flush=True)
    writer.commit()
    writer.wait_merging_threads()
    print(f"完成：{docs} 篇，{parts} 段，用时 {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main(*sys.argv[1:3])
