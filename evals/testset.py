"""测试集的比较，评测报告里的数字都由它给出。

python -m evals.testset                    用公开的逐题结果重算，不需要密钥和基准数据
python -m evals.testset 正式策略 对照组       从 runs/ 里的原始记录计算，另加检索、上下文和归因，并更新逐题结果

只比较从测试集第 1 题起、两组都完成并判过分的连续一段，避免漏掉耗时更长的难题。
逐题结果里只有题号、对错和用量，没有题目和答案。
"""

from __future__ import annotations

import csv
import json
import statistics as st
import sys
from pathlib import Path

from evals.data import qrels, split
from evals.report import cause, ece, load, paired, wilson
from evals.run import RUNS

NAMES = ("本项目", "朴素 ReAct")
PUBLISHED = Path(__file__).with_name("测试集逐题结果.csv")
COLUMNS = {
    "correct": int,
    "status": str,
    "stop": str,
    "support": float,
    "confidence": int,
    "attempts": int,
    "tokens": int,
    "yuan": float,
    "seconds": float,
}
Rows = dict[str, dict]


def flat(r: dict) -> dict:
    v = [c["verdict"] for c in r["checks"].values()]
    return {
        "correct": int(r["correct"]),
        "status": r["status"],
        "stop": r["stop"],
        "support": round(v.count("supported") / len(v), 4) if v else 0.0,
        "confidence": r["confidence"],
        "attempts": r["counts"].get("attempts", 1),
        "tokens": r["usage"]["input"] + r["usage"]["output"],
        "yuan": round(r["yuan"], 5),
        "seconds": round(r["seconds"], 1),
    }


def publish(A: Rows, B: Rows, order: list[str]) -> None:
    with PUBLISHED.open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(["question_id", *(f"{arm}_{c}" for arm in ("agent", "react") for c in COLUMNS)])
        for q in order:
            out.writerow([q, *(R[q][c] if q in R else "" for R in (A, B) for c in COLUMNS)])


def published() -> tuple[Rows, Rows]:
    A, B = {}, {}
    with PUBLISHED.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            for R, arm in ((A, "agent"), (B, "react")):
                if row[f"{arm}_correct"]:
                    R[row["question_id"]] = {c: kind(row[f"{arm}_{c}"]) for c, kind in COLUMNS.items()}
    return A, B


def share(rows) -> str:
    rows = list(rows)
    k, n = sum(r["correct"] for r in rows), len(rows)
    return f"{100 * k / n:.1f}%（{k}/{n}）" if n else "0 题"


def compare(A: Rows, B: Rows, order: list[str]) -> str:
    """两组都完成的连续一段上的比较。order 是测试集顺序。"""
    ids = order[: next((i for i, q in enumerate(order) if q not in A or q not in B), len(order))]
    mean = lambda R, key, S=ids: st.mean(R[q][key] for q in S)  # noqa: E731
    lines = [f"正式策略完成 {len(A)} 题，{share(A.values())}。以下比较两组都完成的前 {len(ids)} 题。", ""]
    for name, R in zip(NAMES, (A, B), strict=True):
        rows = [R[q] for q in ids]
        lo, hi = wilson(sum(r["correct"] for r in rows), len(rows))
        lines.append(
            f"{name}：准确率 {share(rows)}，95% 区间 {100 * lo:.0f}% 到 {100 * hi:.0f}%，费用 {mean(R, 'yuan'):.3f} 元，"
            f"token {mean(R, 'tokens') / 1e4:.1f} 万，耗时 {mean(R, 'seconds'):.0f} 秒，校准误差 {100 * ece(rows):.1f}%"
        )
    lines += ["配对：" + paired({q: A[q] for q in ids}, {q: B[q] for q in ids}), ""]

    hard = [q for q in ids if B[q]["stop"] == "budget"]
    for title, S in (("没有用完", [q for q in ids if q not in hard]), ("用完", hard)):
        if S:
            each = "，".join(
                f"{name} {share(R[q] for q in S)} {mean(R, 'yuan', S):.3f} 元"
                for name, R in zip(NAMES, (A, B), strict=True)
            )
            lines.append(f"对照组{title}预算的 {len(S)} 题：{each}")
    capped = {q: A[q]["correct"] and (q not in hard or A[q]["yuan"] <= B[q]["yuan"]) for q in ids}
    lines.append(f"难题上花费超过对照组就算错时，本项目答对 {sum(capped.values())} 题")

    ours = [A[q] for q in ids]
    groups = (
        ("全部约束有证据", [r for r in ours if r["status"] == "verified"]),
        ("达到接受门槛", [r for r in ours if r["stop"] == "accepted"]),
        ("没有达到门槛", [r for r in ours if r["stop"] != "accepted"]),
        ("支持率低于六成", [r for r in ours if r["support"] < 0.6]),
        ("一次尝试就结束", [r for r in ours if r["attempts"] == 1]),
    )
    return "\n".join([*lines, "", *(f"{title}：{share(rows)}" for title, rows in groups)])


def traces(name: str, rows: Rows) -> str:
    """需要原始轨迹和人工标注才能算的部分。"""
    gold, evidence = qrels("gold"), qrels("evidence")
    seen = st.mean(len(evidence[q] & set(r["retrieved"])) / len(evidence[q]) for q, r in rows.items())
    memo = sum(r["correct"] and not (gold[q] | evidence[q]) & set(r["retrieved"]) for q, r in rows.items())
    sizes = sorted(
        e["input_tokens"]
        for q in rows
        for e in map(json.loads, (RUNS / name / q / "trace.jsonl").read_text(encoding="utf-8").splitlines())
        if e["name"] == "llm" and e.get("purpose") == "main" and e.get("status") == "ok"
    )
    causes: dict[str, int] = {}
    for q, r in rows.items():
        causes[cause(q, r, gold, evidence)] = causes.get(cause(q, r, gold, evidence), 0) + 1
    return (
        f"\n{name}：证据召回 {100 * seen:.1f}%，主模型单次输入中位数 {sizes[len(sizes) // 2]}，"
        f"答对但没搜到标注证据 {memo} 题\n  归因 {causes}"
    )


def main(ours: str, base: str, limit: int = 140) -> None:
    raw, order = [load(ours), load(base)], split("test")[:limit]
    A, B = ({q: flat(R[q]) for q in order if q in R} for R in raw)
    print(compare(A, B, order))
    ids = order[: next((i for i, q in enumerate(order) if q not in A or q not in B), len(order))]
    for name, R in zip((ours, base), raw, strict=True):
        print(traces(name, {q: R[q] for q in ids}))
    publish(A, B, order)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        main(*sys.argv[1:])
    else:
        A, B = published()
        print(compare(A, B, list(A)))
