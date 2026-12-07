"""Replay captured read loops/Recall bounds through current controls, without API calls."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_finish_live_regression import (FIXTURE_PATH, SCENARIOS, action_events,
                                       expected_result, load_fixture, run_finish_replay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    names = ("react_agent.py", "run_context.py", "model_requests.py", "page_reader.py",
             "native_protocol.py", "tool_recall.py", "read_reuse.py", "evidence_store.py",
             "final_answer.py", "web_eval/harness.py", "tests/test_finish_live_regression.py",
             "scripts/replay_finish_failures.py")
    hashes = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in names}
    fixture = load_fixture()
    rows, checks = [], {}
    for name in SCENARIOS:
        record, provider = run_finish_replay(name, args.output / name)
        events = action_events(record)
        passed = (len(provider.requests), record["runtime"]["stop_reason"]) == expected_result(name)
        passed &= provider.reader_index == 5
        if name in {"repeat_then_synthetic_final", "synthetic_boolean_recall"}:
            passed &= record["final_answer_validation"]["passed"] and record["prediction"] == fixture["synthetic_terminal_source"]["prediction"]
        if name == "actual_recall_400_rejected":
            passed &= provider.final_index == 0 and record["recall_call_count"] == 0
        if name.startswith("final_"):
            passed &= provider.final_index == 1 and len(record["tool_events"]) == 1
        checks[name] = bool(passed)
        arm = provider.arm
        rows.append({"scenario": name, "scripted_provider_calls": len(provider.requests),
                     "real_model_calls": 0, "before_archived_calls_not_rerun": fixture["cases"][arm]["observed_original_calls"],
                     "stop_reason": record["runtime"]["stop_reason"], "prediction": record["prediction"],
                     "answer_origin": record["answer_origin"], "purposes": dict(Counter(c["purpose"] for c in record["runtime"]["calls"])),
                     "real_snapshot_reader_inputs_exactly_matched": provider.reader_index,
                     "response_origins": provider.origins, "tool_events": record["tool_events"],
                     "recall_calls": record["recall_call_count"], "finalization_requests": provider.final_index,
                     "final_answer_validation": record["final_answer_validation"],
                     "action_events": events, "runtime_path": record["runtime"]["result_path"]})
    unchanged = all(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == value for name, value in hashes.items())
    report = {"kind": "offline_retained_trajectory_with_synthetic_terminal_injection",
              "real_model_calls": 0, "network_blocked": True, "new_model_quality_result": False,
              "fixture_sha256": hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest(),
              "implementation_sha256": hashes, "implementation_unchanged_during_run": unchanged,
              "checks": checks, "cases": rows, "limitations": fixture["limitations"]}
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "checks": checks, "implementation_unchanged": unchanged,
                      "real_model_calls": 0}, ensure_ascii=True))
    return 0 if unchanged and all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
