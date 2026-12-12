"""Measure retrieval of all required RFC sections, without LLMs or human annotations at runtime."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from .index import ROOT, Index, load_sections

MODES = ("literal", "bm25", "title", "protocol")


def literal(docs, question):
    # PageReader's distinct-substring heuristic, here applied to RFC sections.
    terms = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]", question.lower()))
    def score(d):
        text = d.text.lower()
        return sum(t in text for t in terms)
    return sorted(docs, key=score, reverse=True)[:10]


def evaluate(index, cases):
    docs = {d.key for d in index.docs}
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Expected nonempty cases with unique IDs")
    runs = {}
    for mode in MODES:
        rows = []
        for c in cases:
            required = set(c["gold"])
            if not required or not required <= docs:
                raise ValueError(f"Missing reference sections for {c['id']}: {required - docs}")
            hits = (literal(index.docs, c["question"]) if mode == "literal"
                    else index.search(c["question"], mode, limit=10))
            keys = [h.key for h in hits]
            rows.append({"id": c["id"], "top10": keys,
                         "all_at": {str(k): required <= set(keys[:k]) for k in (1, 3, 5, 10)},
                         "missing_at_5": sorted(required - set(keys[:5]))})
        runs[mode] = {"counts": {k: sum(r["all_at"][k] for r in rows)
                                   for k in rows[0]["all_at"]}, "rows": rows}
    paired = {"gains": [], "losses": [], "both": [], "neither": []}
    categories = {(False, True): "gains", (True, False): "losses",
                  (True, True): "both", (False, False): "neither"}
    for a, b in zip(runs["bm25"]["rows"], runs["protocol"]["rows"]):
        paired[categories[a["all_at"]["5"], b["all_at"]["5"]]].append(a["id"])
    return {"sections": len(docs), "questions": len(cases), "paired_at_5": paired, "runs": runs}


def run(cache, label_path=ROOT / "cases.json"):
    result = evaluate(Index(load_sections(cache)), json.loads(label_path.read_text("utf-8")))
    result["sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                        (ROOT / "index.py", ROOT / "glossary.tsv", ROOT / "sources.json",
                         label_path, Path(__file__))}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("artifacts/my-rfc-sources"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", type=Path, default=ROOT / "cases.json")
    args = parser.parse_args()
    out = run(args.cache, args.cases)
    with args.output.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(out, file, ensure_ascii=False, indent=2)
        file.write("\n")
    for name, values in out["runs"].items():
        print(name, values["counts"])
    print(out["paired_at_5"])
