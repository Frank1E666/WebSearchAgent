"""Offline before/after reader replay using retained pilot replies and source backup."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    archive = ROOT.parent / "backup/pilot-repair-pre-20261207/WebSearchAgent_before.zip"
    with zipfile.ZipFile(archive) as backup:
        old_source = backup.read("page_reader.py")
    fixture_path = ROOT / "tests/fixtures/rwp1207/reader_cases.json"
    fixtures = json.loads(fixture_path.read_text(encoding="utf-8"))
    with blocked_network():
        import page_reader as current
        from run_context import Completion
        old = ModuleType("reader_before_repair")
        with patch.dict(sys.modules, {old.__name__: old}):
            exec(compile(old_source, "<backup>/page_reader.py", "exec"), old.__dict__)
        rows = []
        for fixture in fixtures["cases"]:
            is_units = fixture["name"] == "byte_token_mismatch"
            suffix = "\nA further chunk to check." if is_units else ""
            text = fixture["chunk_text"] + suffix
            end = len(fixture["chunk_text"])
            chunks = [{"id": 0, "start": 0, "end": end}]
            if suffix:
                chunks.append({"id": 1, "start": end, "end": len(text)})
            row = {"fixture": fixture["name"], "raw_sha256": fixture["raw_sha256"],
                   "original_page_sha256": fixture["page_result_sha256"],
                   "raw_bytes": len(fixture["raw"].encode("utf-8")),
                   "provider_output_tokens": fixture["provider_usage"]["completion_tokens"],
                   "synthetic_second_chunk": bool(suffix)}
            for label, module in (("before", old), ("after", current)):
                empty = '{"evidence":[],"summary":"No relevant evidence."}'
                replies = iter([fixture["raw"], empty] if label == "before" else
                               [Completion(fixture["raw"], fixture["provider_usage"]), empty])
                config = {"max_output_tokens": 1024, "retries_per_chunk": 0}
                if label == "before":
                    config.update(max_input_tokens=10000, max_total_tokens=48000)
                else:
                    config.update(max_input_units=10000, max_total_input_units=48000, max_output_bytes=16384)
                reader = module.PageReader(lambda s: len(s.encode("utf-8")), lambda m: next(replies),
                                           args.output / fixture["name"] / label, module.ReadConfig(**config))
                with patch.object(reader, "split", return_value=chunks):
                    result = reader.read("offline://retained-pilot-chunk", fixture["goal"], text)
                row[label] = {"calls": result["usage"]["calls"], "status": result["status"],
                              "stop_reason": result["stop_reason"], "evidence_count": len(result["evidence"]),
                              "result_path": result["result_path"]}
            rows.append(row)
    report = {"kind": "offline_retained_reply_regression", "network_blocked": True,
              "real_model_calls": 0, "new_quality_result": False,
              "before_source_sha256": hashlib.sha256(old_source).hexdigest(),
              "after_source_sha256": hashlib.sha256((ROOT / "page_reader.py").read_bytes()).hexdigest(),
              "fixture_sha256": hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
              "limits": "Same 1024 output token setting; input units now exclude output token reservations.",
              "scope": "Real archived first replies. A synthetic second block only tests continuation, not model accuracy.",
              "cases": rows}
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "cases": rows}, ensure_ascii=True))


if __name__ == "__main__":
    main()
