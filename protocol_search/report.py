"""Compare frozen rankings, optionally including a local set of public issue titles."""
import argparse
import json
from pathlib import Path

from .benchmark import run
from .index import ROOT, load_sections


def panel(folder, cache, label, *, issues=False):
    cases = json.loads((folder / "cases.json").read_text("utf-8"))
    result = json.loads((folder / "results.json").read_text("utf-8"))
    if run(cache, folder / "cases.json") != result:
        raise ValueError(f"Frozen rankings no longer reproduce in {folder}")
    comparisons = []
    for i, case in enumerate(cases):
        item = {k: case[k] for k in ("id", "question", "gold")}
        if issues:
            url = case["issue_url"]
            if not url.startswith("https://github.com/"):
                raise ValueError("Expected a public GitHub issue URL")
            item["url"] = url
        for mode in ("bm25", "protocol"):
            item[mode] = result["runs"][mode]["rows"][i]["top10"][:5]
        comparisons.append(item)
    return {"label": label, "rows": comparisons, "issues": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("artifacts/my-rfc-sources"))
    parser.add_argument("--probe", type=Path, help="Local cases.json and results.json for public issues")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    groups = [panel(ROOT, args.cache, "QUIC"), panel(ROOT / "extension", args.cache, "HTTP/3 与 QPACK")]
    if args.probe:
        groups.append(panel(args.probe, args.cache, "公开 Issue", issues=True))
    sections = {d.key: [d.title, d.url] for d in load_sections(args.cache)}
    data = json.dumps({"groups": groups, "sections": sections}, ensure_ascii=False).replace("<", "\\u003c")
    html = (ROOT / "comparison.html").read_text("utf-8")
    with args.output.open("x", encoding="utf-8") as f:
        f.write(html.replace("__RESULTS__", data))


if __name__ == "__main__":
    main()
