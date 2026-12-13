"""Recount evidence from raw labels and archived spans, independent of the agent and scorer."""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT/"docs/research-v1/retention"
EXAMPLES = {"5a7166395542994082a3e814", "5a760ab65542994ccc918697",
            "5a8099935542996402f6a58b", "5adf4ba65542992d7e9f931c", "python-04"}


def check(ok, where):
    if not ok:
        raise ValueError(f"Independent recount rejected {where}")


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as file:
        yield from map(json.loads, file)


def documents(cache):
    library = {}
    data = ROOT/"data"
    parent = data/"web_reading_dev_v2"
    for doc in read(parent/"sources.json")["sources"]:
        library[doc["source_id"]] = (parent/doc["text_path"]).read_bytes().decode()
    for doc in read(data/"research_v1/frameworks.json"):
        library[doc["id"]] = (cache/doc["path"]).read_bytes().decode()
    for key, expected in read(BASE/"recheck/technical/selection.json")["documents"].items():
        check(hashlib.sha256(library[key].encode()).hexdigest() == expected, key)
    for uid, labels in read(data/"research_v1/labels.json").items():
        yield uid, library, labels, None


def wiki(cache, meta, wanted):
    import pyarrow.parquet as pq
    raw = cache/meta["name"]
    check(hashlib.sha256(raw.read_bytes()).hexdigest() == meta["sha256"], meta["name"])
    for batch in pq.ParquetFile(raw).iter_batches(columns=["id", "context", "supporting_facts"], batch_size=128):
        for r in batch.to_pylist():
            if r["id"] not in wanted:
                continue
            lookup, texts = {}, {}
            source = r["context"]
            for i, (title, parts) in enumerate(zip(source["title"], source["sentences"], strict=True)):
                texts[i] = "".join(parts)
                pos = 0
                for j, sentence in enumerate(parts):
                    raw_text = sentence.strip()
                    if raw_text:
                        left = pos + sentence.index(raw_text)
                        lookup[title, j] = [i, left, left+len(raw_text)]
                    pos += len(sentence)
            facts = r["supporting_facts"]
            labels = [lookup.get(k) for k in zip(facts["title"], facts["sent_id"], strict=True)]
            yield r["id"], texts, labels, source["sentences"]


def recount(texts, labels, cards):
    encoded = []
    for d, a, b in cards:
        check(d in texts and 0 <= a < b <= len(texts[d]), (d, a, b))
        encoded.append([d, a, b, texts[d][a:b]])
    hits = sum(any(i == doc and start <= a and b <= end for i, start, end in cards)
               for doc, a, b in filter(None, labels))
    return {"hits": hits, "full": int(0 < hits == len(labels)), "fragments": len(cards),
            "characters": sum(b-a for _, a, b in cards),
            "wire_bytes": len(json.dumps(encoded, separators=(",", ":"), ensure_ascii=False).encode())}


def loss_bins(windows, gold, old):
    # Feasibility diagnostics use labels AFTER prediction, never to construct an excerpt.
    lengths, omitted = [], []
    for doc, start, end in old:
        span = [(a, b) for d, a, b in gold if d == doc]
        lengths.append(max(b for a, b in span) - min(a for a, b in span))
        for a, b in span:
            overlap = max(0, min(end, b) - max(start, a))
            omitted.append((b-a-overlap, overlap == 0))
    check(len({w[0] for w in windows}) == len(lengths) == 2, "expected two sources")
    yield "reposition" if max(lengths) <= 520 else "share" if sum(lengths) <= 1040 else "separate"
    if sum(count for count, _ in omitted) <= 10:
        yield "missing_at_most_ten"
    if any(all_missed for _, all_missed in omitted):
        yield "missing_whole_sentence"


def absolute(row):
    yield "read", row["windows"]
    for policy, selections in row["arms"].items():
        cards = [[doc, start+a, start+b] for (doc, start, _), intervals
                 in zip(row["windows"], selections, strict=True) for a, b in intervals]
        yield policy, cards


def paired_data(folder, tech):
    predictions = rows(folder/("predictions.jsonl" if tech else "predictions.jsonl.gz"))
    scores = rows(folder/("scores.jsonl" if tech else "scored.jsonl.gz"))
    return zip(predictions, scores, strict=True)


def audit(split, meta, cache):
    technical = split == "technical"
    stages = ["recheck"] if split == "replication" else ["results", "recheck"]
    streams = [paired_data(BASE/stage/split, technical) for stage in stages]
    wanted = {p["id"] for p, _ in paired_data(BASE/"recheck"/split, technical)}
    raw = documents(cache) if technical else wiki(cache, meta, wanted)
    bins = defaultdict(Counter)
    extra, examples = Counter(), {}
    for item, *pairs in zip(raw, *streams, strict=True):
        uid, texts, gold, parts = item
        wanted.remove(uid)
        extra["questions"] += 1
        extra["invalid_labels"] += gold.count(None)
        for pred, score in pairs:
            check(pred["id"] == uid == score["id"] and score["n"] == len(gold), uid)
            for arm, cards in absolute(pred):
                check(recount(texts, gold, cards) == score[arm], (uid, arm))
                extra["recounted_read_or_excerpt_rows"] += 1
        if len(pairs) == 2:
            initial = pairs[0][0]
            check(initial["windows"] == pred["windows"] and initial["arms"]["sliding"] == pred["arms"]["sliding"]
                  and initial["arms"]["multi"] == pred["arms"]["old_multi"], (uid, "retest"))
        windows = pred["windows"]
        if split == "transfer":
            for doc, a, b in windows:
                sentences = parts[doc]
                extra["adjacent_sentences_in_selected_sources"] += len(sentences)-1
                for x, y in zip(sentences, sentences[1:]):
                    if x.endswith((".", "!", "?")):
                        extra["upper_after_punctuation"] += y[:1].isupper()
                        extra["ascii_upper_after_punctuation"] += "A" <= y[:1] <= "Z"
                        extra["ascii_capitalized_word"] += (len(y) > 1 and "A" <= y[0] <= "Z"
                                                           and "a" <= y[1] <= "z")
        if split == "development" and score["read"]["full"] and not score["sliding"]["full"]:
            old = dict(absolute(pred))["sliding"]
            for key in loss_bins(windows, gold, old):
                counts = bins[key]
                counts["lost_by_sliding"] += 1
                for arm in ("lead_share", "dynamic", "multi", "matched"):
                    counts[arm] += score[arm]["full"]
        if uid in EXAMPLES:
            examples[uid] = {"support": gold, "spans": {p: v for p, v in absolute(pred)
                             if p in ("read", "sliding", "matched", "multi", "lead_share", "dynamic")}}
    check(not wanted, "unread question IDs")
    return {"counts": extra, "diagnostic_subsets": bins, "examples": examples}


def offline(event, _):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("This command runs offline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.addaudithook(offline)
    datasets = read(BASE/"inputs.json")
    datasets["technical"] = None
    report = {}
    for split, details in datasets.items():
        report[split] = audit(split, details, args.inputs)
        print(split, report[split]["counts"], flush=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(report, out, indent=2)
        out.write("\n")
