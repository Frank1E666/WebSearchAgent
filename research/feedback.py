"""Aggregate local blind choices. Never export questions, text, comments or user identifiers."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import json
from pathlib import Path

from .runtime import OUTPUT
from .sources import read_json


def summary(root):
    groups = defaultdict(Counter)
    for manifest in (Path(root)/"comparisons").glob("*/assignment.json"):
        info = read_json(manifest)
        group = " vs ".join(sorted(info["order"])) + f" | {info['scope']} | K={info['reads_per_arm']}"
        if "fixed_strategy" in info:
            group += f" | strategy={info['fixed_strategy']}"
        counts = groups[group]
        counts["started"] += 1
        response = manifest.with_name("feedback.json")
        if not response.is_file():
            counts["incomplete"] += 1
            continue
        data = read_json(response)
        counts["submitted"] += 1
        if info["identical"]:
            counts["identical"] += 1
            continue
        counts["distinct"] += 1
        counts["choice_"+data["selected"]] += 1
    return dict(groups)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=OUTPUT)
    print(json.dumps(summary(p.parse_args().root), ensure_ascii=False, indent=2))
