"""Hold the read window and task query constant, varying only the 520-character excerpt."""
import argparse
import json
from pathlib import Path
import sys

from .agent import save_json
from .evaluate import covers, deny_network
from .retrieval import Index, split_goals, CARD_CHARS
from .sources import DATA, DEFAULT_CACHE, ROOT, digest, load_library, read_json

INITIAL = ROOT / "docs/research-v1/results/initial"


def audit(cache):
    metrics = read_json(INITIAL / "metrics.json")
    raw = (INITIAL / "paired.jsonl").read_bytes()
    if digest(raw) != metrics["paired_sha256"]:
        raise ValueError("Initial results changed")
    groups = [json.loads(line) for line in raw.splitlines()]
    prompts = {q["id"]: q["question"] for q in read_json(DATA / "questions.json")}
    output = {}
    for lib in ("python", "frameworks"):
        index = Index(load_library(lib, cache))
        chunks = {c.key: c for c in index.chunks}
        rows = {}
        for row in groups:
            if row["corpus"] != lib or row["k"] != 4 or row["id"].startswith("unknown-"):
                continue
            qid = row["id"]
            # Use the static round-robin arm: its subquery for each window is deterministic.
            # A branch may exhaust. Reconstruct the schedule, and refuse a mismatch.
            goals = split_goals(prompts[qid])
            arm = row["arms"]["plan"]
            old, new, matched, selected = [], [], [], set()
            for step in range(4):
                if not goals:
                    break
                goal = goals.pop(0)
                ranked = index.rank(goal, selected)
                if not ranked:
                    continue
                goals.append(goal)
                c = chunks[ranked[0][1].key]
                selected.add(c.key)
                if [c.doc.key, c.start, c.end] != arm["reads"][len(old)]:
                    raise ValueError("Changed read window")
                fixed = index.fixed_excerpt(goal, c)
                length = fixed[1]-fixed[0]
                for cards, (a, b) in [(old, fixed), (new, index.excerpt(goal, c)),
                                      (matched, index.excerpt(goal, c, length))]:
                    if not 0 <= a < b <= len(c.text) or b-a > CARD_CHARS:
                        raise ValueError("Invalid excerpt size")
                    cards.append([c.doc.key, c.start+a, c.start+b])
            if old != arm["cards"]:
                raise ValueError("Initial card replay mismatch")
            rows[qid] = {"fixed": old, "sliding": new, "equal_chars": matched}
        output[lib] = rows

    labels = read_json(DATA / "labels.json")
    result = {}
    for lib, rows in output.items():
        total = sum(len(labels[k]) for k in rows)
        group = {"facts": total, "rows": rows}
        for key in ("fixed", "sliding", "equal_chars"):
            for qid, row in rows.items():
                row[key+"_hits"] = sum(covers(row[key], span) for span in labels[qid])
            group[key] = {"hits": sum(row[key+"_hits"] for row in rows.values()),
                          "full": sum(row[key+"_hits"] == len(labels[qid]) for qid, row in rows.items()),
                          "chars": sum(b-a for row in rows.values() for _, a, b in row[key])}
            if key != "fixed":
                delta = {qid: row[key+"_hits"] - row["fixed_hits"] for qid, row in rows.items()}
                group[key]["won"] = [k for k, d in delta.items() if d > 0]
                group[key]["lost"] = [k for k, d in delta.items() if d < 0]
        result[lib] = group
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.addaudithook(deny_network)
    if args.output.exists():
        raise FileExistsError(args.output)
    data = audit(args.cache)
    save_json(args.output, data)
    for k, v in data.items():
        print(k, {key: value for key, value in v.items() if key != "rows"})
