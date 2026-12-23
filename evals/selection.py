"""离线比较择优规则：给历史运行里每一次提交的答案判分，再看不同规则会选中哪一个。

判分结果按（题号，答案）缓存在 runs/proposals.json，不重复花钱。
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections import defaultdict

from evals.data import questions
from evals.judge import JUDGE, template
from evals.run import LIMIT, RUNS
from websearch_agent.cost import CostLedger
from websearch_agent.ledger import same
from websearch_agent.llm import LLM

CACHE = RUNS / "proposals.json"


def proposals(run: str) -> dict[str, list[dict]]:
    out = {}
    for p in (RUNS / run).glob("*/trace.jsonl"):
        if (p.parent / "result.json").exists():
            events = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
            out[p.parent.name] = [e for e in events if e["name"] == "verify"]
    return out


async def judge_all(runs: list[str]) -> dict[str, bool]:
    done, Q, T = json.loads(CACHE.read_text()) if CACHE.exists() else {}, questions(), template()
    llm, sem = LLM(CostLedger(RUNS / "cost.jsonl", LIMIT), max_concurrency=16), asyncio.Semaphore(16)

    async def one(q: str, answer: str) -> None:
        key = f"{q}|{answer}"
        async with sem:
            text = f"Explanation: \nExact Answer: {answer}\nConfidence: 50%"
            r = await llm.chat(
                [
                    {
                        "role": "user",
                        "content": T.format(question=Q[q]["question"], response=text, correct_answer=Q[q]["answer"]),
                    }
                ],
                JUDGE,
                temperature=0,
                max_tokens=900,
                purpose="judge",
            )
        hit = re.findall(r"^\s*correct:\s*(yes|no)", r.content.replace("*", ""), re.I | re.M)
        done[key] = bool(hit) and hit[-1].lower() == "yes"

    need = {(q, e["answer"]) for run in runs for q, es in proposals(run).items() for e in es} - {
        tuple(k.split("|", 1)) for k in done
    }
    before = llm.ledger.total
    await asyncio.gather(*(one(*x) for x in need))
    await llm.close()
    CACHE.write_text(json.dumps(done, ensure_ascii=False))
    print(f"新判 {len(need)} 个答案，花费 {llm.ledger.total - before:.2f} 元")
    return done


def counts(e: dict) -> tuple[int, int, int]:
    v = [c[0] for c in e["checks"].values()]
    return v.count("supported"), v.count("contradicted"), max(1, len(v))


def old(es):
    return max(enumerate(es), key=lambda x: (counts(x[1])[0] / counts(x[1])[2] - counts(x[1])[1], x[0]))[1]


def ratio(es):
    return max(enumerate(es), key=lambda x: ((counts(x[1])[0] - counts(x[1])[1]) / counts(x[1])[2], x[0]))[1]


def voted(es, bonus=0.1):
    """支持减反驳的比例，再加上「在几次不同尝试里被独立提出」的奖励。"""

    def score(e):
        s, c, n = counts(e)
        again = {x["attempt"] for x in es if same(x["answer"], e["answer"])}
        return (s - c) / n + bonus * (len(again) - 1)

    return max(enumerate(es), key=lambda x: (score(x[1]), x[0]))[1]


if __name__ == "__main__":
    runs = sys.argv[1:]
    truth = asyncio.run(judge_all(runs))
    for run in runs:
        rows = {q: es for q, es in proposals(run).items() if es}
        right = lambda f, rows=rows: sum(truth[f"{q}|{f(es)['answer']}"] for q, es in rows.items())
        any_right = sum(any(truth[f"{q}|{e['answer']}"] for e in es) for q, es in rows.items())
        print(
            f"{run} 有提交的题 {len(rows)}：旧规则 {right(old)}，按比例 {right(ratio)}，加重复提出奖励 {right(voted)}，"
            f"上限（提交过正确答案） {any_right}"
        )
    bins = defaultdict(lambda: [0, 0])
    for run in runs:
        for q, es in proposals(run).items():
            for e in es:
                s, c, n = counts(e)
                b = min(5, int(((s - c) / n) * 5 + 1e-9)) if s > c else 0
                bins[b][0] += 1
                bins[b][1] += truth[f"{q}|{e['answer']}"]
    print(
        "全部提交按（支持-反驳）比例分箱的正确率：",
        {f"{b / 5:.1f}+": f"{100 * k / n:.0f}% ({k}/{n})" for b, (n, k) in sorted(bins.items())},
    )
