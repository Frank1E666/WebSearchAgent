"""联网回归：旧版 v4.5 反复测试过的 7 道题，每题重复若干次。

python -m evals.live <运行名> [--repeat 3]。答案必须包含全部要点才算对。只缓存网页，不缓存搜索结果以外的内容，
同一道题的重复运行共用搜索缓存，节省搜索次数。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics as st
from pathlib import Path

from evals.run import LIMIT, RUNS
from websearch_agent.agent import Agent, Config
from websearch_agent.backends.cached import CachedBackend
from websearch_agent.backends.web import WebBackend
from websearch_agent.cost import CostLedger
from websearch_agent.llm import LLM


async def main(a: argparse.Namespace) -> None:
    items = json.loads((Path(__file__).parent / "live_questions.json").read_text(encoding="utf-8"))
    llm, web = LLM(CostLedger(RUNS / "cost.jsonl", LIMIT), max_concurrency=12), WebBackend()
    backend, sem, rows = CachedBackend(web, RUNS / "webcache"), asyncio.Semaphore(4), []

    async def one(x: dict, k: int) -> None:
        async with sem:
            r = await Agent(llm, backend, Config()).run(
                x["question"], RUNS / a.name / f"{x['id']}-{k}", tag=f"{a.name}/{x['id']}"
            )
            ok = all(w.lower() in r.answer.lower() for w in x["accept"])
            rows.append((x["id"], ok, r))
            print(
                f"{x['id']:16s} {'对' if ok else '错'} {r.status:12s} 轮{r.rounds:2d} 搜{r.counts.get('search', 0):2d} "
                f"读{r.counts.get('read', 0):2d} {r.seconds:4.0f}s {r.yuan:.4f}元 {r.answer[:70]}",
                flush=True,
            )

    await asyncio.gather(*(one(x, k) for x in items for k in range(a.repeat)))
    await llm.close()
    await web.close()
    print(
        f"\n答对 {sum(ok for _, ok, _ in rows)}/{len(rows)}，全部条件有证据 {sum(r.status == 'verified' for *_, r in rows)}，"
        f"平均 {st.mean(r.seconds for *_, r in rows):.0f}s、{st.mean(r.yuan for *_, r in rows):.4f} 元，"
        f"实际搜索请求 {backend.misses} 次请求中含网页，命中缓存 {backend.hits}"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("name")
    p.add_argument("--repeat", type=int, default=3)
    asyncio.run(main(p.parse_args()))
