"""Post-seal checking of the actual coordinates. No answer field or judge model."""
from collections import Counter
import gzip
import json

from .audit import require
from .excerpts import POLICIES
from .hotpot_score import paired, reference
from .retention import SENSITIVITY, SPLITS, PLAN, FOLLOWUP, absolute, dumps, records, sha, save_json
from .sources import digest, read_json


def validate(windows, selections, name):
    policy, limit, parts = SENSITIVITY.get(name, (name, 520, None))
    if parts is None:
        parts = 1 if policy in ("lead", "lead_share", "sliding", "transfer", "boundary", "dynamic") else 2
    require(len(windows) == len(selections), "omitted_window")
    for i in range(0, len(windows), 2):
        group = windows[i:i+2]
        maximum = (sum(min(limit, b-a) for _, a, b in group) if policy == "matched"
                   else len(group)*limit)
        for (_, start, end), spans in zip(group, selections[i:i+2], strict=True):
            require(1 <= len(spans) <= parts, "fragment_count")
            previous, used = -1, 0
            for a, b in spans:
                require(type(a) is int and type(b) is int and previous < a < b <= end-start,
                        "overlap_or_outside_read")
                used += b-a
                previous = b
            if policy in ("lead", "sliding", "boundary", "equal_multi"):
                require(used <= limit, "fixed_cap")
            maximum -= used
        require(maximum >= 0, "group_cap")


def measure(texts, spans, cards):
    for d, a, b in cards:
        require(d in texts and 0 <= a < b <= len(texts[d]), "invalid_coordinate")
    hits = sum(target is not None and any(
        d == target[0] and a <= target[1] < target[2] <= b for d, a, b in cards) for target in spans)
    # Compact, deterministic comparison of text plus its own provenance coordinates.
    # This proxy intentionally makes the extra cost of many fragments visible.
    wire = [[d, a, b, texts[d][a:b]] for d, a, b in cards]
    return {"full": int(bool(spans) and hits == len(spans)), "hits": hits,
            "characters": sum(b-a for _, a, b in cards), "fragments": len(cards),
            "wire_bytes": len(dumps(wire))}


def evaluate(row, texts, spans):
    windows = row["windows"]
    result = {"id": row["id"], "n": len(spans), "invalid": spans.count(None),
              "read": measure(texts, spans, windows)}
    for policy, picks in row["arms"].items():
        validate(windows, picks, policy)
        values = measure(texts, spans, absolute(windows, picks))
        require(values["hits"] <= result["read"]["hits"], "unread_fact")
        result[policy] = values
    require(result["matched"]["characters"] <= result["sliding"]["characters"], "matched_cap")
    return result


def summarize(rows, policies):
    n = len(rows)
    if not n:
        return {"n": 0}
    arms = {}
    for name in ("read", *policies):
        totals = Counter()
        for row in rows:
            totals.update(row[name])
        arms[name] = dict(totals)
    stats = {"n": n, "required": sum(r["n"] for r in rows), "invalid": sum(r["invalid"] for r in rows),
             "totals": arms, "vs_sliding": {p: paired(rows, p, "sliding") for p in policies if p != "sliding"},
             "multi_vs": {p: paired(rows, "multi", p) for p in policies if p != "multi" and p in POLICIES}}
    if "multi390" in policies:
        stats["sensitivity"] = {k: paired(rows, "multi"+k, "sliding"+k) for k in ("390", "650")}
        stats["sensitivity"]["three_vs_multi"] = paired(rows, "three", "multi")
    return stats


def score(split, path, out):
    meta = read_json(out/"selection.json")
    pred = out/"predictions.jsonl.gz"
    require(meta["split"] == split and meta["input_sha256"] == SPLITS[split][0] and
            meta["protocol_sha256"] == sha(PLAN) and meta["predictions_sha256"] == sha(pred),
            "unsealed_predictions")
    old = split == "development"
    policies = list(POLICIES)
    if "followup_sha256" in meta:
        require(meta["followup_sha256"] == sha(FOLLOWUP), "changed_followup")
    else:
        policies = [p for p in policies if p not in ("old_multi", "local")]
    policies += list(SENSITIVITY) if old else []
    scored = out/"scored.jsonl.gz"
    rows, ids = [], set()
    with gzip.open(pred) as stream, gzip.GzipFile(str(scored), "xb", mtime=0) as scores:
        # The subset is chosen in prediction, never by examination of support labels.
        wanted = {v["id"] for v in json_lines(pred)}
        eligible = (s for s in records(path, split, ["id", "context", "type", "supporting_facts"])
                    if s["id"] in wanted)
        for sample, row in zip(eligible, map(json.loads, stream), strict=True):
            uid, context = sample["id"], sample["context"]
            require(uid == row["id"] and uid not in ids and list(row["arms"]) == policies
                    and len(row["windows"]) <= 2, "invalid_prediction_set")
            ids.add(uid)
            texts = {i: "".join(p) for i, p in enumerate(context["sentences"])}
            docs, spans = reference(context, sample["supporting_facts"])
            result = evaluate(row, texts, spans)
            result.update(type=sample["type"], disjoint=row["disjoint"], sources=len(docs))
            rows.append(result)
            scores.write(dumps(result)+b"\n")
    require(len(ids) == meta["n"] and digest(dumps(sorted(ids))) == meta["ids_sha256"]
            and sum(r["disjoint"] for r in rows) == meta["disjoint"], "wrong_question_set")
    groups = {"all": rows, "read_full": [r for r in rows if r["read"]["full"]]}
    if split == "transfer":
        groups["disjoint"] = [r for r in rows if r["disjoint"]]
    for name in sorted({r["type"] for r in rows}):
        groups["type_"+name] = [r for r in rows if r["type"] == name]
    result = {"split": split, "selection_sha256": sha(out/"selection.json"), "scored_sha256": sha(scored),
              "source_counts": dict(Counter(r["sources"] for r in rows)),
              "groups": {k: summarize(group, policies) for k, group in groups.items()}}
    save_json(out/"metrics.json", result)
    print(split, result["groups"]["all"]["vs_sliding"]["multi"])


def json_lines(path):
    with gzip.open(path) as file:
        yield from map(json.loads, file)
