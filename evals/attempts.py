"""重启的作用：最终采用的答案来自第几次尝试，各次尝试之后停下来会是什么准确率。"""

import json
import sys
from collections import defaultdict

from evals.report import load
from evals.run import RUNS

if __name__ == "__main__":
    for run in sys.argv[1:]:
        rows, used, stats = load(run), defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0, 0.0, 0])
        for q, r in rows.items():
            events = [json.loads(x) for x in (RUNS / run / q / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
            checks = [e for e in events if e["name"] == "verify"]
            chosen = [e["attempt"] for e in checks if e["answer"] == r["answer"]]
            k = chosen[-1] if chosen else 0
            used[k][0] += 1
            used[k][1] += r["correct"]
            n = r["counts"]["attempts"]
            stats[n][0] += 1
            stats[n][1] += r["correct"]
            stats[n][2] += r["yuan"]
            stats[n][3] += r["rounds"]
        print(run, "采用的答案来自第几次尝试:", {k: f"{c}/{n} 对" for k, (n, c) in sorted(used.items())})
        for n, (count, ok, yuan, rounds) in sorted(stats.items()):
            print(
                f"   共尝试 {n} 次的题 {count:2d} 道，答对 {ok:2d}，平均 {yuan / count:.3f} 元，{rounds / count:.0f} 轮"
            )
