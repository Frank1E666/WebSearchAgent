"""约束账本：把问题拆成必须满足的条件，并记录每个条件目前有哪些证据。

读页时，读者模型会指出每条引文说的是谁、支持还是反驳哪个条件。账本按条件汇总，
主模型据此决定下一步查什么，核验者据此逐条检查答案。
"""

from __future__ import annotations

from dataclasses import dataclass, field

SUPPORTS, CONTRADICTS, RELATED = "supports", "contradicts", "related"


@dataclass
class Constraint:
    id: str
    text: str
    depends_on: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Entry:
    constraint: str
    about: str
    verdict: str
    evidence: str


def same(a: str, b: str) -> bool:
    """判断两个名称是否指同一对象：规范化后相等，或一个的词全部包含在另一个里。"""
    x, y = set(a.casefold().replace(".", " ").split()), set(b.casefold().replace(".", " ").split())
    return bool(x and y) and (x <= y or y <= x)


class Ledger:
    def __init__(self, target: str, constraints: list[Constraint]):
        self.target, self.constraints = target, constraints
        self.entries: list[Entry] = []

    @property
    def ids(self) -> list[str]:
        return [c.id for c in self.constraints]

    def add(self, constraint: str, about: str, verdict: str, evidence: str) -> bool:
        entry = Entry(constraint if constraint in self.ids else "other", about.strip()[:80] or "?", verdict, evidence)
        if entry in self.entries:
            return False
        self.entries.append(entry)
        return True

    def open(self) -> list[str]:
        """还没有任何支持证据的条件。"""
        done = {e.constraint for e in self.entries if e.verdict == SUPPORTS}
        return [c for c in self.ids if c not in done]

    def leader(self) -> tuple[str, list[str]]:
        """目前得到最多条件支持的候选，以及它满足的条件。"""
        groups: list[tuple[str, set[str]]] = []
        for e in self.entries:
            if e.verdict != SUPPORTS or e.constraint not in self.ids or e.about == "?":
                continue
            for i, (name, got) in enumerate(groups):
                if same(name, e.about):
                    groups[i] = (max(name, e.about, key=len), got | {e.constraint})
                    break
            else:
                groups.append((e.about, {e.constraint}))
        name, got = max(groups, key=lambda g: len(g[1]), default=("", set()))
        return name, [c for c in self.ids if c in got]

    def render(self, per_constraint: int = 4) -> str:
        lines = [f"Answer required: {self.target}"]
        for c in self.constraints:
            groups: list[tuple[str, str, list[str]]] = []
            for e in self.entries:
                if e.constraint != c.id or e.verdict == RELATED:
                    continue
                for i, (about, verdict, ids) in enumerate(groups):
                    if verdict == e.verdict and same(about, e.about):
                        groups[i] = (max(about, e.about, key=len), verdict, ids + [e.evidence])
                        break
                else:
                    groups.append((e.about, e.verdict, [e.evidence]))
            marks = "; ".join(
                f"{'+' if v == SUPPORTS else 'x'} {about} ({', '.join(ids[-3:])})"
                for about, v, ids in groups[-per_constraint:]
            )
            after = f" [after {', '.join(c.depends_on)}]" if c.depends_on else ""
            lines.append(f"{c.id}{after} {c.text}\n    -> {marks or 'no evidence yet'}")
        return "\n".join(lines)

    def evidence_for(self, constraint: str) -> list[str]:
        return [e.evidence for e in self.entries if e.constraint == constraint and e.verdict != RELATED]

    def snapshot(self) -> dict:
        return dict(
            target=self.target,
            constraints=[c.__dict__ for c in self.constraints],
            entries=[e.__dict__ for e in self.entries],
        )
