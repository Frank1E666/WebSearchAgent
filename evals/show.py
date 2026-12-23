"""查看一道题的轨迹：python -m evals.show <运行名> <题号> [每段最多字符]"""

import json
import sys

from evals.run import RUNS

if __name__ == "__main__":
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 400
    for line in (RUNS / sys.argv[1] / sys.argv[2] / "trace.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        k = e["name"]
        if k == "plan":
            print("规划", {x: e.get(x) for x in ("draft", "checked", "fallback")}, "目标:", e["ledger"]["target"])
            [print("  ", c["id"], c["depends_on"] or "", c["text"][:160]) for c in e["ledger"]["constraints"]]
        elif k == "think":
            print(f"\n== 第{e['round']}轮", e["text"][:n].replace("\n", " "))
            [print("   ->", name, args[:n]) for name, args in e["calls"]]
        elif k == "tool":
            print(
                "   <=", e["tool"], e["status"], f"{e['ms']}ms", str(e.get("output", ""))[:n].replace("\n", "\n      ")
            )
        elif k == "verify":
            print(
                "   核验",
                e["answer"],
                "支持",
                e["support"],
                {c: v[0] for c, v in e["checks"].items()},
                e["advice"][:200],
            )
        elif k == "llm" and e["purpose"] in ("main", "verify"):
            print(
                f"   [{e['purpose']} 入{e.get('input_tokens')} 缓存{e.get('cached_tokens')} 出{e.get('output_tokens')} 思考{e.get('reasoning_tokens')} {e['ms']}ms]"
            )
        elif k in ("fold", "finish", "error", "content_removed"):
            print("  **", k, {a: b for a, b in e.items() if a not in ("trace_id", "span_id", "name", "time")})
