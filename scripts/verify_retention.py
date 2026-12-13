"""Check archived hashes, budgets and paired comparisons using only the Python standard library."""
from collections import Counter
import gzip
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT/"docs/research-v1/retention"
ONE = {"sliding", "lead", "lead_share", "transfer", "boundary", "dynamic"}
FIXED = {"sliding", "lead", "boundary", "equal_multi"}


def check(ok, message):
    if not ok:
        raise ValueError(f"Evidence check failed: {message}")


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def records(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as stream:
        yield from map(json.loads, stream)


def check_budget(row, score):
    windows = row["windows"]
    uid = row["id"]
    check(uid == score["id"] and score["read"]["fragments"] == len(windows), uid)
    check(sum(b-a for _, a, b in windows) == score["read"]["characters"], uid)
    for arm, picks in row["arms"].items():
        kind = arm.rstrip("0123456789")
        limit = int(arm[len(kind):] or 520)
        parts = 3 if arm == "three" else 1 if kind in ONE else 2
        total = 0
        fragments = 0
        for i, ((_, a, b), spans) in enumerate(zip(windows, picks, strict=True)):
            if i % 2 == 0:
                cap = sum(min(limit, y-x) if arm == "matched" else limit for _, x, y in windows[i:i+2])
            check(0 <= a < b and 1 <= len(spans) <= parts, (uid, arm, "empty"))
            prev, used = -1, 0
            for left, right in spans:
                check(prev < left < right <= b-a, (uid, arm, "out of bounds"))
                prev = right
                used += right-left
            check(used <= cap and (kind not in FIXED or used <= limit), (uid, arm, "cap"))
            cap -= used
            total += used
            fragments += len(spans)
        values = score[arm]
        check(values["characters"] == total and values["fragments"] == fragments, (uid, arm, "charge"))
        check(0 <= values["hits"] <= score["read"]["hits"] <= score["n"]
              and values["full"] == (0 < values["hits"] == score["n"]), (uid, arm, "coverage"))
    check(score["matched"]["characters"] <= score["sliding"]["characters"], (uid, "actual cap"))


def paired(rows, new, old):
    n = len(rows)
    wins = sum(r[new]["full"] > r[old]["full"] for r in rows)
    losses = sum(r[new]["full"] < r[old]["full"] for r in rows)
    mean = (wins-losses)/n
    margin = 1.96 * sqrt((wins+losses-n*mean**2)/(n*(n-1)))
    return {"wins": wins, "losses": losses, "ties": n-wins-losses, "difference_pp": round(100*mean, 3),
            "paired_95_pp": [round(100*(mean-margin), 3), round(100*(mean+margin), 3)]}


def check_group(rows, stats):
    check(len(rows) == stats["n"] and sum(r["n"] for r in rows) == stats["required"]
          and sum(r["invalid"] for r in rows) == stats["invalid"], "group membership")
    for arm, expected in stats["totals"].items():
        counts = Counter()
        for row in rows:
            counts.update(row[arm])
        check(dict(counts) == expected, f"totals for {arm}")
    for key, summary in stats["vs_sliding"].items():
        check(paired(rows, key, "sliding") == summary, f"{key} vs sliding")
    for key, summary in stats["multi_vs"].items():
        check(paired(rows, "multi", key) == summary, f"multi vs {key}")
    for key, summary in stats.get("sensitivity", {}).items():
        arms = ("three", "multi") if key == "three_vs_multi" else ("multi"+key, "sliding"+key)
        check(paired(rows, *arms) == summary, key)


def dataset(folder):
    tech = folder.name == "technical"
    m = read(folder/"metrics.json")
    s = read(folder/"selection.json")
    pred = folder/("predictions.jsonl" if tech else "predictions.jsonl.gz")
    score = folder/("scores.jsonl" if tech else "scored.jsonl.gz")
    check(s["protocol_sha256"] == sha(BASE/"protocol.md") and
          s["predictions_sha256"] == sha(pred) and m["scored_sha256"] == sha(score) and
          m["selection_sha256"] == sha(folder/"selection.json"), folder.name)
    if folder.parent.name == "recheck":
        check(s["followup_sha256"] == sha(BASE/"followup.md"), "supplement")
    expected = set(m["groups"]["all"]["totals"]) - {"read"}
    ids, scored, controls = set(), [], []
    for row, values in zip(records(pred), records(score), strict=True):
        check(row["id"] not in ids and set(row["arms"]) == expected, row["id"])
        ids.add(row["id"])
        check_budget(row, values)
        if tech and not values["n"]:
            controls.append(row["id"])
        else:
            scored.append(values)
    if tech:
        check(controls == m["controls_not_scored"] and not s["calls"], "control IDs")
    else:
        id_bytes = json.dumps(sorted(ids), separators=(",", ":")).encode()
        check(s["ids_sha256"] == sha256(id_bytes).hexdigest() and len(ids) == s["n"]
              and s["columns"] == ["id", "question", "context"] and not s["model_calls"] and not s["network"],
              "question sample")
    for group, totals in m["groups"].items():
        if group == "all":
            subset = scored
        elif group == "read_full":
            subset = [r for r in scored if r["read"]["full"]]
        elif group == "disjoint":
            subset = [r for r in scored if r["disjoint"]]
        elif tech:
            subset = [r for r in scored if r["corpus"] == group]
        else:
            subset = [r for r in scored if "type_"+r["type"] == group]
        check_group(subset, totals)
    totals = m["groups"]["all"]["totals"]
    print(f"{folder.parent.name}/{folder.name}: {totals['sliding']['full']} -> {totals['multi']['full']} / {len(scored)}")
    return len(ids)


def verify_manifest():
    manifest = read(BASE/"manifest.json")
    bundle = manifest["evidence_bundle"]
    index = BASE/bundle["index_path"]
    plan = manifest["canonical_protocol"]
    check(sha(index) == bundle["index_sha256"], "bundle index")
    check(plan["frozen"] and sha(BASE/plan["path"]) == plan["sha256"] == bundle["protocol_sha256"],
          "frozen protocol")
    info = read(index)
    check(info["protocol_sha256"] == plan["sha256"] and
          info["followup_sha256"] == sha(BASE/"followup.md"), "protocol references")
    for name, expected in info["artifacts"].items():
        check(sha(ROOT/name) == expected, name)
    expected_ids = {f"{m.parent.parent.name}-{m.parent.name}-{task}"
                    for m in BASE.glob("*/*/metrics.json") for task in ("predict", "score")}
    for run in info["runs"]:
        check(run["exit_code"] == 0, run["run_id"])
        stage, split, action = run["run_id"].split("-")
        check(len(run["outputs"]) == 2 and run["start"] <= run["end"], run["run_id"])
        for file, expected in run["outputs"].items():
            check(sha(BASE/stage/split/file) == expected, run["run_id"])
    check(len(info["runs"]) == 18 and {r["run_id"] for r in info["runs"]} == expected_ids, "replay count")
    print(f"Verified {len(info['artifacts'])} file hashes and 18 replay jobs. Index {sha(index)}")


if __name__ == "__main__":
    verify_manifest()
    total = sum(dataset(path.parent) for path in sorted(BASE.glob("*/*/metrics.json")))
    check(total == 55_010, "paired row count including repeat runs and controls")
    print(f"Verified {total} archived rows (including repeat runs and controls). No calls or downloads.")
