"""Embed aggregate counts and five coordinate-only cases in the offline teaching page."""
import argparse
import json
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]/"docs/research-v1/retention"
HTML = BASE/"overview.html"
OPEN = '<script type="application/json" id="facts">\n'
CLOSE = "\n</script>"


def facts():
    groups = {}
    for folder in sorted(BASE.glob("*/*/metrics.json")):
        metrics = json.loads(folder.read_bytes())["groups"]["all"]
        arms = {k: [r["full"], r["characters"], r["hits"], r["wire_bytes"], r["fragments"]]
                for k, r in metrics["totals"].items()}
        pairs = {k: [v["wins"], v["losses"], *v["paired_95_pp"]] for k, v in metrics["vs_sliding"].items()}
        key = folder.parent.parent.name+"/"+folder.parent.name
        groups[key] = dict(count=metrics["n"], facts=metrics["required"], arms=arms, pairs=pairs)
    diagnostic = json.loads((BASE/"recount.json").read_bytes())
    cases = {k: case for split in diagnostic.values() for k, case in split["examples"].items()}
    return {"groups": groups, "cases": cases}


def build():
    text = HTML.read_text(encoding="utf-8")
    start = text.index(OPEN)+len(OPEN)
    end = text.index(CLOSE, start)
    data = json.dumps(facts(), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return (text[:start] + data + text[end:]).encode()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    if p.parse_args().check:
        if HTML.read_bytes() != build():
            p.error("Display data is out of sync")
        print("Verified all nine comparisons and five cases.")
    else:
        HTML.write_bytes(build())
