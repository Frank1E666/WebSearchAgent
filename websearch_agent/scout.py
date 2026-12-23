"""筛选：一次请求看完本轮全部搜索结果，对照约束挑出值得打开的文档。

检索结果大多是噪声。让主模型直接面对几十条摘要，容易漏掉只命中一个罕见条件的关键文档，
还会挤占上下文。筛选由小模型完成，主模型只看到打开之后的逐字证据和其余文档的标题。
"""

from __future__ import annotations

from .ledger import Ledger
from .llm import LLM, parse_json
from .prompts import SCOUT


async def scout(
    llm: LLM,
    model: str,
    ledger: Ledger,
    question: str,
    purpose: str,
    rows: list[tuple[str, str, str, str]],
    limit: int,
    tag: str = "",
) -> list[tuple[str, str]]:
    """rows 是 (编号, 标题, 站点, 摘要)。返回要打开的 (编号, 阅读目标)，最多 limit 个。"""
    listing = "\n".join(f"{d} | {title[:120]} | {site}\n   {snippet}" for d, title, site, snippet in rows)
    prompt = SCOUT.format(
        question=question,
        constraints="\n".join(f"{c.id} {c.text}" for c in ledger.constraints),
        purpose=purpose or "(not stated)",
        results=listing,
        limit=limit,
    )
    reply = await llm.chat(
        [{"role": "user", "content": prompt}],
        model,
        json_mode=True,
        temperature=0,
        max_tokens=700,
        purpose="scout",
        tag=tag,
    )
    raw, known, out = parse_json(reply.content), {r[0] for r in rows}, []
    for p in (raw.get("picks") if isinstance(raw, dict) else None) or []:
        doc = str(p.get("doc") or "").strip("[] ") if isinstance(p, dict) else ""
        if doc in known and doc not in [d for d, _ in out]:
            out.append((doc, str(p.get("goal") or purpose or "check the conditions")[:200]))
    return out[:limit]
