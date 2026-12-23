"""核验模型选型：用历史提交的原始输入重放核验，比较谁更能分清答案对错。

python -m evals.verifier_bench <运行名...> --model qwen3.8-flash [--thinking] [--n 120]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random

from evals.run import LIMIT, RUNS
from evals.selection import CACHE
from websearch_agent.cost import CostLedger
from websearch_agent.evidence import Evidence, EvidenceStore
from websearch_agent.ledger import Constraint, Ledger
from websearch_agent.llm import LLM, LLMError
from websearch_agent.verifier import verify


def cases(runs: list[str]) -> list[dict]:
    truth, out = json.loads(CACHE.read_text()), []
    for run in runs:
        for p in sorted((RUNS / run).glob("*/checkpoint.json")):
            q, state = p.parent.name, json.loads(p.read_text(encoding="utf-8"))
            items = {e["id"]: Evidence(**e) for e in state["evidence"]}
            plans = {}
            for line in (p.parent / "trace.jsonl").read_text(encoding="utf-8").splitlines():
                e = json.loads(line)
                if e["name"] == "plan":
                    plans[e["attempt"]] = e["ledger"]
                if e["name"] == "verify" and f"{q}|{e['answer']}" in truth and set(e["pool"]) <= set(items):
                    out.append(
                        dict(
                            q=q,
                            question=state["question"],
                            event=e,
                            plan=plans[e["attempt"]],
                            items=items,
                            right=truth[f"{q}|{e['answer']}"],
                        )
                    )
    return out


def auc(rows: list[tuple[float, bool]]) -> float:
    pos, neg = [s for s, y in rows if y], [s for s, y in rows if not y]
    return sum((a > b) + 0.5 * (a == b) for a in pos for b in neg) / max(1, len(pos) * len(neg))


def report(name: str, rows: list[tuple[float, float, bool, bool, bool]], yuan: float) -> None:
    """rows: 支持比例, 支持减反驳, 是否有反驳, 形式是否合适, 答案是否正确"""
    line = f"{name:28s} AUC {auc([(m, y) for _, m, _, _, y in rows]):.3f}"
    for t in (0.6, 0.8, 1.0):
        got = [y for s, _, c, f, y in rows if s >= t - 1e-9 and not c and f]
        line += f" | 门槛{t}: 精度 {100 * sum(got) / max(1, len(got)):3.0f}% 召回 {100 * sum(got) / max(1, sum(r[4] for r in rows)):3.0f}%"
    print(line + f" | {yuan:.3f} 元", flush=True)


async def main(a: argparse.Namespace) -> None:
    C = cases(a.runs)
    random.Random(0).shuffle(C)
    C = C[: a.n]
    print(f"{len(C)} 次提交，其中答案正确 {sum(c['right'] for c in C)}")
    old = [
        (
            c["event"]["support"],
            c["event"]["support"]
            - sum(v[0] == "contradicted" for v in c["event"]["checks"].values()) / max(1, len(c["event"]["checks"])),
            any(v[0] == "contradicted" for v in c["event"]["checks"].values()),
            c["event"]["fits"],
            c["right"],
        )
        for c in C
    ]
    report("记录中的 qwen3.5-flash", old, 0)
    llm = LLM(CostLedger(RUNS / "cost.jsonl", LIMIT), max_concurrency=16)
    for model in a.model:
        before = llm.ledger.total

        async def one(c: dict, model: str = model):
            store, e = EvidenceStore(), c["event"]
            store.items = c["items"]
            ledger = Ledger(c["plan"]["target"], [Constraint(**x) for x in c["plan"]["constraints"]])
            try:
                v = await verify(
                    llm,
                    model.removesuffix("+think"),
                    store,
                    ledger,
                    c["question"],
                    e["answer"],
                    e["explanation"],
                    e["pool"],
                    thinking=model.endswith("+think"),
                    tag="verifier_bench",
                )
            except LLMError:
                return None
            return v.support, v.margin, bool(v.ids("contradicted")), v.fits, c["right"]

        rows = [r for r in await asyncio.gather(*(one(c) for c in C)) if r]
        report(model, rows, llm.ledger.total - before)
    await llm.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("runs", nargs="+")
    p.add_argument("--model", nargs="+", default=[])
    p.add_argument("--n", type=int, default=120)
    asyncio.run(main(p.parse_args()))
