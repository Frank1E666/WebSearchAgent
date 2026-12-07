"""Replay the captured quote failure and synthetic ID selections, without network."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_evidence_id_live_regression import (
    FIXTURE_PATH, SCENARIOS, load_fixture, replay_checks, run_evidence_id_replay,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    fixture = load_fixture()
    names = ("react_agent.py", "evidence_store.py", "final_answer.py", "web_eval/harness.py",
             "tests/test_evidence_id_live_regression.py", "scripts/replay_evidence_id_failure.py")
    implementation = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in names}
    rows = []
    for name in SCENARIOS:
        record, provider = run_evidence_id_replay(name, args.output / name)
        rows.append({"scenario": name, "checks": replay_checks(name, record, provider),
                     "scripted_provider_calls": len(provider.requests), "real_model_calls": 0,
                     "source": "captured_failed_trajectory_with_explicit_synthetic_ID_variants",
                     "citation_protocol": record["citation_protocol"],
                     "execution_status": record["execution_status"], "answer_origin": record["answer_origin"],
                     "prediction": record["prediction"], "validation": record["final_answer_validation"],
                     "purposes": dict(Counter(c["purpose"] for c in record["runtime"]["calls"])),
                     "response_origins": provider.origins, "runtime_path": record["runtime"]["result_path"]})
    source_unchanged = all(hashlib.sha256((ROOT / n).read_bytes()).hexdigest() == h
                           for n, h in fixture["original_source_files"].items())
    code_unchanged = all(hashlib.sha256((ROOT / n).read_bytes()).hexdigest() == h
                         for n, h in implementation.items())
    checks = {r["scenario"]: all(r["checks"].values()) for r in rows}
    report = {"kind": "offline_failure_regression_with_synthetic_ID_selection", "network_blocked": True,
              "real_model_calls": 0, "new_api_cost_cny": 0, "new_model_quality_result": False,
              "fixture_sha256": hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest(),
              "implementation_sha256": implementation, "implementation_unchanged_during_run": code_unchanged,
              "captured_sources_unchanged": source_unchanged, "checks": checks,
              "cases": rows, "limitations": fixture["limitations"]}
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "checks": checks, "real_model_calls": 0,
                      "captured_sources_unchanged": source_unchanged}, ensure_ascii=True))
    return 0 if code_unchanged and source_unchanged and all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
