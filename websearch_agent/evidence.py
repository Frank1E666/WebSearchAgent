"""证据库：网页快照、逐字片段和证据编号。

模型只能引用编号，不能自己写引文。每条证据都记录快照的 SHA-256 和字符区间，
最终引用由程序重新校验快照后按区间切出，因此引文一定是网页里的原文。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


class EvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class Document:
    id: str
    url: str
    title: str
    text: str


@dataclass(frozen=True)
class Evidence:
    id: str
    doc: str
    url: str
    title: str
    sha256: str
    start: int
    end: int
    quote: str


_TABLE = str.maketrans(
    {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "−": "-", "\u00a0": " ", "…": "..."}
)


def _flat(text: str) -> tuple[str, list[int]]:
    """统一引号、破折号、大小写和空白，同时保留每个字符在原文中的位置。"""
    out, pos, space = [], [], True
    for i, ch in enumerate(text):
        for c in ch.translate(_TABLE).casefold():
            if c.isspace():
                if space:
                    continue
                c, space = " ", True
            else:
                space = False
            out.append(c)
            pos.append(i)
    return "".join(out), pos


def _letters(text: str) -> tuple[str, list[int]]:
    """只保留字母、数字和汉字，用来跨过原文里的链接、加粗和脚注符号。"""
    keep = [(c, i) for i, ch in enumerate(text) for c in ch.casefold() if c.isalnum()]
    return "".join(c for c, _ in keep), [i for _, i in keep]


def locate(text: str, quote: str) -> tuple[int, int] | None:
    """在原文中定位一段连续引文，返回字符区间。

    依次尝试：逐字相同；忽略空白、引号样式和大小写；只比较文字，跳过标点和标记符号。
    返回的区间总是指向原文，所以存下来的引文一定是原文。找不到就返回 None，不做近似匹配。
    """
    quote = quote.strip().strip('"“”').strip()
    if len(quote) < 8:
        return None
    a = text.find(quote)
    if a >= 0:
        return a, a + len(quote)
    for view in (_flat, _letters):
        flat, pos = view(text)
        q = view(quote)[0].strip()
        a = flat.find(q) if len(q) >= 8 else -1
        if a >= 0:
            return pos[a], pos[a + len(q) - 1] + 1
    return None


def segments(quote: str, least: int = 24) -> list[str]:
    """模型常用省略号截短长句。按省略号拆成连续片段，每段单独到原文里核对，太短的不要。"""
    parts = [p.strip(" ,;[]") for p in re.split(r"\.{3,}|…|\[\.*\]", quote)]
    return [quote] if len(parts) == 1 else [p for p in parts if len(p) >= least]


class EvidenceStore:
    def __init__(self, directory: Path | None = None):
        self.dir = Path(directory) if directory else None
        self.docs: dict[str, tuple[Document, str]] = {}
        self.items: dict[str, Evidence] = {}
        self.keys: dict[tuple[str, int, int], str] = {}

    def snapshot(self, doc: Document) -> str:
        """保存快照，返回内容哈希。同一文档重复读取时沿用第一次的快照。"""
        if doc.id in self.docs:
            return self.docs[doc.id][1]
        sha = hashlib.sha256(doc.text.encode("utf-8")).hexdigest()
        self.docs[doc.id] = (doc, sha)
        if self.dir:
            path = self.dir / "snapshots" / f"{sha}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text(doc.text, encoding="utf-8")
        return sha

    def add(self, doc_id: str, quote: str) -> Evidence | None:
        """登记一条逐字引文。原文里找不到就返回 None，由调用方计数并丢弃。"""
        doc, sha = self.docs[doc_id]
        span = locate(doc.text, quote)
        if not span:
            return None
        for (d, a, b), eid in self.keys.items():
            if d == doc_id and a <= span[0] and span[1] <= b:
                return self.items[eid]
        eid = f"E{len(self.items) + 1}"
        item = Evidence(eid, doc_id, doc.url, doc.title, sha, *span, doc.text[span[0] : span[1]])
        self.items[eid], self.keys[(doc_id, *span)] = item, eid
        return item

    def cite(self, eid: str, context: int = 0) -> dict:
        """按编号取出引用。每次都重新计算快照哈希，快照被改过就拒绝。"""
        if eid not in self.items:
            raise EvidenceError(f"本次任务里没有证据 {eid}")
        e = self.items[eid]
        text = self.docs[e.doc][0].text
        if self.dir:
            text = (self.dir / "snapshots" / f"{e.sha256}.txt").read_text(encoding="utf-8")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != e.sha256:
            raise EvidenceError(f"证据 {eid} 的网页快照与登记时不一致")
        out = dict(
            id=eid,
            doc=e.doc,
            url=e.url,
            title=e.title,
            quote=text[e.start : e.end],
            sha256=e.sha256,
            start=e.start,
            end=e.end,
        )
        if context:
            out["before"], out["after"] = text[max(0, e.start - context) : e.start], text[e.end : e.end + context]
        return out


_WORD = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
STOP = frozenset(
    "a an and are as at be been but by did do does for from had has have he her his how in into is it its "
    "of on or she that the their them they this to was were what when where which who whom whose why will "
    "with you your 的 了 是 在 和 与 及 或 哪 谁 什 么 吗 呢".split()
)


def terms(text: str) -> list[str]:
    """检索用的词：英文小写并去掉常见词尾，中文按单字。"""
    out = []
    for w in _WORD.findall(text.lower()):
        if w in STOP:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if len(w) > 5 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        out.append(w)
    return out


def focus(text: str, query: str, size: int = 700) -> str:
    """从一段文字里截取与查询最相关的窗口。"""
    text = re.sub(r"[ \t]*\n\s*", "\n", text).strip()
    if len(text) <= size:
        return text
    want, hits = set(terms(query)), []
    for m in _WORD.finditer(text.lower()):
        t = terms(m[0])
        if t and t[0] in want:
            hits.append((m.start(), t[0]))
    best, a0 = -1.0, 0
    for a, _ in hits or [(0, "")]:
        lo = max(0, a - size // 4)
        inside = [t for p, t in hits if lo <= p < lo + size]
        score = len(set(inside)) + 0.1 * len(inside)
        if score > best:
            best, a0 = score, lo
    a, b = min(a0, len(text) - size), 0
    a = max(0, a)
    if a:
        cut = max(text.find("\n", a, a + 80), text.find(". ", a, a + 80))
        a = cut + 1 if cut > 0 else a
    b = min(len(text), a + size)
    return ("… " if a else "") + text[a:b].strip() + (" …" if b < len(text) else "")
