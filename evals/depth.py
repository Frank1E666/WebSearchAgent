"""离线重放一次运行发出的全部查询，看标注文档最好排在第几位，用来判断加深召回有没有用。不调用模型。"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor

from evals.data import ROOT, qrels
from evals.run import RUNS
from websearch_agent.backends.corpus import CorpusBackend
from websearch_agent.llm import parse_json


def queries(path) -> list[str]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e["name"] == "think":
            for name, args in e["calls"]:
                a = parse_json(args)
                if name == "search" and isinstance(a, dict):
                    out += [q for q in a.get("queries") or [] if isinstance(q, str)]
    return list(dict.fromkeys(out))


if __name__ == "__main__":
    B, gold, evidence = CorpusBackend(ROOT / "index"), qrels("gold"), qrels("evidence")
    limits = (5, 8, 10, 20, 50, 100)
    for run in sys.argv[1:]:
        paths = sorted((RUNS / run).glob("*/trace.jsonl"), key=lambda p: int(p.parent.name))
        with ThreadPoolExecutor(4) as pool:
            for name, rels in (("含答案的文档", gold), ("全部证据文档", evidence)):
                hit = dict.fromkeys(limits, 0.0)
                rows = []
                for p in paths:
                    q = p.parent.name
                    ranked = list(pool.map(lambda x: [d for d, *_ in B.rank(x, 100, 600)], queries(p)))
                    best = {d: min((r.index(d) + 1 for r in ranked if d in r), default=999) for d in rels[q]}
                    for k in limits:
                        hit[k] += sum(v <= k for v in best.values()) / len(best)
                    rows.append((q, min(best.values())))
                print(run, name, {f"前{k}": f"{100 * v / len(paths):.0f}%" for k, v in hit.items()})
                if rels is gold:
                    print("   每题最好名次", " ".join(f"{q}:{r if r < 999 else '-'}" for q, r in rows))
