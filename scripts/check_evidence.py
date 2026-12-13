"""Recount the two headline comparisons from row-level scores. Standard library only."""
import gzip
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "docs/research-v1"


def load(folder, key=None):
    with gzip.open(ROOT / folder / "scored.jsonl.gz", "rt", encoding="utf-8") as stream:
        rows = [item[key] if key else item for item in map(json.loads, stream)]
    by_id = {row["id"]: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError(f"Repeated question ID in {folder}")
    return by_id


def compare(rows, baseline, candidate):
    pairs = [(row[baseline]["full"], row[candidate]["full"]) for row in rows.values()]
    wins, losses = pairs.count((0, 1)), pairs.count((1, 0))
    return len(pairs), sum(a for a, _ in pairs), sum(b for _, b in pairs), wins, losses


def verify(search, dev, held):
    if search.keys() != dev.keys() or dev.keys() & held.keys():
        raise ValueError("Mismatched development IDs or overlap with held-out IDs")
    for qid, row in search.items():
        if row["linked"]["full"] != dev[qid]["read"]["full"]:
            raise ValueError(f"Inconsistent read coverage for {qid}")
    for qid, row in held.items():
        if row["matched"]["characters"] > row["sliding"]["characters"]:
            raise ValueError(f"Per-question excerpt limit exceeded for {qid}")


def main():
    search = load("results/hotpot", "k2")
    dev = load("retention/results/development")
    held = load("retention/results/heldout")
    verify(search, dev, held)
    for name, data, a, b, expected in [
        ("Retrieval, top two windows", search, "titles", "linked", (7405, 3508, 5209, 1786, 85)),
        ("After sliding excerpts", dev, "read", "sliding", (7405, 5209, 4232, 0, 977)),
        ("Held out, matched characters", held, "sliding", "matched", (5000, 3061, 3538, 511, 34)),
        ("Held out, shared ceiling", held, "sliding", "multi", (5000, 3061, 3599, 544, 6)),
    ]:
        result = compare(data, a, b)
        if result != expected:
            raise ValueError(f"{name}: measured {result}, expected {expected}")
        n, old, new, wins, losses = result
        print(f"{name}: {old}/{n} ({old/n:.2%}) -> {new}/{n} ({new/n:.2%}), +{wins} -{losses}")
    print("Metric: every labeled supporting sentence covered. No answer generation or token estimate.")


if __name__ == "__main__":
    main()
