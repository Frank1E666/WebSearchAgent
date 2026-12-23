"""规划：把问题拆成约束清单，再用一次独立请求复核。

复核结果不合法时沿用初稿，初稿也不合法时退回到只有一条约束的清单，因此规划失败不会让任务停止。
"""

from __future__ import annotations

import json

from .ledger import Constraint, Ledger
from .llm import LLM, LLMError, parse_json
from .prompts import PLAN, PLAN_CHECK


def build(raw, limit: int = 12) -> Ledger | None:
    """校验结构并统一编号。依赖只能指向清单里存在的条目，成环的依赖会被去掉。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("constraints"), list):
        return None
    items, names = [], {}
    for c in raw["constraints"][:limit]:
        if isinstance(c, dict) and isinstance(c.get("text"), str) and c["text"].strip():
            names[str(c.get("id"))] = f"C{len(items) + 1}"
            items.append((c["text"].strip(), c.get("depends_on") or []))
    if not items:
        return None
    out = [
        Constraint(
            f"C{i}",
            text,
            [names[str(d)] for d in deps if str(d) in names and names[str(d)] != f"C{i}"]
            if isinstance(deps, list)
            else [],
        )
        for i, (text, deps) in enumerate(items, 1)
    ]
    done: set[str] = set()
    while len(done) < len(out):
        ready = [c for c in out if c.id not in done and set(c.depends_on) <= done]
        if not ready:
            for c in out:
                if c.id not in done:
                    c.depends_on = [d for d in c.depends_on if d in done]
            continue
        done |= {c.id for c in ready}
    return Ledger(str(raw.get("target") or "the answer").strip()[:200], out)


async def plan(llm: LLM, question: str, model: str, *, check_model: str | None, tag: str = "") -> tuple[Ledger, dict]:
    info: dict = {"draft": 0, "checked": False}
    draft = None
    try:
        reply = await llm.chat(
            [{"role": "user", "content": PLAN.format(question=question)}],
            model,
            json_mode=True,
            temperature=0,
            max_tokens=1500,
            purpose="plan",
            tag=tag,
        )
        draft = build(parse_json(reply.content))
    except LLMError as error:
        info["error"] = error.kind
    if draft and check_model and len(draft.constraints) > 1:
        info["draft"] = len(draft.constraints)
        view = json.dumps(
            {"target": draft.target, "constraints": [c.__dict__ for c in draft.constraints]}, ensure_ascii=False
        )
        try:
            reply = await llm.chat(
                [{"role": "user", "content": PLAN_CHECK.format(question=question, plan=view)}],
                check_model,
                json_mode=True,
                temperature=0,
                max_tokens=1500,
                purpose="plan_check",
                tag=tag,
            )
            checked = build(parse_json(reply.content))
            if checked:
                info["checked"] = True
                draft = checked
        except LLMError as error:
            info["check_error"] = error.kind
    if not draft:
        info["fallback"] = True
        draft = Ledger("the answer to the question", [Constraint("C1", question.strip()[:1500])])
    return draft, info
