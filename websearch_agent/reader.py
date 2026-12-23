"""读页：从一篇文档里抽取逐字证据，并判断每条证据对应哪个约束。

长文先按与目标的相关度挑选片段，再交给读者模型，避免只看开头。
模型给出的引文必须能在快照里逐字找到，找不到的直接丢弃并计数。
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

from .evidence import Document, Evidence, EvidenceStore, segments, terms
from .ledger import CONTRADICTS, RELATED, SUPPORTS, Ledger
from .llm import LLM, parse_json
from .prompts import READ


@dataclass
class Reading:
    doc: Document
    items: list[tuple[Evidence, str, str, str]] = field(default_factory=list)  # 证据, 约束, 对象, 判定
    leads: list[str] = field(default_factory=list)
    note: str = ""
    coverage: float = 1.0
    dropped: int = 0
    rejected: list[str] = field(default_factory=list)  # 原文里找不到的引文，只用于排查


def select(text: str, query: str, limit: int, size: int = 1500) -> tuple[str, float]:
    """长文只保留开头和与查询最相关的片段，按原文顺序拼接，返回正文和覆盖比例。"""
    if len(text) <= limit:
        return text, 1.0
    parts, a = [], 0
    while a < len(text):
        b = min(len(text), a + size)
        cut = text.rfind("\n", a + size // 2, b) if b < len(text) else -1
        b = cut + 1 if cut > 0 else b
        parts.append((a, b))
        a = b
    want = set(terms(query))
    bags = [Counter(t for t in terms(text[a:b]) if t in want) for a, b in parts]
    df = Counter(t for bag in bags for t in bag)
    score = [sum((1 + math.log(n)) * math.log(1 + len(parts) / df[t]) for t, n in bag.items()) for bag in bags]
    keep, used = {0}, parts[0][1]
    for i in sorted(range(1, len(parts)), key=lambda i: -score[i]):
        n = parts[i][1] - parts[i][0]
        if used + n > limit or score[i] <= 0:
            break
        keep.add(i)
        used += n
    out, last = [], -1
    for i in sorted(keep):
        if last >= 0 and i != last + 1:
            out.append("\n[...]\n")
        out.append(text[parts[i][0] : parts[i][1]])
        last = i
    return "".join(out), used / len(text)


async def read(
    llm: LLM,
    model: str,
    store: EvidenceStore,
    ledger: Ledger,
    question: str,
    doc: Document,
    goal: str,
    *,
    max_chars: int = 24_000,
    tag: str = "",
) -> Reading:
    store.snapshot(doc)
    wanted = f"{goal} {goal} {question} " + " ".join(c.text for c in ledger.constraints)
    text, coverage = select(doc.text, wanted, max_chars)
    prompt = READ.format(
        question=question,
        goal=goal,
        title=doc.title,
        text=text,
        constraints="\n".join(f"{c.id} {c.text}" for c in ledger.constraints),
        part="" if coverage >= 1 else " (the parts most relevant to the goal)",
    )
    reply = await llm.chat(
        [{"role": "user", "content": prompt}],
        model,
        json_mode=True,
        temperature=0,
        max_tokens=1600,
        purpose="read",
        tag=tag,
    )
    raw, out = parse_json(reply.content), Reading(doc, coverage=coverage)
    if not isinstance(raw, dict):
        out.note = "The reader returned no usable result for this document."
        return out
    for e in raw.get("evidence") or []:
        if not isinstance(e, dict) or not isinstance(e.get("quote"), str):
            continue
        found = [x for x in (store.add(doc.id, part) for part in segments(e["quote"])) if x]
        if not found:
            out.dropped += 1
            out.rejected.append(e["quote"][:200])
            continue
        verdict = e.get("verdict") if e.get("verdict") in (SUPPORTS, CONTRADICTS) else RELATED
        constraint = str(e.get("constraint") or "other").split()[0].strip(",.:") if e.get("constraint") else "other"
        out.items += [(x, constraint, str(e.get("about") or "?"), verdict) for x in found]
    out.leads = [str(x)[:80] for x in (raw.get("leads") or []) if isinstance(x, (str, int))][:5]
    out.note = str(raw.get("note") or "")[:300]
    return out
