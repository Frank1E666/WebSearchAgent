"""Reproducible, CPU-only paired comparison. The label file opens after every run is saved."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from run_context import RunContext
from .agent import Researcher, save_json
from .audit import verify
from .retrieval import Index, STRATEGIES
from .sources import DATA, DEFAULT_CACHE, digest, load_library, read_json


def deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Offline evaluation attempted network access")


def verify_sources(corpora, labels, questions):
    if len(questions) != len(labels) or {q["id"] for q in questions} != set(labels):
        raise ValueError("Task / label ID mismatch")
    for q in questions:
        spans = labels[q["id"]]
        if spans and len({doc for doc, a, b in spans}) < 2:
            raise ValueError("Expected a multi-document question")
        for doc, start, end in spans:
            text = corpora[q["corpus"]].documents[doc].text
            if not 0 <= start < end <= len(text) or not text[start:end].strip():
                raise ValueError("Invalid reference span")


def run_case(directory, index, question, strategy, k):
    ctx = RunContext(root=directory)
    Researcher(index, strategy=strategy, reads=k).run(question, ctx)
    r = verify(ctx.directory).report
    if ctx.summary()["call_count"] or r["findings"]:
        raise RuntimeError("Unexpected external call or synthesized answer")
    reads = [[e["doc"], e["start"], e["end"]] for e in r["events"] if e["action"] == "read"]
    cards = []
    for e in r["evidence"]:
        doc, a, b = e["doc"], e["start"], e["end"]
        if index.documents[doc].text[a:b] != e["quote"] or not covers(reads, (doc, a, b)):
            raise RuntimeError("Report evidence is outside the read budget")
        cards.append([doc, a, b])
    if len(reads) > k or len(set(map(tuple, reads))) != len(reads):
        raise RuntimeError("Invalid read sequence")
    return {"reads": reads, "cards": cards, "bytes": r["read_bytes"], "status": r["status"]}


def covers(windows, target):
    doc, start, end = target
    return any(target_doc == doc and a <= start < end <= b for target_doc, a, b in windows)


def score(rows, labels):
    summary = {}
    for name in ("frameworks", "python"):
        answered = [r for r in rows if r["corpus"] == name and labels[r["id"]]]
        corpus = {}
        for k in sorted({row["k"] for row in answered}):
            group = [r for r in answered if r["k"] == k]
            scores = {}
            for strategy in STRATEGIES:
                results = [r["arms"][strategy] for r in group]
                counts = {"bytes": sum(r["bytes"] for r in results),
                          "reads_used": sum(len(r["reads"]) for r in results)}
                for field in ("reads", "cards"):
                    counts[field] = {
                        "hits": sum(len(r[field+"_hit"]) for r in results),
                        "full": sum(len(row["arms"][strategy][field+"_hit"]) == len(labels[row["id"]])
                                    for row in group)}
                scores[strategy] = counts
            pairs = {}
            for base in STRATEGIES[:-1]:
                tally = {}
                for field in ("reads", "cards"):
                    key = field+"_hit"
                    diffs = {r["id"]: len(r["arms"]["adaptive"][key])-len(r["arms"][base][key]) for r in group}
                    tally[field] = {"wins": [q for q, n in diffs.items() if n > 0],
                                    "ties": sum(n == 0 for n in diffs.values()),
                                    "losses": [q for q, n in diffs.items() if n < 0]}
                pairs[base] = tally
            corpus[str(k)] = {"questions": len(group), "required": sum(len(labels[r["id"]]) for r in group),
                              "arms": scores, "adaptive_vs": pairs}
        summary[name] = corpus
    summary["unanswerable_control"] = dict(Counter(
        r["arms"][arm]["status"] for r in rows if not labels[r["id"]] for arm in STRATEGIES))
    return summary


def evaluate(out, cache=DEFAULT_CACHE, limits=(2, 4, 6)):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    questions = read_json(DATA / "questions.json")
    corpora = {name: Index(load_library(name, cache)) for name in ("frameworks", "python")}
    rows = []
    with (out / "unscored.jsonl").open("x", encoding="utf-8") as f:
        for q in questions:
            for k in limits:
                row = {"id": q["id"], "corpus": q["corpus"], "k": k, "arms": {}}
                for strategy in STRATEGIES:
                    dest = out / "runs" / q["id"] / str(k) / strategy
                    row["arms"][strategy] = run_case(dest, corpora[q["corpus"]], q["question"], strategy, k)
                f.write(json.dumps(row) + "\n")
                f.flush()
                rows.append(row)

    labels = read_json(DATA / "labels.json")
    verify_sources(corpora, labels, questions)
    with (out / "paired.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            for arm in row["arms"].values():
                for key in ("reads", "cards"):
                    arm[key+"_hit"] = [i for i, fact in enumerate(labels[row["id"]]) if covers(arm[key], fact)]
            stream.write(json.dumps(row, separators=(",", ":"))+"\n")
    result = score(rows, labels)
    result["paired_sha256"] = digest((out / "paired.jsonl").read_bytes())
    result["documents"] = {k: d.sha for idx in corpora.values() for k, d in idx.documents.items()}
    result["inputs"] = {p.name: digest(p.read_bytes()) for p in sorted(DATA.glob("*.json"))}
    result["source"] = {p.name: digest(p.read_bytes()) for p in sorted(Path(__file__).parent.glob("*.py"))}
    result["execution"] = {"method": "offline_extractive_no_model", "runs": len(rows)*len(STRATEGIES),
                           "calls": 0, "semantic_validation": "not_measured"}
    save_json(out / "metrics.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args()
    sys.addaudithook(deny_network)
    result = evaluate(args.output, args.cache)
    for corpus in ("frameworks", "python"):
        for k, group in result[corpus].items():
            print(corpus, k, "read hits, full, excerpt hits, full /", group["required"], group["questions"],
                  {s: (arm["reads"]["hits"], arm["reads"]["full"], arm["cards"]["hits"], arm["cards"]["full"])
                   for s, arm in group["arms"].items()})
    print(result["execution"], result["paired_sha256"])


if __name__ == "__main__":
    main()
