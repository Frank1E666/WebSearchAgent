"""Run all excerpt policies on the same 24 local technical tasks via the verified agent."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .audit import require
from .evaluate import deny_network
from .excerpts import POLICIES
from .retention import DOCS, PLAN, FOLLOWUP, absolute, dumps, sha, save_json
from .retention_score import evaluate, summarize
from .retrieval import Index
from .runtime import run_once
from .sources import DATA, DEFAULT_CACHE, load_library, read_json


def trace(view, original):
    events = view.report["events"]
    mapping = {e["evidence_id"]: e for e in view.report["evidence"]}
    reads, picks = [], []
    for e in events:
        if e["action"] == "read":
            reads.append([e["doc"], e["start"], e["end"]])
        elif e["action"] in ("observation", "extract"):
            start = reads[len(picks)][1]
            picks.append([[mapping[i]["start"]-start, mapping[i]["end"]-start] for i in e["evidence_ids"]])
    require(not view.ledger["call_count"] and reads == original, "document_read_mismatch")
    return picks


def predict_docs(folder, cache):
    folder.mkdir(exist_ok=False, parents=True)
    libraries = {k: Index(load_library(k, cache)) for k in ("frameworks", "python")}
    original = DOCS/"results/sliding"
    frozen = original/"paired.jsonl"
    require(sha(frozen) == read_json(original/"metrics.json")["paired_sha256"], "document_history_changed")
    old = {v["id"]: v["arms"]["plan"] for v in map(json.loads, frozen.read_bytes().splitlines()) if v["k"] == 4}
    dest = folder/"predictions.jsonl"
    with dest.open("xb") as file:
        for q in read_json(DATA/"questions.json"):
            uid, lib = q["id"], q["corpus"]
            windows = old[uid]["reads"]
            picks = {}
            with TemporaryDirectory() as tmp:
                for arm in POLICIES:
                    _, view = run_once(q["question"], index=libraries[lib], strategy="plan", reads=4,
                                       output=tmp, excerpts=arm)
                    picks[arm] = trace(view, windows)
            require(absolute(windows, picks["sliding"]) == old[uid]["cards"], "document_cards_changed")
            file.write(dumps({"id": uid, "corpus": lib, "windows": windows, "arms": picks})+b"\n")
    save_json(folder/"selection.json", {"historical_sha256": sha(frozen), "predictions_sha256": sha(dest),
              "protocol_sha256": sha(PLAN), "inputs_sha256": sha(DATA/"questions.json"),
              "documents": {k: v.sha for idx in libraries.values() for k, v in idx.documents.items()},
              "followup_sha256": sha(FOLLOWUP), "calls": 0, "policies": list(POLICIES)})


def score_docs(folder, cache):
    meta = read_json(folder/"selection.json")
    path = folder/"predictions.jsonl"
    require(meta["predictions_sha256"] == sha(path) and meta["protocol_sha256"] == sha(PLAN), "changed_predictions")
    labels = read_json(DATA/"labels.json")
    texts = {d.key: d.text for lib in ("frameworks", "python") for d in load_library(lib, cache)}
    answered, controls = [], []
    with (folder/"scores.jsonl").open("xb") as f:
        for row in map(json.loads, path.read_bytes().splitlines()):
            result = evaluate(row, texts, labels[row["id"]])
            result.update(corpus=row["corpus"])
            (answered if result["n"] else controls).append(result)
            f.write(dumps(result)+b"\n")
    require(len(answered) == 20 and len(controls) == 4, "wrong_document_count")
    groups = {"all": answered, **{k: [r for r in answered if r["corpus"] == k] for k in ("frameworks", "python")}}
    result = {"groups": {k: summarize(rows, meta["policies"]) for k, rows in groups.items()},
              "controls_not_scored": [r["id"] for r in controls], "labels_sha256": sha(DATA/"labels.json"),
              "scored_sha256": sha(folder/"scores.jsonl"), "selection_sha256": sha(folder/"selection.json")}
    save_json(folder/"metrics.json", result)
    print({k: (v["full"], v["hits"]) for k, v in result["groups"]["all"]["totals"].items()})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("predict", "score"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    a = p.parse_args()
    sys.addaudithook(deny_network)
    (predict_docs if a.action == "predict" else score_docs)(a.output, a.cache)
