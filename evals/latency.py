"""按环节统计模型请求的耗时、token 和费用：python -m evals.latency <运行名>"""

import json
import statistics as st
import sys
from collections import defaultdict

from evals.run import RUNS

if __name__ == "__main__":
    g, rounds = defaultdict(list), {}
    for p in (RUNS / sys.argv[1]).glob("*/trace.jsonl"):
        for line in p.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e["name"] == "llm" and e["status"] == "ok":
                g[e["purpose"]].append(e)
            if e["name"] == "think":
                rounds[p.parent.name] = e["round"]
    total = sum(e["yuan"] for v in g.values() for e in v)
    for k, v in sorted(g.items(), key=lambda x: -sum(e["yuan"] for e in x[1])):
        ms = sorted(e["ms"] for e in v)
        print(
            f"{k:11s} {len(v):5d} 次  耗时中位 {ms[len(ms) // 2] / 1000:5.1f}s  P95 {ms[int(0.95 * len(ms))] / 1000:5.1f}s  "
            f"输入 {st.mean(e['input_tokens'] for e in v):6.0f}  输出 {st.mean(e['output_tokens'] for e in v):5.0f}  "
            f"思考 {st.mean(e['reasoning_tokens'] for e in v):5.0f}  缓存 {100 * sum(e['cached_tokens'] for e in v) / sum(e['input_tokens'] for e in v):3.0f}%  "
            f"重试 {sum(e['attempts'] > 1 for e in v):3d}  费用占比 {100 * sum(e['yuan'] for e in v) / total:3.0f}%"
        )
    print("进行到的轮数", rounds)
