"""Compare actual legacy/new Visit paths with a deterministic, prompt-only extractor.

No model is run and no API is called. The fixture markers make extraction trivial:
this measures source exposure, retention, budget admission and quote provenance,
NOT answer quality, semantic relevance, hallucination rate or live-web accuracy.
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from types import ModuleType
from unittest.mock import patch
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from offline_test_support import blocked_network


FACT = re.compile(r"^\[FACT entity=(\w+) id=(\w+)\] [^\n]+$", re.MULTILINE)
OUTPUT_TOKEN_LIMIT = 1024
MESSAGE_FRAMING_ESTIMATE = 32


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fixture_page(case: dict, default_count: int) -> tuple[str, list[str]]:
    """Generate the same document for all arms; answers are never passed to the stub."""
    paragraphs = [
        f"Section {i:04d}. "
        + "This neutral archive paragraph describes ordinary maintenance records. " * 5
        for i in range(case.get("paragraph_count", default_count))
    ]
    expected = []
    for fact in case["facts"]:
        quote = f"[FACT entity={fact['entity']} id={fact['id']}] {fact['text']}"
        paragraphs[fact["paragraph"]] += "\n" + quote
        if fact["entity"] == "aurora":
            expected.append(quote)
    return "\n\n".join(paragraphs), expected


class PromptOnlyExtractor:
    """Read only the input actually sent by Visit; no access to fixture answers."""

    def __init__(self, legacy: bool):
        self.legacy = legacy
        self.calls: list[dict] = []

    def __call__(self, messages, *args, **kwargs):
        if self.legacy:
            prompt = messages[0]["content"]
            page = prompt.split("## **Webpage Content**", 1)[1].split("## **User Goal**", 1)[0]
            goal = prompt.split("## **User Goal**", 1)[1].split("## **Task Guidelines**", 1)[0]
        else:
            request = json.loads(messages[1]["content"])
            page, goal = request["webpage_content"], request["goal"]
        entity = re.search(r"entity (\w+)", goal).group(1)
        quotes = [m.group(0) for m in FACT.finditer(page) if m.group(1) == entity]
        output = {
            "evidence": "\n".join(quotes) if self.legacy else [{"quote": q} for q in quotes],
            "summary": "Scripted extraction returned visible marked facts only.",
        }
        response = json.dumps(output, ensure_ascii=False)
        self.calls.append({
            "input_utf8_bytes": sum(len(m["content"].encode("utf-8")) for m in messages),
            "visible_page_chars": len(page),
            "visible_page_sha256": digest(page.encode("utf-8")),
            "visible_fact_count": len(quotes),
            "output_utf8_bytes": len(response.encode("utf-8")),
        })
        return response


def load_legacy(archive: Path):
    """Load only Python source from the verified backup; never extract/read .env."""
    with zipfile.ZipFile(archive) as z:
        prompt_source = z.read("prompt.py")
        visit_source = z.read("tool_visit.py")
    prompt_module = ModuleType("prompt")
    exec(compile(prompt_source, "<backup>/prompt.py", "exec"), prompt_module.__dict__)
    visit_module = ModuleType("legacy_tool_visit")
    with patch.dict(sys.modules, {"prompt": prompt_module}):
        exec(compile(visit_source, "<backup>/tool_visit.py", "exec"), visit_module.__dict__)
    return visit_module, digest(visit_source)


def run_old(module, page: str, goal: str, expected: list[str]) -> dict:
    extractor = PromptOnlyExtractor(legacy=True)
    visit = module.Visit()
    with patch.object(visit, "jina_readpage", return_value=page), \
            patch.object(visit, "call_server", side_effect=extractor), \
            redirect_stdout(io.StringIO()):
        returned = visit.readpage("https://example.invalid/longread", goal)
    return {
        "hit_count": sum(q in returned for q in expected),
        "expected_count": len(expected),
        "calls": extractor.calls,
        "request_count": len(extractor.calls),
        "input_units": sum(c["input_utf8_bytes"] + MESSAGE_FRAMING_ESTIMATE for c in extractor.calls),
        "returned_text": returned,
        "full_snapshot_retained": False,
        "coverage_status": "not_reported_by_legacy",
    }


def run_new(module, page: str, goal: str, expected: list[str], budget: int, store: Path) -> dict:
    extractor = PromptOnlyExtractor(legacy=False)
    env = {
        "VISIT_MAX_INPUT_UNITS": "24000",
        "VISIT_MAX_OUTPUT_TOKENS": str(OUTPUT_TOKEN_LIMIT),
        "VISIT_MAX_CALLS": "64",
        "VISIT_MAX_TOTAL_INPUT_UNITS": str(budget),
        "VISIT_RETRIES_PER_CHUNK": "2",
        "VISIT_ARTIFACT_DIR": str(store),
    }
    visit = module.Visit()
    with patch.dict(os.environ, env, clear=True), \
            patch.object(visit, "jina_readpage", return_value=page), \
            patch.object(visit, "call_server", side_effect=extractor), \
            redirect_stdout(io.StringIO()):
        returned = json.loads(visit.readpage("https://example.invalid/longread", goal))
    # Report retains the exact returned payload; aggregations do not grade summaries.
    quotes = [e["quote"] for e in returned["evidence"]]
    snapshot = Path(returned["snapshot_path"])
    retained = snapshot.read_bytes() == page.encode("utf-8")
    exact_offsets = all(page[e["start"]:e["end"]] == e["quote"] for e in returned["evidence"])
    return {
        "hit_count": sum(q in quotes for q in expected),
        "expected_count": len(expected),
        "calls": extractor.calls,
        "request_count": len(extractor.calls),
        "input_units": returned["usage"]["input_units"],
        "configured_budget": budget,
        "full_snapshot_retained": retained,
        "all_quote_offsets_exact": exact_offsets,
        "coverage_status": returned["status"],
        "result": returned,
    }


def summarize(rows: list[dict], arm: str) -> dict:
    expected = sum(r[arm]["expected_count"] for r in rows)
    hit = sum(r[arm]["hit_count"] for r in rows)
    return {
        "scripted_evidence_hits": hit,
        "expected_evidence_count": expected,
        "scripted_evidence_recall": hit / expected if expected else None,
        "request_count": sum(r[arm]["request_count"] for r in rows),
        "input_units": sum(r[arm]["input_units"] for r in rows),
        "full_snapshots_retained": sum(r[arm]["full_snapshot_retained"] for r in rows),
        "complete_pages": sum(r[arm]["coverage_status"] == "complete" for r in rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=ROOT.parent / "backup" / "WebSearch_3_10_original.zip")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "offline-comparison")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    spec = json.loads((ROOT / "tests" / "fixtures" / "longread_cases.json").read_text(encoding="utf-8"))
    env = {"WEBCONTENT_MAXLENGTH": "150000", "DASHSCOPE_API_KEY": "offline-test-key", "JINA_API_KEY": "offline-test-key"}
    rows = []
    with blocked_network(), patch.dict(os.environ, env), patch("dotenv.load_dotenv", return_value=False):
        legacy, legacy_hash = load_legacy(args.baseline)
        import tool_visit as current
        for case in spec["cases"]:
            page, expected = fixture_page(case, spec["paragraph_count"])
            goal = "Find every evidence fact for entity aurora. Cite exact source text."
            old = run_old(legacy, page, goal, expected)
            row = {"id": case["id"], "source_chars": len(page), "source_utf8_bytes": len(page.encode("utf-8")),
                   "source_sha256": digest(page.encode("utf-8")), "expected_quotes": expected, "legacy": old}
            for arm, budget in (("matched_estimate", old["input_units"]), ("coverage_control", 600000)):
                row[arm] = run_new(current, page, goal, expected, budget, args.output / "snapshots" / case["id"] / arm)
            rows.append(row)
    checks = {
        "all_new_snapshots_exact": all(row[arm]["full_snapshot_retained"] for row in rows for arm in ("matched_estimate", "coverage_control")),
        "all_new_quote_offsets_exact": all(row[arm]["all_quote_offsets_exact"] for row in rows for arm in ("matched_estimate", "coverage_control")),
        "all_new_input_units_within_cap": all(row[arm]["input_units"] <= row[arm]["configured_budget"] for row in rows for arm in ("matched_estimate", "coverage_control")),
        "matched_caps_equal_legacy_input_units": all(row["matched_estimate"]["configured_budget"] == row["legacy"]["input_units"] for row in rows),
        "coverage_control_finishes_all_pages": all(row["coverage_control"]["coverage_status"] == "complete" for row in rows),
        "coverage_control_recovers_all_marked_facts": all(row["coverage_control"]["hit_count"] == row["coverage_control"]["expected_count"] for row in rows),
    }
    report = {
        "schema_version": 2,
        "kind": "offline_scripted_source_visibility_comparison",
        "legacy_source_sha256": legacy_hash,
        "current_source_sha256": digest((ROOT / "tool_visit.py").read_bytes()),
        "implementation_sha256": {name: digest((ROOT / name).read_bytes()) for name in ("page_reader.py", "tool_visit.py", "scripts/compare_longread_offline.py", "tests/fixtures/longread_cases.json")},
        "budget_unit": "Input only: UTF-8 content bytes plus 32 estimated chat-framing units per call; output tokens and bytes are separate; not provider token accounting",
        "limitations": [
            "Synthetic documents and a deterministic marker extractor; no model quality or live-web success claim.",
            "Schema 2 uses input-only units. Earlier reports mixed output-token reservations into this counter; values and matched-budget results are not directly comparable to those old reports.",
            "Matched arm caps candidate input units at legacy observed input bytes plus 32 framing units per call; legacy itself did not enforce this cap.",
            "Per-request limit differs: new 24000 units, legacy 150000 characters. Full-coverage control uses additional budget.",
            "Retained snapshot is the complete reader-returned text, not guaranteed original HTML or dynamically rendered DOM.",
            "A matching source quote proves provenance, not entailment or factual correctness."
        ],
        "summary": {arm: summarize(rows, arm) for arm in ("legacy", "matched_estimate", "coverage_control")},
        "checks": checks,
        "cases": rows,
    }
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Offline long-page comparison", "", "Fixed source text, scripted extraction, real Visit execution. **No real-model accuracy result.**", "",
             "Budget unit: input UTF-8 bytes plus 32 framing units per call. Output tokens and response bytes are separate. This schema-2 input-only accounting is not directly comparable to earlier mixed-unit reports.", "",
             "| Case | Legacy evidence | Matched estimate evidence | Coverage control evidence | Matched status |",
             "| --- | --- | --- | --- | --- |"]
    for row in rows:
        counts = [f"{row[a]['hit_count']}/{row[a]['expected_count']}" for a in ("legacy", "matched_estimate", "coverage_control")]
        lines.append(f"| {row['id']} | {' | '.join(counts)} | {row['matched_estimate']['coverage_status']} |")
    lines.extend(["", "## Totals", "", "```json", json.dumps(report["summary"], indent=2), "```", "", "## Checks", "", "```json", json.dumps(checks, indent=2), "```", "", "## Limits", ""])
    lines.extend(f"- {limit}" for limit in report["limitations"])
    (args.output / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"summary": report["summary"], "report": str(args.output / "comparison.json")}, ensure_ascii=True, indent=2))
    if not all(checks.values()):
        raise SystemExit("Comparison invariant failed; inspect comparison.json checks.")


if __name__ == "__main__":
    main()
