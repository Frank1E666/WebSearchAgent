"""Freeze year comparisons without labels. Scoring is a separate command."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import sys

from .audit import require
from .date_reader import Card, answer, parse
from .evaluate import deny_network
from .excerpts import Pair
from .hotpot import INPUTS, make_index
from .retention import (DOCS, SPLITS, absolute, anchors, dumps, records, save_json,
                        sha, signatures)
from .retention_score import validate
from .sources import digest, read_json

PLAN = DOCS / "answer/protocol.md"
WORK = DOCS / "retention"
INPUT_FILES = read_json(WORK / "inputs.json")
SAMPLES = {"heldout": "heldout", "replication": "replication", "fresh": "heldout"}
FROZEN = {"heldout": WORK / "results/heldout", "replication": WORK / "recheck/replication"}
ARMS = ("sliding", "matched", "lead", "read")


def file_for(cache, split):
    return cache / INPUT_FILES[split]["name"]


def fingerprint():
    files = [PLAN, *(Path(__file__).with_name(name + ".py") for name in
             ("answer_probe", "date_reader", "answer_score", "hotpot", "hotpot_score",
              "retention", "retention_score", "retrieval", "excerpts"))]
    return {f.name: sha(f) for f in files}


def archived(split):
    folder = FROZEN[split]
    path = folder / "predictions.jsonl.gz"
    info = read_json(folder / "selection.json")
    require(info["input_sha256"] == SPLITS[split][0] and info["predictions_sha256"] == sha(path),
            "wrong_archive")
    with gzip.open(path) as stream:
        items = {item["id"]: item for item in map(json.loads, stream)}
    require(len(items) == info["n"] == 5000 and digest(dumps(sorted(items))) == info["ids_sha256"],
            "wrong_archive_ids")
    return items


def old_cases(cache, split, archive, counts):
    for row in records(file_for(cache, split), split, INPUTS):
        if row["id"] not in archive:
            continue
        counts["before_template"] += 1
        if task := parse(row["question"]):
            old = archive[row["id"]]
            yield row, task, old["windows"], old["arms"]
    require(counts["before_template"] == len(archive), "archive_join_failed")


def fresh_cases(cache, archives, counts):
    """Exclude exact normalized *candidate* overlap, not just topic or title overlap."""
    seen_ids, questions, docs = set(), set(), set()
    for split in ("development", "transfer", *archives):
        for row in records(file_for(cache, split), split, INPUTS):
            if split in archives and row["id"] not in archives[split]:
                continue
            q, texts = signatures(row)
            seen_ids.add(row["id"])
            questions.add(q)
            docs.update(texts)

    chosen = {}
    for row in records(file_for(cache, "heldout"), "heldout", INPUTS):
        counts["raw"] += 1
        uid = row["id"]
        q, texts = signatures(row)
        if uid in seen_ids or q in questions:
            counts["seen_question"] += 1
        elif not docs.isdisjoint(texts):
            counts["seen_document"] += 1
        else:
            key = digest(uid.encode())
            if q in chosen:
                counts["duplicate_question"] += 1
            if q not in chosen or key < chosen[q][0]:
                chosen[q] = key, uid
    ids = {i for _, i in chosen.values()}
    counts["before_template"] = len(ids)
    for row in records(file_for(cache, "heldout"), "heldout", INPUTS):
        if row["id"] in ids and (task := parse(row["question"])):
            index = make_index(row["context"])
            windows, reads = anchors(index, row["question"])
            pair = Pair(index, reads)
            yield row, task, windows, {p: pair.select(p) for p in ARMS if p != "read"}


def selections(windows, arms):
    out = {}
    for p in ARMS:
        if p == "read":
            out[p] = windows
        else:
            validate(windows, arms[p], p)
            out[p] = absolute(windows, arms[p])
    sizes = {p: sum(b - a for _, a, b in spans) for p, spans in out.items()}
    require(sizes["matched"] <= sizes["sliding"] == sizes["lead"], "unmatched_budget")
    return out


def materialize(context, spans):
    cards = []
    for doc, a, b in spans:
        require(0 <= doc < len(context["title"]), "unknown_document")
        text = "".join(context["sentences"][doc])
        require(0 <= a < b <= len(text), "outside_document")
        cards.append(Card(context["title"][doc], text[a:b]))
    return cards


def freeze(cache, dest):
    dest.mkdir(parents=True, exist_ok=False)
    archives = {s: archived(s) for s in FROZEN}
    batch = {}
    for split in SAMPLES:
        counts = Counter()
        cases = (fresh_cases(cache, archives, counts) if split == "fresh" else
                 old_cases(cache, split, archives[split], counts))
        path = dest / f"{split}.jsonl.gz"
        ids = set()
        with gzip.GzipFile(str(path), "xb", mtime=0) as file:
            for row, task, windows, arms in cases:
                uid = row["id"]
                require(uid not in ids, "duplicate_id")
                ids.add(uid)
                views = selections(windows, arms)
                guesses = {p: answer(task, materialize(row["context"], spans))
                           for p, spans in views.items()}
                file.write(dumps(dict(id=uid, spans=views, guesses=guesses)) + b"\n")
        batch[split] = dict(counts, n=len(ids), ids_sha256=digest(dumps(sorted(ids))),
                            predictions_sha256=sha(path))
        print(split, counts["before_template"], len(ids), flush=True)
    save_json(dest / "freeze.json", dict(code=fingerprint(), inputs={s: v[0] for s, v in SPLITS.items()},
              columns=INPUTS, archives={s: sha(d/"predictions.jsonl.gz") for s, d in FROZEN.items()},
              model_calls=0, network=False, samples=batch))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "score"))
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.addaudithook(deny_network)
    if args.action == "freeze":
        freeze(args.cache, args.output)
    else:
        from .answer_score import score
        score(args.cache, args.output)


if __name__ == "__main__":
    main()
