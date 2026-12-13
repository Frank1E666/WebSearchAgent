"""Score retained windows after prediction. The answer column is never loaded."""
from collections import Counter
import gzip
import json
from math import sqrt

from .agent import save_json
from .hotpot import ARMS, N, SHA, items
from .sources import digest, read_json


def reference(context, supporting):
    lookup = {title: i for i, title in enumerate(context["title"])}
    labels = list(zip(supporting["title"], supporting["sent_id"], strict=True))
    docs = {lookup.get(title, -1) for title, pos in labels}
    spans = []
    for title, pos in labels:
        index = lookup.get(title, -1)
        sentences = context["sentences"][index] if index >= 0 else []
        if not 0 <= pos < len(sentences) or not sentences[pos].strip():
            spans.append(None)
            continue
        a = sum(len(s) for s in sentences[:pos])
        text = sentences[pos]
        spans.append((index, a + (len(text)-len(text.lstrip())), a + len(text.rstrip())))
    return docs, spans


def measure(context, windows, docs, spans):
    size = 0
    selected = set()
    for doc, a, b in windows:
        if not 0 <= doc < len(context["title"]):
            raise ValueError("Invalid selection")
        text = "".join(context["sentences"][doc])
        if not 0 <= a < b <= len(text) or (doc, a, b) in selected:
            raise ValueError("Invalid window")
        selected.add((doc, a, b))
        size += len(text[a:b].encode("utf-8"))
    found = sum(span is not None and any(doc == span[0] and a <= span[1] < span[2] <= b
                                         for doc, a, b in windows) for span in spans)
    return {"full": int(bool(spans) and found == len(spans)), "sentences": found,
            "all_sources": int(bool(docs) and docs.issubset({w[0] for w in windows})),
            "reads": len(windows), "bytes": size}


def paired(rows, treatment, control):
    n = len(rows)
    delta = [r[treatment]["full"] - r[control]["full"] for r in rows]
    gain, loss = delta.count(1), delta.count(-1)
    diff = (gain-loss) / n
    # 95% Wald interval for the mean within-question difference, not two independent proportions.
    error = 1.96 * sqrt(max(0, gain+loss-n*diff**2) / (n*(n-1))) if n > 1 else None
    return {"wins": gain, "losses": loss, "ties": n-gain-loss, "difference_pp": round(diff*100, 3),
            "paired_95_pp": [round(100*(diff-error), 3), round(100*(diff+error), 3)] if error is not None else None}


def summarize(rows):
    data = {"n": len(rows), "required": sum(r["n"] for r in rows), "invalid": sum(r["invalid"] for r in rows)}
    for arm in ARMS:
        totals = Counter()
        for row in rows:
            totals.update(row[arm])
        data[arm] = dict(totals)
    for t, c in (("linked", "titles"), ("titles", "flat"), ("linked", "flat")):
        data[t+"_vs_"+c] = paired(rows, t, c)
    return data


def score(path, out):
    manifest = read_json(out/"prediction-manifest.json")
    pred = out/"predictions.jsonl.gz"
    if manifest["input_sha256"] != SHA or digest(pred.read_bytes()) != manifest["predictions_sha256"]:
        raise ValueError("Prediction file mismatch")
    results = {2: [], 4: []}
    ids, invalid = set(), {}
    samples = items(path, ["id", "context", "type", "supporting_facts"])
    with gzip.open(pred, "rt", encoding="utf-8") as stream:
        for sample, line in zip(samples, stream, strict=True):
            sel = json.loads(line)
            uid = sample["id"]
            if sel["id"] != uid or uid in ids:
                raise ValueError("Question order or identity changed")
            ids.add(uid)
            docs, spans = reference(sample["context"], sample["supporting_facts"])
            bad = sum(s is None for s in spans)
            if bad or not spans:
                invalid[uid] = bad
            for k, rows in results.items():
                record = {"id": uid, "type": sample["type"], "n": len(spans), "invalid": bad}
                for arm in ARMS:
                    record[arm] = measure(sample["context"], sel[arm]["windows"][:k], docs, spans)
                rows.append(record)
    if len(ids) != N:
        raise ValueError("Incomplete dataset")
    result = {"input_sha256": SHA, "predictions_sha256": manifest["predictions_sha256"],
              "invalid_rows": invalid, "method": "retrieval-only, no answer scoring"}
    for k, rows in results.items():
        groups = {"all": rows, "valid": [r for r in rows if r["id"] not in invalid]}
        groups.update({name: [r for r in rows if r["type"] == name] for name in sorted({r["type"] for r in rows})})
        result[str(k)] = {name: summarize(group) for name, group in groups.items()}
        for name, g in result[str(k)].items():
            print(k, name, g["n"], [g[a]["full"] for a in ARMS], g["linked_vs_titles"])
    by_id = out / "scored.jsonl.gz"
    with gzip.GzipFile(str(by_id), "xb", mtime=0) as f:
        for two, four in zip(results[2], results[4], strict=True):
            f.write((json.dumps({"k2": two, "k4": four}, separators=(",", ":"))+"\n").encode())
    result["scored_sha256"] = digest(by_id.read_bytes())
    save_json(out / "metrics.json", result)
    return result
