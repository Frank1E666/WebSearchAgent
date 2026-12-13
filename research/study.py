"""Build a single local results page from the retained per-arm score receipts."""
import json

from .report import ASSETS
from .sources import ROOT, read_json, digest

DOCS = ROOT / "docs" / "research-v1"


def payload():
    result = {}
    for name in ("hotpot", "cards"):
        run = DOCS / "results" / name
        metrics = read_json(run/"metrics.json")
        for item in ("predictions", "scored"):
            if digest((run / (item + ".jsonl.gz")).read_bytes()) != metrics[item+"_sha256"]:
                raise ValueError("Stored result changed")
        result[name] = {k: metrics[k] for k in ("2", "4")}
    compare = DOCS / "results" / "sliding"
    metrics = read_json(compare / "metrics.json")
    if metrics["paired_sha256"] != digest((compare/"paired.jsonl").read_bytes()):
        raise ValueError("Development result changed")
    result["libraries"] = {name: metrics[name] for name in ("frameworks", "python")}
    result["order"] = read_json(DOCS/"results"/"order"/"diagnostics.json")["2"]
    return result


def build():
    template = (ASSETS / "study.html").read_text(encoding="utf-8")
    data = json.dumps(payload(), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    target = DOCS / "overview.html"
    target.write_text(template.replace("__EMBED_SCORES__", data), encoding="utf-8", newline="\n")
    return target


if __name__ == "__main__":
    print(build())
