"""Retained text regressions plus declared synthetic native envelopes, offline."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_native_live_regression import FIXTURE_PATH, SCENARIOS, expected_result, load_fixture, run_native_replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    names = ("react_agent.py", "native_protocol.py", "model_requests.py", "run_context.py", "page_reader.py",
             "web_eval/harness.py", "final_answer.py", "evidence_store.py",
             "tests/test_native_live_regression.py", "scripts/replay_native_failures.py")
    hashes = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in names}
    fixture = load_fixture()
    for source in fixture["failures"]:
        assert hashlib.sha256((ROOT / source["record_path"]).read_bytes()).hexdigest() == source["record_sha256"]
        assert hashlib.sha256(source["raw"].encode()).hexdigest() == source["raw_sha256"]
    for label in ("record", "reader_page"):
        source = fixture["positive"]
        assert hashlib.sha256((ROOT / source[label + "_path"]).read_bytes()).hexdigest() == source[label + "_sha256"]
    rows = []
    for name in SCENARIOS:
        record, provider = run_native_replay(name, args.output / name)
        rows.append({"scenario": name, "scripted_provider_calls": len(provider.requests), "real_model_calls": 0,
                     "stop_reason": record["runtime"]["stop_reason"], "answer_origin": record["answer_origin"],
                     "execution_status": record["execution_status"], "prediction": record["prediction"],
                     "tool_events": record["tool_events"], "execution_audit": record["execution_audit"],
                     "final_answer_validation": record["final_answer_validation"],
                     "purposes": dict(Counter(c["purpose"] for c in record["runtime"]["calls"])),
                     "runtime_path": record["runtime"]["result_path"],
                     "synthetic_native_envelope": "legacy" not in name,
                     "original_metadata_reconstructed": False})
    checks = {row["scenario"]: (row["scripted_provider_calls"], row["stop_reason"]) == expected_result(row["scenario"])
              for row in rows}
    for row in rows:
        name = row["scenario"]
        if name == "native_valid_read":
            checks[name] &= (row["final_answer_validation"]["passed"] and
                             len(row["final_answer_validation"]["citations"]) == 2 and
                             row["prediction"] == fixture["positive"]["final_prediction"])
        elif name != "native_fake_quote_after_read":
            checks[name] &= not row["tool_events"]
    unchanged = all(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == value for name, value in hashes.items())
    report = {"kind": "offline_archived_text_and_synthetic_native_envelope_regression",
              "real_model_calls": 0, "network_blocked": True, "new_quality_result": False,
              "fixture_sha256": hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest(),
              "implementation_sha256": hashes, "implementation_unchanged_during_run": unchanged,
              "captured_failures": [{key: source[key] for key in ("name", "record_path", "record_sha256", "raw_sha256", "metadata_status")}
                                    for source in fixture["failures"]],
              "checks": checks, "cases": rows,
              "limitations": [
                  "Two missing-tag raw texts are copied exactly from real completed experiments.",
                  "Native envelopes, IDs and finish reasons are synthetic, not original provider responses.",
                  "Unknown original finish_reason/tool_calls remain explicitly unknown; no metadata recovery is claimed.",
                  "The full-page native positive control reuses five captured reader replies only after exact input-hash matching.",
                  "Plain JSON final placement is a synthetic protocol conversion of a captured valid answer.",
                  "Usage counters are captured fixtures, not new tokens, API charges or native-provider compatibility evidence."
              ]}
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "checks": checks, "implementation_unchanged": unchanged, "real_model_calls": 0}, ensure_ascii=True))
    return 0 if unchanged and all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
