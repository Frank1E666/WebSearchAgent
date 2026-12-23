"""用独立尝试的日志离线推算不同调度策略：最多尝试几次、串行还是并行，会得到多少正确答案、花多少钱。

各次尝试互相独立，所以可以任意重排后面的尝试再取平均。被取消的尝试只有部分提交，推算结果略偏保守。
"""

import itertools
import json
import statistics as st
import sys
from collections import defaultdict

from evals.run import RUNS
from evals.selection import CACHE, counts, proposals, voted


def accepted(es: list[dict]) -> dict | None:
    """重放接受规则：第一次提交要求全部有证据，之后六成支持且没有反驳即可。"""
    for i, e in enumerate(es):
        s, c, n = counts(e)
        if e["fits"] and not c and s / n >= (1.0 if i == 0 and e["round"] < 12 else 0.6):
            return e
    return None


def costs(run: str, q: str) -> dict[int, float]:
    """按时间先后把费用摊到各次尝试：并行阶段的费用平均分。"""
    out, wave = defaultdict(float), [1]
    for line in (RUNS / run / q / "trace.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e["name"] == "attempt" and e["number"] > 1:
            wave = [2, 3, 4]
        if e["name"] == "llm" and e.get("yuan"):
            for a in wave:
                out[a] += e["yuan"] / len(wave)
    return out


if __name__ == "__main__":
    run, truth = sys.argv[1], json.loads(CACHE.read_text())
    P = proposals(run)
    C = {q: costs(run, q) for q in P}
    ok = lambda q, e: bool(e) and truth.get(f"{q}|{e['answer']}", False)
    print(run, len(P), "题")
    for k in (1, 2, 3, 4):
        right, yuan = [], []
        for order in itertools.permutations((2, 3, 4)):
            n = y = 0.0
            for q, es in P.items():
                done, final = [], None
                for a in ((1,) + order)[:k]:
                    mine = [e for e in es if e["attempt"] == a]
                    done += mine
                    y += C[q].get(a, 0.0)
                    final = accepted(mine)
                    if final:
                        break
                n += ok(q, final or (voted(done) if done else None))
            right.append(n)
            yuan.append(y / len(P))
        print(
            f"  串行最多 {k} 次：平均答对 {st.mean(right):.1f}（{100 * st.mean(right) / len(P):.1f}%），每题 {st.mean(yuan):.3f} 元"
        )
