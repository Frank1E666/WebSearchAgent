"""Post-score inspection only. Re-open one example or count name mismatches in the whole sample."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from research.answer_probe import ARMS, PLAN, SAMPLES, file_for, materialize
from research.answer_score import grade
from research.audit import require
from research.date_reader import answer, normalize, parse
from research.evaluate import deny_network
from research.hotpot_score import reference
from research.retention import records
from verify_answer_probe import verify


def inspect(cache, split, uid=None):
    folder = PLAN.parent/"results"
    verify(folder)
    source = SAMPLES[split]
    with gzip.open(folder/f"{split}.jsonl.gz") as pred, gzip.open(folder/f"{split}-scores.jsonl.gz") as scores:
        batch = {p["id"]: (p, r) for p, r in zip(map(json.loads, pred), map(json.loads, scores), strict=True)}
    if uid:
        require(uid in batch, "id_not_in_this_sample")
        batch = {uid: batch[uid]}
    mismatches = Counter()
    for row in records(file_for(cache, source), source,
                       ["id", "question", "context", "answer", "supporting_facts"]):
        if row["id"] not in batch:
            continue
        pred, scores = batch.pop(row["id"])
        task, context = parse(row["question"]), row["context"]
        _, facts = reference(context, row["supporting_facts"])
        if uid:
            print("Question", row["question"], "\nGold text", row["answer"], "\nSupport", facts)
        for arm in ARMS:
            spans = pred["spans"][arm]
            cards = materialize(context, spans)
            guess = answer(task, cards)
            require(guess == pred["guesses"][arm], "changed_reader_output")
            r = grade(task, context, spans, guess, row["answer"], facts)
            require(r == scores[arm], "changed_score")
            if r["reason"] == "wrong" and normalize(row["answer"]) not in map(normalize, task.names):
                mismatches[arm] += 1
            if uid:
                print(arm, r["reason"], "all facts retained", bool(r["full"]))
                if "pick" in guess:
                    print("  choice", task.names[guess["pick"]])
                    for i, a, b in guess["refs"]:
                        doc, start, _ = spans[i]
                        c = cards[i]
                        print(" ", c.title, [doc, start+a, start+b], c.text[a:b],
                              repr(c.text[max(0,a-58):b+38]))
    require(not batch, "sample_missing")
    print("Wrong EM with neither option matching the gold string", dict(mismatches))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path)
    p.add_argument("split", choices=SAMPLES)
    p.add_argument("--id")
    args = p.parse_args()
    sys.addaudithook(deny_network)
    inspect(args.cache, args.split, args.id)
