"""Reproduce the retained action failure with current code, without networking."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_action_live_regression import FIXTURE_PATH, action_events, load_fixture, run_replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    implementation = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                      for name in ("react_agent.py", "action_protocol.py", "final_answer.py", "evidence_store.py",
                                   "page_reader.py", "web_eval/harness.py", "model_requests.py", "run_context.py",
                                   "tests/test_action_live_regression.py", "scripts/replay_action_failures.py")}
    fixture = load_fixture()
    before = fixture["sources"]["prefix"]
    rows = []
    for name in ("missing_end_tag", "final_without_read", "fake_quote_after_read",
                 "valid_archived_answer", "invalid_visit_then_answer", "failed_visit_then_answer"):
        result, provider = run_replay(name, args.output / name)
        rows.append({"scenario": name, "scripted_provider_calls": len(provider.requests),
                     "real_model_calls": 0, "execution_status": result["execution_status"],
                     "answer_origin": result["answer_origin"], "stop_reason": result["runtime"]["stop_reason"],
                     "purposes": dict(Counter(call["purpose"] for call in result["runtime"]["calls"])),
                     "prediction": result["prediction"], "tool_events": result["tool_events"],
                     "action_events": action_events(result), "runtime_path": result["runtime"]["result_path"],
                     "execution_audit": result.get("execution_audit"),
                     "final_answer_validation": result.get("final_answer_validation")})
    expected = {"missing_end_tag": (1, "invalid_action"), "final_without_read": (1, "final_answer_rejected"),
                "fake_quote_after_read": (7, "final_answer_rejected"), "valid_archived_answer": (7, None),
                "invalid_visit_then_answer": (1, "tool_protocol_error"),
                "failed_visit_then_answer": (2, "final_answer_rejected")}
    checks = {row["scenario"]: (row["scripted_provider_calls"], row["stop_reason"]) == expected[row["scenario"]] for row in rows}
    report = {"kind": "offline_retained_action_reply_regression", "network_blocked": True,
              "real_model_calls": 0, "new_quality_result": False,
              "fixture_sha256": hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest(),
              "implementation_sha256_at_start": implementation,
              "before": {"kind": "archived_live_observation_not_rerun", "record_path": before["record_path"],
                         "record_sha256": before["record_sha256"], "calls": before["observed_original_call_count"],
                         "tool_events": before["observed_original_tool_events"], "prediction": before["observed_original_prediction"]},
              "limitations": ["The after-provider replays saved replies on CPU, not fresh inference.",
                              "Token usage fields are captured fixtures, not newly consumed tokens or charges.",
                              "Failed-Visit response and invalid URL are explicit fault injections.",
                              "The positive control uses the full frozen page and verifies every reader input matches the archived reply."],
              "checks": checks, "cases": rows}
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "checks": checks, "real_model_calls": 0}, ensure_ascii=True))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
