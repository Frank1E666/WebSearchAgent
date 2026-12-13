"""Frozen-window excerpt benchmark. Predict first; scoring runs in a separate process."""
import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .audit import require
from .evaluate import deny_network
from .excerpts import POLICIES, Pair
from .hotpot import SHA, INPUTS, make_index, predict
from .runtime import run_once
from .sources import ROOT, digest, read_json

DOCS = ROOT / "docs/research-v1"
PLAN = DOCS / "retention/protocol.md"
FOLLOWUP = PLAN.with_name("followup.md")
SPLITS = {
    "development": (SHA, 7405),
    "heldout": ("76d3bb3048a7cc73c1958107c0c5872a00d7e7d00c105b81e92f6769e7822e68", 45224),
    "transfer": ("408e2dbb28edc6c8b9ca3ba0c94d4fc7bf17ffb923766593a3a7f546ab4cba59", 12576),
    "replication": ("954842f2fade23d31438483304b298626adee4767bb467c2ae78cc5ce313d613", 83727),
}
SENSITIVITY = {"sliding390": ("sliding", 390, 1), "multi390": ("multi", 390, 2),
               "sliding650": ("sliding", 650, 1), "multi650": ("multi", 650, 2),
               "three": ("multi", 520, 3)}


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def save_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.write("\n")


def records(path, split, columns):
    import pyarrow.parquet as pq
    fingerprint, count = SPLITS[split]
    require(sha(path) == fingerprint, "wrong_input_digest")
    data = pq.ParquetFile(path)
    require(data.metadata.num_rows == count, "wrong_input_size")
    for batch in data.iter_batches(columns=columns, batch_size=128):
        yield from batch.to_pylist()


def normalize(text):
    return digest(" ".join(text.casefold().split()).encode())


def signatures(row):
    return (normalize(row["question"]),
            {normalize("".join(s)) for s in row["context"]["sentences"]})


def disjoint_ids(path, split, development, heldout=None, transfer=None):
    """No label columns. Disallow any identical candidate, even a distractor."""
    ids, questions, texts = set(), set(), set()
    known = [("development", development, None)]
    if split == "replication":
        base = PLAN.parent/"results/heldout"
        with gzip.open(base/"predictions.jsonl.gz") as file:
            previous = {r["id"] for r in map(json.loads, file)}
        require(digest(dumps(sorted(previous))) == read_json(base/"selection.json")["ids_sha256"],
                "previous_sample_changed")
        known += [("transfer", transfer, None), ("heldout", heldout, previous)]
    for label, source, allowed in known:
        for row in records(source, label, INPUTS):
            if allowed is None or row["id"] in allowed:
                ids.add(row["id"])
                q, docs = signatures(row)
                questions.add(q)
                texts.update(docs)
    unique, counts = {}, Counter()
    for row in records(path, split, INPUTS):
        uid = row["id"]
        q, docs = signatures(row)
        if uid in ids or q in questions:
            counts["development_question_or_id"] += 1
        elif not texts.isdisjoint(docs):
            counts["development_document"] += 1
        else:
            key = (digest(uid.encode()), uid)
            if q in unique:
                counts["repeat_question"] += 1
            unique[q] = min(key, unique.get(q, key))
    eligible = sorted(unique.values())
    counts["eligible"] = len(eligible)
    if split in ("heldout", "replication"):
        eligible = eligible[:5000]
    return {i for _, i in eligible}, dict(counts)


def dumps(row):
    return json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def anchors(index, question):
    frozen = predict(index, question, "linked")["windows"][:2]
    chunks = {(int(c.doc.key[1:]), c.start, c.end): c for c in index.chunks}
    return frozen, [(question, chunks[tuple(key)]) for key in frozen]


def arms(index, reads, sensitivity=False):
    config = {p: (p, 520, None) for p in POLICIES}
    if sensitivity:
        config.update(SENSITIVITY)
    pairs = [Pair(index, reads[i:i+2]) for i in range(0, len(reads), 2)]
    return {name: [list(spans) for pair in pairs
                   for spans in pair.select(policy, limit, parts=parts)]
            for name, (policy, limit, parts) in config.items()}


def absolute(windows, picks):
    return [[doc, start+a, start+b] for (doc, start, _), spans in zip(windows, picks, strict=True)
            for a, b in spans]


def check_runtime(index, question, windows, selections, directory):
    for name in ("sliding", "multi", "matched"):
        _, v = run_once(question, index=index, strategy="linked", reads=2, output=directory, excerpts=name)
        actual = [[int(e["doc"][1:]), e["start"], e["end"]]
                  for e in v.report["events"] if e["action"] == "read"]
        quotes = [[int(e["doc"][1:]), e["start"], e["end"]] for e in v.report["evidence"]]
        expected = absolute(windows, selections[name])
        require(actual == windows and quotes == [list(s) for s in dict.fromkeys(map(tuple, expected))]
                and not v.ledger["call_count"], "runtime_replay_changed")


def archive(name):
    folder = DOCS/"results"/name
    path = folder/"predictions.jsonl.gz"
    require(sha(path) == read_json(folder/"prediction-manifest.json")["predictions_sha256"],
            "historical_artifact_changed")
    with gzip.open(path) as stream:
        return {r["id"]: r["linked"]["windows"][:2] for r in map(json.loads, stream)}


def generate(split, path, out, development, heldout=None, transfer=None):
    out.mkdir(parents=True, exist_ok=False)
    old = split == "development"
    eligible, exclusions = (None, {}) if old else disjoint_ids(path, split, development, heldout, transfer)
    if old:
        frozen, cards = archive("hotpot"), archive("cards")
    selected, checked = set(), 0
    dest = out/"predictions.jsonl.gz"
    with gzip.GzipFile(str(dest), "xb", mtime=0) as f:
        for row in records(path, split, INPUTS):
            uid, question = row["id"], row["question"]
            if split in ("heldout", "replication") and uid not in eligible:
                continue
            require(uid not in selected, "duplicate_question_id")
            index = make_index(row["context"])
            windows, reads = anchors(index, question)
            results = arms(index, reads, old)
            if old:
                require(windows == frozen[uid] and absolute(windows, results["sliding"]) == cards[uid],
                        "historical_sliding_changed")
            if len(selected) % 500 == 0:
                with TemporaryDirectory() as tmp:
                    check_runtime(index, question, windows, results, Path(tmp))
                checked += 3
            selected.add(uid)
            f.write(dumps({"id": uid, "disjoint": not old and uid in eligible, "windows": windows,
                           "arms": results}) + b"\n")
            if len(selected) % 1000 == 0:
                print(split, len(selected), flush=True)
    n = len(eligible) if split in ("heldout", "replication") else SPLITS[split][1]
    require(len(selected) == n and n > 0, "incomplete_predictions")
    manifest = {"split": split, "n": n, "input_sha256": SPLITS[split][0],
                "development_sha256": SHA, "protocol_sha256": sha(PLAN), "followup_sha256": sha(FOLLOWUP),
                "columns": INPUTS, "network": False, "model_calls": 0, "exclusions": exclusions,
                "disjoint": len(eligible or ()), "runtime_arms_checked": checked,
                "ids_sha256": digest(dumps(sorted(selected))),
                "predictions_sha256": sha(dest), "historical_windows_and_cards_checked": n if old else 0,
                "code": {s: sha(ROOT/s) for s in ["research/excerpts.py", "research/retention.py",
                         "research/retrieval.py", "research/hotpot.py", "page_reader.py"]}}
    save_json(out/"selection.json", manifest)
    print(split, n, manifest["predictions_sha256"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["predict", "score"])
    parser.add_argument("--split", required=True, choices=SPLITS)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--development", type=Path, help="Pinned development file for input-only deduplication")
    parser.add_argument("--heldout", type=Path, help="Previous HotpotQA train shard 0")
    parser.add_argument("--transfer", type=Path, help="Previous 2Wiki validation file")
    args = parser.parse_args()
    sys.addaudithook(deny_network)
    if args.action == "predict":
        if args.split != "development" and not args.development:
            parser.error("External splits require --development")
        if args.split == "replication" and not (args.heldout and args.transfer):
            parser.error("Replication excludes both --heldout and --transfer")
        generate(args.split, args.file, args.output, args.development, args.heldout, args.transfer)
    else:
        from .retention_score import score
        score(args.split, args.file, args.output)
