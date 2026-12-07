"""Reproduce the archived prefix loop with CPU-only scripted responses.

No API credentials, providers or webpages are accessed. Results are written to
a fresh directory so neither the original pilot nor an earlier replay changes.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_live_loop_regression import ARCHIVE, LivePrefixLoopRegression


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts/fix1207/loop")
    parser.add_argument("--receipt", type=Path, default=ROOT / "artifacts/fix1207/loop-replay.json")
    args = parser.parse_args()
    if args.output_dir.exists() or args.receipt.exists():
        parser.error("Replay output already exists; choose fresh output and receipt paths.")
    args.output_dir.mkdir(parents=True)
    archive_record = ARCHIVE / "record.json"
    record_hash = hashlib.sha256(archive_record.read_bytes()).hexdigest()
    fixture = LivePrefixLoopRegression(methodName="test_real_first_prefix_loop_stops_after_three_reads_before_scratchpad")
    fixture.setUp()  # imports and execution are covered by blocked_network
    try:
        fixture.root = args.output_dir
        results = {}
        for label, enabled in (("detector_disabled", False), ("detector_enabled", True)):
            result, context = fixture.replay(detect=enabled)
            progress_file = context.directory / "visit_progress.jsonl"
            events = ([json.loads(line) for line in progress_file.read_text(encoding="utf-8").splitlines()]
                      if progress_file.exists() else [])
            results[label] = {
                "call_count": result["runtime"]["call_count"],
                "purposes": [call["purpose"] for call in result["runtime"]["calls"]],
                "termination": result["termination"],
                "answer_origin": result["answer_origin"],
                "status": result["status"],
                "progress_events": events,
                "messages_path": str(context.directory / "messages.json"),
                "runtime_result_path": str(context.directory / "result.json"),
                "progress_path": str(progress_file) if progress_file.exists() else None,
            }
        receipt = {
            "schema_version": 1,
            "verification_kind": "offline_control_flow_replay",
            "provider": "CPU scripted substitute; network is blocked",
            "source_record_path": str(archive_record),
            "source_record_sha256": record_hash,
            "original_call_count": fixture.record["runtime"]["call_count"],
            "original_termination": fixture.record["runtime"]["stop_reason"],
            "replay_inputs": {
                "main_actions": "Recorded tool_events in original order; no new model inference.",
                "visit_outputs": "Archived page results; checked_ranges derived only from processed chunks.",
                "scratchpad": "Fixed CPU text substitute, preserving every-third-tool request admission.",
                "planning": "Disabled to match the pilot's fixed planning protocol.",
                "token_accounting": "Each scripted completion uses total_tokens=1; these totals are synthetic.",
            },
            "results": results,
            "limits": [
                "Call-count comparison validates executor control flow only.",
                "This is not a new live-model accuracy, latency or billing experiment.",
                "No claim about the model choosing different actions after improved prompts.",
            ],
            "source_record_unchanged": hashlib.sha256(archive_record.read_bytes()).hexdigest() == record_hash,
        }
    finally:
        fixture.doCleanups()
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    with args.receipt.open("x", encoding="utf-8") as output:
        json.dump(receipt, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"receipt": str(args.receipt), "call_counts": {
        label: value["call_count"] for label, value in results.items()}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
