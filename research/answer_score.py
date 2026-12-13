"""Score picks and exact citations only after all label-blind outputs are sealed."""
from collections import Counter
import gzip
import json
from math import comb

from .answer_probe import ARMS, FROZEN, SAMPLES, file_for, fingerprint, materialize
from .audit import require
from .date_reader import normalize, parse
from .hotpot_score import reference
from .retention import SPLITS, dumps, records, save_json, sha
from .sources import digest, read_json


def covers(cards, targets):
    return bool(targets) and all(t is not None and any(
        d == t[0] and a <= t[1] < t[2] <= b for d, a, b in cards) for t in targets)


def grade(task, context, spans, guess, gold, targets):
    cards = materialize(context, spans)
    result = {"chars": sum(len(c.text) for c in cards), "full": int(covers(spans, targets)),
              "em": 0, "strict": 0, "answered": 0}
    if "abstain" in guess:
        return dict(result, reason=guess["abstain"])
    refs, pick = guess["refs"], guess["pick"]
    require(type(pick) is int and pick in (0, 1) and len(refs) == 2, "invalid_comparison")
    cited, years, support = [], [], []
    for i, a, b in refs:
        require(0 <= i < len(cards) and 0 <= a < b <= len(cards[i].text), "outside_card")
        year = cards[i].text[a:b]
        require(len(year) == 4 and year.isdecimal(), "invalid_year")
        years.append(int(year))
        d, start, _ = spans[i]
        cited.append(spans[i])
        support.append(any(t is not None and t[0] == d and t[1] <= start + a < start + b <= t[2]
                           for t in targets))
    require(years[0] != years[1] and pick == int((years[0] < years[1]) == task.latest),
            "answer_not_derived_from_years")
    correct = normalize(task.names[pick]) == normalize(gold)
    grounded = cited[0][0] != cited[1][0] and all(support) and covers(cited, targets)
    return dict(result, answered=1, em=int(correct), strict=int(correct and grounded),
                reason="wrong" if not correct else "strict" if grounded else "answer_only")


def paired(rows, metric):
    diff = [row["matched"][metric] - row["sliding"][metric] for row in rows]
    w, l = diff.count(1), diff.count(-1)
    k = w + l
    p = min(1., 2 * sum(comb(k, i) for i in range(min(w, l)+1)) / (1 << k))
    return {"wins": w, "losses": l, "ties": len(rows)-k, "delta_pp": round(100*(w-l)/len(rows), 4),
            "two_sided_p": p}


def summarize(rows):
    if not rows:
        return {"n": 0}
    result = {"n": len(rows), "first_option_em": sum(r["first_option_em"] for r in rows)}
    for p in ARMS:
        arm = [r[p] for r in rows]
        counts = {m: sum(a[m] for a in arm) for m in ("chars", "full", "answered", "em", "strict")}
        result[p] = dict(counts, reasons=dict(Counter(a["reason"] for a in arm)),
                         wrong=counts["answered"] - counts["em"], abstained=len(arm) - counts["answered"],
                         full_but_no_em=sum(a["full"] and not a["em"] for a in arm),
                         em_not_strict=counts["em"] - counts["strict"])
    result["matched_vs_sliding"] = {m: paired(rows, m) for m in ("full", "em", "strict")}
    return result


def check_seal(dest):
    manifest = read_json(dest / "freeze.json")
    require(manifest["code"] == fingerprint(), "code_changed")
    require(manifest["inputs"] == {s: v[0] for s, v in SPLITS.items()} and
            manifest["archives"] == {s: sha(d/"predictions.jsonl.gz") for s, d in FROZEN.items()},
            "source_changed")
    for split in SAMPLES:
        require(sha(dest / f"{split}.jsonl.gz") == manifest["samples"][split]["predictions_sha256"],
                "prediction_changed")
    return manifest["samples"]


def score(cache, dest):
    batch = check_seal(dest)
    report = {"freeze_sha256": sha(dest/"freeze.json"), "samples": {}}
    for split, source in SAMPLES.items():
        with gzip.open(dest / f"{split}.jsonl.gz") as stream:
            answers = {item["id"]: item for item in map(json.loads, stream)}
        require(len(answers) == batch[split]["n"] and
                digest(dumps(sorted(answers))) == batch[split]["ids_sha256"], "wrong_ids")
        rows = []
        scored = dest / f"{split}-scores.jsonl.gz"
        with gzip.GzipFile(str(scored), "xb", mtime=0) as file:
            for row in records(file_for(cache, source), source,
                               ["id", "question", "context", "answer", "supporting_facts"]):
                item = answers.pop(row["id"], None)
                if item is None:
                    continue
                task, gold = parse(row["question"]), row["answer"]
                _, targets = reference(row["context"], row["supporting_facts"])
                first = int(normalize(task.names[0]) == normalize(gold))
                result = dict(id=row["id"], kind=task.kind, first_option_em=first)
                for p in ARMS:
                    result[p] = grade(task, row["context"], item["spans"][p], item["guesses"][p],
                                      gold, targets)
                rows.append(result)
                file.write(dumps(result) + b"\n")
        require(not answers, "missing_labels")
        groups = {k: summarize([r for r in rows if r["kind"] == k]) for k in ("release", "birth", "death")}
        summary = summarize(rows)
        report["samples"][split] = dict(all=summary, by_kind=groups, scores_sha256=sha(scored))
        print(split, summary["n"], summary.get("matched_vs_sliding"))
    fresh = report["samples"]["fresh"]["all"]
    if fresh["n"]:
        primary = fresh["matched_vs_sliding"]["strict"]
        report["fresh_improvement"] = (100*(primary["wins"] - primary["losses"]) >= fresh["n"]
                                       and primary["two_sided_p"] < .05)
    else:
        report["fresh_improvement"] = None
    save_json(dest / "metrics.json", report)
