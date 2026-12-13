"""Post-hoc candidate-order sensitivity and an independent check of every selection."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import sys

from .agent import save_json
from .audit import require
from .evaluate import deny_network
from .hotpot import ARMS, INPUTS, N, items, make_index, predict
from .hotpot_score import paired
from .sources import DEFAULT_CACHE, ROOT, digest, read_json

BASE = ROOT / "docs" / "research-v1" / "results" / "hotpot"
MORE = (*ARMS, "named_first")


def select(path, output):
    output.mkdir(exist_ok=False, parents=True)
    target = output/"diagnostic-windows.jsonl.gz"
    with gzip.GzipFile(str(target), "xb", mtime=0) as stream:
        for item in items(path, INPUTS):
            uid, ctx, q = item["id"], item["context"], item["question"]
            order = sorted(range(len(ctx["title"])), key=lambda j: digest((uid+"\0"+ctx["title"][j]).encode()))
            idx = make_index({k: [fields[j] for j in order] for k, fields in ctx.items()})
            row = {"id": uid, "named_first": predict(make_index(ctx), q, "named_first")}
            for arm in MORE:
                data = predict(idx, q, arm)
                for win in data["windows"]:
                    win[0] = order[win[0]]
                for edge in data["links"]:
                    edge[1] = order[edge[1]]
                row[arm+"_permuted"] = data
            stream.write((json.dumps(row, separators=(",", ":"))+"\n").encode())
    save_json(output/"manifest.json", {"sha256": digest(target.read_bytes()), "columns": INPUTS,
                                      "rule": "ascending SHA-256 of id NUL title"})


def support(row):
    """Reconstruct each sentence directly by incremental offsets, including malformed labels."""
    ctx, gold = row["context"], row["supporting_facts"]
    mapping = {}
    for doc, (title, sentences) in enumerate(zip(ctx["title"], ctx["sentences"], strict=True)):
        offset = 0
        for i, sentence in enumerate(sentences):
            if sentence.strip():
                first = offset + sentence.index(sentence.strip())
                mapping[(title, i)] = (doc, first, first + len(sentence.strip()))
            offset += len(sentence)
    return [mapping.get(pair) for pair in zip(gold["title"], gold["sent_id"], strict=True)]


def inspect_links(ctx, predicted):
    for step, doc, a, b in predicted["links"]:
        windows = predicted["windows"]
        require(0 < step < len(windows), "invalid_edge")
        require(any(doc == earlier and lo <= a < b <= hi for earlier, lo, hi in windows[:step]),
                "unread_reference")
        title = ctx["title"][windows[step][0]]
        match = "".join(ctx["sentences"][doc])[a:b]
        require(" ".join(title.casefold().split()).startswith(" ".join(match.casefold().split())),
                "invalid_reference")
    return sum(link[0] == 1 for link in predicted["links"])


def inspect_k(selection, facts, k):
    windows = selection["windows"][:k]
    return sum(fact is not None and any(fact[0] == doc and fact[1] >= a and fact[2] <= b
                                        for doc, a, b in windows) for fact in facts)


def compare(rows):
    totals = {key: sum(r[key]["full"] for r in rows)
              for arm in MORE for key in (arm, arm+"_permuted")}
    return {"n": len(rows), "complete": totals, "shuffled_main": paired(rows, "linked_permuted", "titles_permuted"),
            "named_vs_linked": paired(rows, "named_first", "linked"),
            "order_flips": {a: paired(rows, a+"_permuted", a) for a in MORE}}


def review(path, output, base=BASE):
    checks = [(base/"predictions.jsonl.gz", read_json(base/"metrics.json")["predictions_sha256"]),
              (base/"scored.jsonl.gz", read_json(base/"metrics.json")["scored_sha256"]),
              (output/"diagnostic-windows.jsonl.gz", read_json(output/"manifest.json")["sha256"])]
    for p, sha in checks:
        require(digest(p.read_bytes()) == sha, "prediction_artifact_changed")
    cases = items(path, ["id", "type", "context", "supporting_facts"])
    evidence, tally = {2: [], 4: []}, Counter()
    with gzip.open(checks[0][0]) as a, gzip.open(checks[1][0]) as b, gzip.open(checks[2][0]) as c:
        for task, original, previous, trial in zip(cases, a, b, c, strict=True):
            p, scores, d = json.loads(original), json.loads(previous), json.loads(trial)
            require(task["id"] == p["id"] == d["id"] == scores["k2"]["id"] == scores["k4"]["id"], "task_order")
            facts = support(task)
            selection = {**p, **d}
            selection.pop("id")
            for arm, sel in selection.items():
                tally[arm] += inspect_links(task["context"], sel)
            for k in evidence:
                row = {"type": task["type"], "count": len(task["context"]["title"])}
                for arm, sel in selection.items():
                    hits = inspect_k(sel, facts, k)
                    row[arm] = {"full": int(bool(facts) and hits == len(facts))}
                    if arm in ARMS:
                        old = scores[f"k{k}"][arm]
                        require(old["sentences"] == hits and old["full"] == row[arm]["full"], "scoring_disagrees")
                evidence[k].append(row)
    require(len(evidence[2]) == N, "incomplete_scores")
    result = {"second_step_links": dict(tally), "score_rows_checked": N * len(ARMS) * 2}
    for k, rows in evidence.items():
        result[str(k)] = {"all": compare(rows), "ten": compare([r for r in rows if r["count"] == 10])}
        for label in ("bridge", "comparison"):
            result[str(k)][label] = compare([r for r in rows if r["type"] == label])
    save_json(output/"diagnostics.json", result)
    print(result["score_rows_checked"], result["second_step_links"])
    print(result["2"]["all"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["predict", "check"])
    p.add_argument("--file", type=Path, default=DEFAULT_CACHE/"hotpot.parquet")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--base", type=Path, default=BASE)
    args = p.parse_args()
    sys.addaudithook(deny_network)
    if args.action == "predict":
        select(args.file, args.output)
    else:
        review(args.file, args.output, args.base)
