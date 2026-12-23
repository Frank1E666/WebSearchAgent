"""本地语料后端：片段级 BM25 检索，全文存 SQLite。用于可复现的评测，也可以接企业内部文档。"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import threading
import zlib
from pathlib import Path

from ..evidence import STOP, Document, focus
from . import BackendError, Hit


class CorpusBackend:
    hint = (
        "The search engine matches words, not meaning. Use 3 to 8 words that would literally appear in the document: "
        "names, titles, places, years, rare nouns. No quotation marks, no operators, no filler words."
    )

    def __init__(self, directory: str | Path, snippet_chars: int = 500):
        import tantivy

        self._tantivy = tantivy
        self.dir, self.snippet_chars = Path(directory), snippet_chars
        self.index = tantivy.Index.open(str(self.dir / "bm25"))
        self.index.reload()
        self.searcher = self.index.searcher()
        self._local = threading.local()

    def _db(self) -> sqlite3.Connection:
        if not hasattr(self._local, "db"):
            self._local.db = sqlite3.connect(f"file:{self.dir / 'docs.db'}?mode=ro", uri=True)
        return self._local.db

    def _row(self, doc: str):
        row = self._db().execute("select url, title, body from docs where docid=?", (doc,)).fetchone()
        if not row:
            raise BackendError("not_found", f"没有文档 {doc}")
        return row[0], row[1], zlib.decompress(row[2]).decode("utf-8")

    def rank(self, query: str, limit: int, depth: int = 60) -> list[tuple[str, int, int, float]]:
        """返回 (文档, 片段起, 片段止, 得分)，每篇文档只保留得分最高的片段。"""
        words = re.findall(r"\w+", query)
        words = [w for w in words if w.lower() not in STOP] or words  # 停用词的倒排表极长，几乎不影响排序
        if not words:
            return []
        parsed, _ = self.index.parse_query_lenient(" ".join(words), ["title", "body"], field_boosts={"title": 1.5})
        out, seen = [], set()
        for score, address in self.searcher.search(parsed, depth).hits:
            d = self.searcher.doc(address)
            doc = d["docid"][0]
            if doc not in seen:
                seen.add(doc)
                out.append((doc, d["start"][0], d["end"][0], score))
                if len(out) >= limit:
                    break
        return out

    def _search(self, query: str, limit: int) -> list[Hit]:
        hits = []
        for doc, a, b, _ in self.rank(query, limit):
            url, title, text = self._row(doc)
            hits.append(Hit(doc, title, url, focus(text[a:b], query, self.snippet_chars)))
        return hits

    async def search(self, query: str, limit: int) -> list[Hit]:
        return await asyncio.to_thread(self._search, query, limit)

    async def fetch(self, doc: str) -> Document:
        url, title, text = await asyncio.to_thread(self._row, doc)
        return Document(doc, url, title, text)
