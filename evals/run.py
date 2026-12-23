"""批量评测：python -m evals.run <运行名> --split dev --n 20 [--arm full] [--set main_model=... thinking=false]

每题一个目录，已有 result.json 的题会跳过，因此中断后重跑会接着做。费用累计记在 runs/cost.jsonl，超过上限立即停止。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import shutil
import time
from pathlib import Path

from evals.baseline import Baseline
from evals.data import ROOT, questions, split
from evals.variants import VARIANTS, build
from websearch_agent.agent import Config
from websearch_agent.backends.corpus import CorpusBackend
from websearch_agent.cost import BudgetExceeded, CostLedger
from websearch_agent.llm import LLM

RUNS = Path(__file__).resolve().parent.parent / "runs"
LIMIT = float(os.environ.get("WSA_COST_LIMIT") or 95)  # 全部评测合计的费用上限，单位元


def spoiled(trace: Path) -> str:
    """费用触顶或账户欠费会让任务提前结束，这样的结果不能算数。返回原因，正常时返回空字符串。"""
    for line in trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []:
        e = json.loads(line)
        if e["name"] == "error" and (e.get("kind") == "budget" or "Arrearage" in str(e.get("detail"))):
            return "费用达到上限" if e.get("kind") == "budget" else "账户欠费"
    return ""


def overrides(pairs: list[str]) -> dict:
    kinds, out = {f.name: f.type for f in dataclasses.fields(Config)}, {}
    for pair in pairs:
        key, value = pair.split("=", 1)
        kind = kinds[key]
        out[key] = (
            value.lower() == "true"
            if kind == "bool"
            else int(value)
            if kind == "int"
            else float(value)
            if kind == "float"
            else value
        )
    return out


async def main(a: argparse.Namespace) -> None:
    ledger = CostLedger(RUNS / "cost.jsonl", LIMIT)
    llm, config = LLM(ledger, max_concurrency=a.jobs * 3), Config(**overrides(a.set))
    source = CorpusBackend(ROOT / "index")
    agent = Baseline(llm, source, config) if a.arm == "baseline" else build(a.variant, llm, source, config)
    Q, out, start, before = questions(), RUNS / a.name, time.time(), ledger.total
    out.mkdir(parents=True, exist_ok=True)
    (out / "config.json").write_text(
        json.dumps(
            dict(arm=a.arm, variant=a.variant, split=a.split, n=a.n, **dataclasses.asdict(agent.config)), indent=1
        )
    )
    todo = [q for q in split(a.split)[a.skip : a.skip + a.n] if not (out / q / "result.json").exists()]
    sem, done = asyncio.Semaphore(a.jobs), []

    halted: list[str] = []

    async def one(q: str) -> None:
        async with sem:
            if halted or time.time() - start > a.minutes * 60:
                return
            ledger.check()
            if a.reserve and LIMIT - ledger.total < a.reserve * a.jobs:
                halted.append("剩余额度只够跑完已派发的题")
                print(f"停止派发：{halted[0]}，第一道没有派发的题是 {q}", flush=True)
                return
            for old in (out / q).glob("trace.jsonl"):
                old.unlink()
            try:
                r = await agent.run(Q[q]["question"], out / q, tag=f"{a.name}/{q}")
            except BudgetExceeded as error:
                halted.append(str(error))
                shutil.rmtree(out / q, ignore_errors=True)
                print("停止：", error, flush=True)
                return
            reason = spoiled(out / q / "trace.jsonl")
            if reason:  # 丢弃这道题并停止派发新题，恢复后用同一命令续跑
                halted.append(reason)
                shutil.rmtree(out / q, ignore_errors=True)
                print(f"停止：{reason}，{q} 作废", flush=True)
                return
            (out / q).mkdir(exist_ok=True)
            (out / q / "result.json").write_text(json.dumps(dataclasses.asdict(r), ensure_ascii=False, indent=1))
            done.append(r)
            print(
                f"{q} {r.stop} {r.status} 轮{r.rounds} 搜{r.counts.get('search', 0)} 读{r.counts.get('read', 0)} "
                f"{sum(r.usage[k] for k in ('input', 'output')) // 1000}k {r.yuan:.3f}元 {r.seconds:.0f}s",
                flush=True,
            )

    await asyncio.gather(*(one(q) for q in todo))
    await llm.close()
    print(
        f"完成 {len(done)}/{len(todo)}，本次 {ledger.total - before:.2f} 元，累计 {ledger.total:.2f} 元，{time.time() - start:.0f}s"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("name")
    p.add_argument("--arm", default="full", choices=("full", "baseline"))
    p.add_argument("--variant", default="", choices=VARIANTS)
    p.add_argument("--split", default="dev")
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--skip", type=int, default=0)
    p.add_argument("--jobs", type=int, default=8)
    p.add_argument("--minutes", type=float, default=30)
    p.add_argument(
        "--reserve", type=float, default=0, help="每道在跑的题预留多少元，额度不够时不再派发，避免难题被截断"
    )
    p.add_argument("--set", nargs="*", default=[])
    asyncio.run(main(p.parse_args()))
