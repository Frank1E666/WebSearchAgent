"""独立核验：作答前用一次新的请求检查答案。

核验者只看到问题、约束、答案和逐字引文，看不到主模型的推理过程，因此不会被它说服。
判定由程序汇总：有约束被反驳，或支持的比例不够，就把缺口退回主循环。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from .evidence import EvidenceStore
from .ledger import Ledger
from .llm import LLM, parse_json
from .prompts import VERIFY

# 支持减反驳的比例对应的正确率，由开发集第 7 轮 151 次提交的判分结果标定（evals/selection.py）。点之间线性插值。
CALIBRATION = ((0.0, 0.02), (0.1, 0.05), (0.3, 0.35), (0.5, 0.57), (0.7, 0.80), (0.9, 0.96), (1.0, 0.96))


def calibrated(margin: float) -> float:
    """把核验结果换算成答案正确的概率。比模型自报的把握准得多，见评测报告。"""
    m = min(1.0, max(0.0, margin))
    for (x0, y0), (x1, y1) in zip(CALIBRATION, CALIBRATION[1:], strict=False):
        if m <= x1:
            return y0 + (y1 - y0) * (m - x0) / (x1 - x0)
    return CALIBRATION[-1][1]


@dataclass
class Verdict:
    checks: dict[str, tuple[str, list[str], str]] = field(default_factory=dict)  # 约束 -> (判定, 证据, 理由)
    fits: bool = True
    advice: str = ""
    usable: bool = True
    quoted: str = ""  # 答案在引文里的写法

    def ids(self, verdict: str) -> list[str]:
        return [c for c, (v, _, _) in self.checks.items() if v == verdict]

    @property
    def support(self) -> float:
        return len(self.ids("supported")) / len(self.checks) if self.checks else 0.0

    @property
    def margin(self) -> float:
        """支持的约束减去被反驳的约束，占全部约束的比例。"""
        return self.support - len(self.ids("contradicted")) / max(1, len(self.checks))


async def verify(
    llm: LLM,
    model: str,
    store: EvidenceStore,
    ledger: Ledger,
    question: str,
    answer: str,
    explanation: str,
    evidence: list[str],
    *,
    thinking: bool = False,
    tag: str = "",
) -> Verdict:
    quotes = "\n".join(f'{e} [{store.items[e].title[:80]}] "{store.items[e].quote}"' for e in evidence)
    prompt = VERIFY.format(
        question=question,
        target=ledger.target,
        answer=answer,
        explanation=explanation or "(none)",
        constraints="\n".join(f"{c.id} {c.text}" for c in ledger.constraints),
        evidence=quotes or "(no quotes were collected)",
    )
    reply = await llm.chat(
        [{"role": "user", "content": prompt}],
        model,
        json_mode=not thinking,
        thinking=thinking,
        thinking_budget=1500 if thinking else None,
        temperature=0,
        max_tokens=4000,
        purpose="verify",
        tag=tag,
    )
    raw = parse_json(reply.content)
    if not isinstance(raw, dict) or not isinstance(raw.get("checks"), list):
        return Verdict({c: ("unknown", [], "the checker returned no usable result") for c in ledger.ids}, usable=False)
    out = Verdict(fits=raw.get("answer_fits_target") is not False, advice=str(raw.get("advice") or "")[:300])
    for c in raw["checks"]:
        if isinstance(c, dict) and c.get("constraint") in ledger.ids:
            ids = [e for e in c.get("evidence") or [] if isinstance(e, str) and e in store.items]
            verdict = c.get("verdict") if c.get("verdict") in ("supported", "contradicted") else "unknown"
            if verdict != "unknown" and not ids:  # 没有指出具体引文的判定不算数
                verdict = "unknown"
            out.checks[c["constraint"]] = (verdict, ids, str(c.get("reason") or "")[:200])
    for c in ledger.ids:
        out.checks.setdefault(c, ("unknown", [], "not checked"))
    out.quoted = str(raw.get("answer_as_quoted") or "").strip()[:300]
    return out


def as_quoted(answer: str, verdict: Verdict, store: EvidenceStore, evidence: list[str]) -> str:
    """模型转写名称时偶尔会抄错字母。引文里有几乎相同的写法时，以引文为准。

    只在两个条件都满足时才改：这个写法确实逐字出现在引文里，并且与原答案只差很少几个字符。
    """
    new = verdict.quoted
    if not new or new == answer or not any(new in store.items[e].quote for e in evidence):
        return answer
    close = difflib.SequenceMatcher(None, new.casefold(), answer.casefold(), autojunk=False).ratio() >= 0.85
    same_numbers = re.findall(r"\d+", new) == re.findall(r"\d+", answer)
    return new if close and same_numbers else answer
