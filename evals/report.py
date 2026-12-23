"""汇总一次或多次运行：准确率与置信区间、证据召回、失败归因、校准误差、成本。多个运行按共同题目配对比较。"""

from __future__ import annotations

import json
import math
import random
import statistics as st
import sys

from evals.data import qrels
from evals.run import RUNS


def load(name: str) -> dict[str, dict]:
    out = {}
    for p in (RUNS / name).glob("*/result.json"):
        r, j = json.loads(p.read_text(encoding="utf-8")), p.parent / "judge.json"
        if j.exists():
            out[p.parent.name] = dict(r, correct=json.loads(j.read_text(encoding="utf-8"))["correct"])
    return out


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if not n:
        return 0.0, 0.0
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return mid - half, mid + half


def ece(rows: list[dict], bins: int = 10) -> float:
    """按置信度分箱的期望校准误差。"""
    total = 0.0
    for b in range(bins):
        inside = [r for r in rows if min(bins - 1, int(r["confidence"] * bins / 100)) == b]
        if inside:
            gap = st.mean(r["correct"] for r in inside) - st.mean(r["confidence"] for r in inside) / 100
            total += len(inside) / len(rows) * abs(gap)
    return total


def cause(q: str, r: dict, gold: dict, evidence: dict) -> str:
    """错题归因。金标文档是人工标注的、内容包含最终答案的文档。"""
    if r["correct"]:
        return "答对"
    if r["stop"] == "error" or not r["answer"]:
        return "没有给出答案"
    if gold[q] & set(r["read"]):
        return "利用缺口：打开过含答案的文档仍答错"
    if gold[q] & set(r["retrieved"]):
        return "选择缺口：搜到含答案的文档但没打开"
    if evidence[q] & set(r["retrieved"]):
        return "追踪缺口：搜到部分证据，没有追到含答案的文档"
    return "检索缺口：没有搜到任何标注证据"


def summary(rows: dict[str, dict]) -> dict:
    gold, evidence, R, n = qrels("gold"), qrels("evidence"), list(rows.values()), len(rows)
    k = sum(r["correct"] for r in R)
    lo, hi = wilson(k, n)
    seen = lambda key: st.mean(len(evidence[q] & set(r[key])) / len(evidence[q]) for q, r in rows.items())
    sure = [r for r in R if r["status"] == "verified"]
    tokens = [r["usage"]["input"] + r["usage"]["output"] for r in R]
    right = [(q, r) for q, r in rows.items() if r["correct"]]
    grounded = sum(bool((gold[q] | evidence[q]) & set(r["retrieved"])) for q, r in right)
    causes: dict[str, int] = {}
    for q, r in rows.items():
        c = cause(q, r, gold, evidence)
        causes[c] = causes.get(c, 0) + 1
    return {
        "题数": n,
        "准确率": f"{100 * k / n:.1f}% ({k}/{n})，95% 区间 {100 * lo:.0f}~{100 * hi:.0f}%",
        "证据召回 搜到/打开": f"{100 * seen('retrieved'):.1f}% / {100 * seen('read'):.1f}%",
        "有据答对": f"{100 * grounded / n:.1f}% ({grounded}/{n})，另有 {len(right) - grounded} 题答对但没有搜到任何标注证据，可能来自模型记忆",
        "通过核验的答案": f"{len(sure)} 个，其中正确 {100 * st.mean(r['correct'] for r in sure):.0f}%"
        if sure
        else "0 个",
        "校准误差": f"{100 * ece(R):.1f}%",
        "平均 token": f"{st.mean(tokens) / 1000:.0f}k",
        "缓存命中": f"{100 * sum(r['usage']['cached'] for r in R) / max(1, sum(r['usage']['input'] for r in R)):.0f}%",
        "平均费用": f"{st.mean(r['yuan'] for r in R):.3f} 元",
        "平均耗时": f"{st.mean(r['seconds'] for r in R):.0f}s",
        "平均轮数": f"{st.mean(r['rounds'] for r in R):.1f}",
        "平均搜索": f"{st.mean(r['counts'].get('search', 0) for r in R):.1f}",
        "归因": dict(sorted(causes.items(), key=lambda x: -x[1])),
    }


def paired(a: dict, b: dict, trials: int = 10_000) -> str:
    """同一批题上的配对比较：准确率差的自助法区间，以及 McNemar 精确检验。"""
    ids = sorted(set(a) & set(b))
    d = [a[q]["correct"] - b[q]["correct"] for q in ids]
    rng = random.Random(0)
    boot = sorted(sum(rng.choices(d, k=len(d))) / len(d) for _ in range(trials))
    win, lose = d.count(1), d.count(-1)
    m = win + lose
    p = min(1.0, 2 * sum(math.comb(m, i) for i in range(min(win, lose) + 1)) / 2**m) if m else 1.0
    return (
        f"共同 {len(ids)} 题，差 {100 * sum(d) / len(d):+.1f} 个百分点，95% 区间 {100 * boot[int(0.025 * trials)]:+.1f}~"
        f"{100 * boot[int(0.975 * trials)]:+.1f}，只有前者对 {win} 题，只有后者对 {lose} 题，McNemar p={p:.3g}"
    )


if __name__ == "__main__":
    runs = {n: load(n) for n in sys.argv[1:]}
    for n, rows in runs.items():
        print(f"\n== {n}")
        [print(f"  {k}：{v}") for k, v in summary(rows).items()] if rows else print("  没有已判分的结果")
    names = list(runs)
    for other in names[1:]:
        print(f"\n{names[0]} 对 {other}：{paired(runs[names[0]], runs[other])}")
