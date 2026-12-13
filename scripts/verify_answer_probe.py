"""Recount the published date comparisons without downloading data or loading labels."""
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from research.answer_probe import ARMS, PLAN, SAMPLES
from research.answer_score import check_seal, summarize
from research.audit import require
from research.retention import dumps, sha
from research.sources import digest, read_json


def verify(folder):
    batch = check_seal(folder)
    report = read_json(folder / "metrics.json")
    require(report["freeze_sha256"] == sha(folder / "freeze.json"), "changed_inputs")
    for split in SAMPLES:
        meta, stats = batch[split], report["samples"][split]
        score_file = folder / f"{split}-scores.jsonl.gz"
        require(sha(score_file) == stats["scores_sha256"], "changed_scores")
        rows, ids = [], set()
        with gzip.open(folder / f"{split}.jsonl.gz") as predictions, gzip.open(score_file) as scores:
            for pred, row in zip(map(json.loads, predictions), map(json.loads, scores), strict=True):
                uid = row["id"]
                require(uid == pred["id"] and uid not in ids, "pair_id_error")
                ids.add(uid)
                for arm in ARMS:
                    cards, guess, r = pred["spans"][arm], pred["guesses"][arm], row[arm]
                    require(r["chars"] == sum(b-a for _, a, b in cards), "wrong_char_count")
                    require(all(any(d == doc and start <= a < b <= end
                                    for doc, start, end in pred["spans"]["read"])
                                for d, a, b in cards), "outside_read")
                    require(0 <= r["strict"] <= r["em"] <= r["answered"] <= 1
                            and r["answered"] == int("pick" in guess)
                            and r["strict"] <= r["full"] <= 1, "invalid_score")
                    if "pick" in guess:
                        require(len(guess["refs"]) == 2 and all(
                            0 <= i < len(cards) and 0 <= a == b-4 and b <= cards[i][2] - cards[i][1]
                            for i,a,b in guess["refs"]), "invalid_year_location")
                require(row["matched"]["chars"] <= row["sliding"]["chars"] == row["lead"]["chars"],
                        "unmatched_budget")
                rows.append(row)
        require(len(ids) == meta["n"] and digest(dumps(sorted(ids))) == meta["ids_sha256"], "id_mismatch")
        require(summarize(rows) == stats["all"], "summary_changed")
        for kind, group in stats["by_kind"].items():
            require(summarize([r for r in rows if r["kind"] == kind]) == group, "subgroup_changed")
        if rows:
            print(split, "n", len(rows), "strict", {p: stats["all"][p]["strict"] for p in ARMS})
    fresh = report["samples"]["fresh"]["all"]
    primary = fresh.get("matched_vs_sliding", {}).get("strict")
    decision = primary["delta_pp"] >= 1 and primary["two_sided_p"] < .05 if primary else None
    require(report["fresh_improvement"] == decision, "decision_changed")
    print("Passes predeclared fresh check:", decision)


if __name__ == "__main__":
    verify(PLAN.parent / "results")
