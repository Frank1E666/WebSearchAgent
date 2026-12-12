"""Verify the archived top-five candidates through the task-local EvidenceStore."""
import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from evidence_store import EvidenceStore
from .__main__ import citations
from .index import ROOT, Index, load_sections
from .report import panel


def verify(cache, probe=None):
    index = Index(load_sections(cache))
    archive = ROOT.parent / "docs/experiments/quote-check.json"
    expected = json.loads(archive.read_text("utf-8"))
    sources = {s.key.split("#")[0] for s in index.docs}
    if len(index.docs) != expected["sections_checked"] or len(sources) != expected["n_docs"]:
        raise ValueError("Unexpected corpus size")
    for n in sources:
        raw = (cache / f"rfc{n}.txt").read_bytes().decode("utf-8")
        for s in index.docs:
            if s.key.startswith(f"{n}#") and not raw.startswith(s.text, s.start):
                raise ValueError(f"Incorrect section offset: {s.key}")

    folders = {"quic": ROOT, "extension": ROOT / "extension"}
    if probe:
        folders["issue"] = probe
    with TemporaryDirectory() as tmp:
        for name, folder in folders.items():
            rows = panel(folder, cache, name, issues=name == "issue")["rows"]
            stats = {"queries": len(rows), "exact_quotes": 0, "question_language": {}}
            for case in rows:
                run = citations(index, case["question"], cache, Path(tmp))
                store = EvidenceStore(Path(tmp) / run["run_id"], run["run_id"])
                items = run["citations"]
                ids = {item["evidence_id"] for item in items}
                if [item["section"] for item in items] != case["protocol"]:
                    raise ValueError(f"Unexpected CLI ranking in {name}/{case['id']}")
                for item in items:
                    ref = store.materialize_citation(item["evidence_id"], evidence_ids=ids)
                    if any(ref[k] != item[k] for k in item if k != "section"):
                        raise ValueError(f"Evidence mismatch for {item['section']}")
                stats["exact_quotes"] += len(items)
                key = "has_english" if re.search("[a-zA-Z]", case["question"]) else "no_english"
                group = stats["question_language"].setdefault(key, dict(n=0, baseline=0, combined=0))
                group["n"] += 1
                group["baseline"] += set(case["gold"]) <= set(case["bm25"])
                group["combined"] += set(case["gold"]) <= set(case["protocol"])
            if stats != expected["splits"][name]:
                raise ValueError(f"Quote audit changed for {name}")
            print(name, stats["queries"], "queries,", stats["exact_quotes"], "verified quotes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("artifacts/my-rfc-sources"))
    parser.add_argument("--probe", type=Path, help="Include the reconstructed Issue probe")
    args = parser.parse_args()
    verify(args.cache, args.probe)
