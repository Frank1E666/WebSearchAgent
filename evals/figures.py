"""由运行数据生成报告里的两张图（SVG）。

python -m evals.figures 正式策略运行名 基线运行名 [--labels 名称1 名称2]
"""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path

from evals.data import split
from evals.report import load, wilson

INK, SOFT, LINE, OURS, BASE = "#17211f", "#5b6a66", "#dbe2df", "#0f7a5f", "#9aa8a3"
FONT = "font-family=\"system-ui,'Noto Sans CJK SC','PingFang SC','Microsoft YaHei',sans-serif\""
DOCS = Path(__file__).resolve().parent.parent / "docs"


def text(x, y, s, size=14, color=INK, anchor="start", weight=400) -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color}" text-anchor="{anchor}" font-weight="{weight}">{escape(str(s))}</text>'


def bar(x, y, w, h, color) -> str:
    """左端贴轴、右端圆角的横条。"""
    r = min(4, w)
    return f'<path d="M{x:.1f} {y}h{w - r:.1f}a{r} {r} 0 0 1 {r} {r}v{h - 2 * r}a{r} {r} 0 0 1 -{r} {r}h-{w - r:.1f}z" fill="{color}"/>'


def svg(w, h, title, body) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{escape(title)}" {FONT}>'
        f'<rect width="{w}" height="{h}" fill="#ffffff"/>{text(24, 34, title, 17, weight=600)}{"".join(body)}</svg>'
    )


def accuracy(rows: list[tuple[str, dict]]) -> str:
    x0, span, out = 250, 430, []
    for v in (0, 25, 50, 75, 100):
        x = x0 + span * v / 100
        out += [
            f'<path d="M{x} 62V{78 + len(rows) * 58}" stroke="{LINE}"/>',
            text(x, 96 + len(rows) * 58, f"{v}%", 12, SOFT, "middle"),
        ]
    for i, (name, R) in enumerate(rows):
        n, k = len(R), sum(r["correct"] for r in R.values())
        lo, hi = wilson(k, n)
        y, p, yuan = 76 + i * 58, k / n, sum(r["yuan"] for r in R.values()) / n
        out += [
            text(x0 - 14, y + 13, name, 14, anchor="end", weight=600 if i == 0 else 400),
            text(x0 - 14, y + 31, f"每题 {yuan:.3f} 元", 12, SOFT, "end"),
            bar(x0, y, span * p, 26, OURS if i == 0 else BASE),
            f'<path d="M{x0 + span * lo:.1f} {y + 13}H{x0 + span * hi:.1f}M{x0 + span * lo:.1f} {y + 8}v10M{x0 + span * hi:.1f} {y + 8}v10" stroke="{INK}" stroke-width="1.5"/>',
            text(x0 + span * hi + 10, y + 18, f"{100 * p:.1f}%（{k}/{n}）", 14, weight=600),
        ]
    return svg(800, 118 + len(rows) * 58, "BrowseComp-Plus 准确率，横线为 95% 置信区间", out)


def reliability(R: dict) -> str:
    bins = [
        ("低于 20%", 0, 0.2),
        ("20% 到 40%", 0.2, 0.4),
        ("40% 到 60%", 0.4, 0.6),
        ("60% 到 80%", 0.6, 0.8),
        ("80% 到 100%", 0.8, 1),
        ("全部支持", 1, 2),
    ]
    x0, span, out = 150, 480, []
    for v in (0, 50, 100):
        x = x0 + span * v / 100
        out += [
            f'<path d="M{x} 62V{70 + len(bins) * 38}" stroke="{LINE}"/>',
            text(x, 88 + len(bins) * 38, f"{v}%", 12, SOFT, "middle"),
        ]
    for i, (name, lo, hi) in enumerate(bins):
        got = []
        for r in R.values():
            v = [c["verdict"] for c in r["checks"].values()]
            m = (v.count("supported") - v.count("contradicted")) / len(v) if v else 0
            if lo <= max(0, m) < hi:
                got.append(r["correct"])
        y, p = 70 + i * 38, sum(got) / len(got) if got else 0
        out += [
            text(x0 - 12, y + 16, name, 13, anchor="end"),
            bar(x0, y, max(2, span * p), 22, OURS),
            text(
                x0 + span * p + 10,
                y + 16,
                f"{100 * p:.0f}%（{sum(got)}/{len(got)}）" if got else "没有样本",
                13,
                weight=600,
            ),
        ]
    return svg(760, 108 + len(bins) * 38, "核验支持率越高，答案越可靠：各支持率区间的实际正确率", out)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("runs", nargs="+")
    p.add_argument("--labels", nargs="+", required=True)
    a = p.parse_args()
    data = [load(r) for r in a.runs]
    order = split("test")
    n = next((i for i, q in enumerate(order) if any(q not in d for d in data)), len(order))
    data = [{q: d[q] for q in order[:n]} for d in data]  # 只画各组都完成的连续一段，与 evals.testset 一致
    (DOCS / "准确率对比.svg").write_text(accuracy(list(zip(a.labels, data, strict=True))), encoding="utf-8")
    (DOCS / "核验可靠性.svg").write_text(reliability(data[0]), encoding="utf-8")
    print("已生成 docs/准确率对比.svg 和 docs/核验可靠性.svg")
