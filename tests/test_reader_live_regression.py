"""Replay retained s1 failures without a model, credentials or network access."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from page_reader import PageReader, ReadConfig
from run_context import Completion


ROOT = Path(__file__).resolve().parents[1]


class ReaderLiveRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = json.loads((ROOT / "tests/fixtures/rwp1207/reader_cases.json").read_text(encoding="utf-8"))
        cls.cases = {case["name"]: case for case in fixture["cases"]}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name)

    def reader(self, generate, **changes):
        config = dict(max_input_units=10000, max_total_input_units=48000,
                      max_output_tokens=1024, max_output_bytes=16384,
                      retries_per_chunk=0)
        config.update(changes)
        return PageReader(lambda text: len(text.encode("utf-8")), generate,
                          self.store, ReadConfig(**config))

    def test_fixtures_match_retained_raw_artifacts_and_provider_usage(self):
        for case in self.cases.values():
            with self.subTest(case=case["name"]):
                for key in ("record", "page_result"):
                    source = ROOT / case[f"{key}_path"]
                    self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),
                                     case[f"{key}_sha256"])
                page = json.loads((ROOT / case["page_result_path"]).read_text(encoding="utf-8"))
                request = page["requests"][case["request_index"]]
                self.assertEqual(case["raw"], request["raw"])
                self.assertEqual(hashlib.sha256(case["raw"].encode()).hexdigest(), case["raw_sha256"])
                self.assertEqual(case["chunk_text"], json.loads(request["messages"][1]["content"])["webpage_content"])
                record = json.loads((ROOT / case["record_path"]).read_text(encoding="utf-8"))
                visits = [call for call in record["runtime"]["calls"] if call["purpose"] == "visit"]
                self.assertEqual(case["provider_usage"], visits[case["request_index"]]["provider_usage"])

    def test_295_token_1163_byte_reply_no_longer_stops_following_chunk(self):
        case = self.cases["byte_token_mismatch"]
        self.assertEqual(case["provider_usage"]["completion_tokens"], 295)
        self.assertEqual(len(case["raw"].encode("utf-8")), 1163)
        self.assertEqual(case["original_stop_reason"], "response_over_output_estimate")
        # The retained chunk is real. A short synthetic second chunk isolates
        # whether the reader continues; it is not a new task-quality measurement.
        suffix = "\nA further chunk to check."
        empty = '{"evidence": [], "summary": "No relevant evidence."}'
        replies = iter([Completion(case["raw"], case["provider_usage"]), empty])
        reader = self.reader(lambda messages: next(replies))
        end = len(case["chunk_text"])
        chunks = [{"id": 0, "start": 0, "end": end},
                  {"id": 1, "start": end, "end": end + len(suffix)}]
        with patch.object(reader, "split", return_value=chunks):
            result = reader.read("offline", case["goal"], case["chunk_text"] + suffix)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertEqual(result["requests"][0]["provider_output_tokens"], 295)
        self.assertEqual(result["requests"][0]["output_bytes"], 1163)
        self.assertTrue(result["evidence"])
        self.assertEqual(result["usage"]["input_units"], sum(r["input_units"] for r in result["requests"]))
        self.assertEqual(result["coverage"]["checked_ranges"], [[0, end + len(suffix)]])

    def test_real_whole_json_fence_passes_schema_and_keeps_original_reply(self):
        case = self.cases["whole_json_fence"]
        self.assertEqual(case["original_status"], "failed")
        result = self.reader(lambda m: Completion(case["raw"], case["provider_usage"])).read(
            "offline", case["goal"], case["chunk_text"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["requests"][0]["normalization"], "markdown_json_fence")
        self.assertEqual(result["requests"][0]["raw"], case["raw"])
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["evidence_status"], "not_found_in_checked_text")

    def test_fence_does_not_bypass_exact_quote_validation(self):
        raw = '```json\n{"evidence": [{"quote": "This never occurred on this page."}], "summary": "Fabricated"}\n```'
        result = self.reader(lambda m: raw).read("offline", "goal", "The real page.")
        self.assertEqual(result["status"], "extraction_failed")
        self.assertEqual(result["requests"][0]["error"], "quote_not_in_supplied_chunk")
        self.assertEqual(result["evidence"], [])

    def test_only_exact_outer_fence_is_normalized(self):
        inner = '{"evidence": [], "summary": "No match."}'
        for raw in ("```\n" + inner + "\n```", " \n```json\n" + inner + "\n```\n"):
            with self.subTest(accepted=raw):
                result = self.reader(lambda m: raw).read("offline", "goal", "page")
                self.assertEqual(result["status"], "complete")
        for raw in ("Explanation\n```json\n" + inner + "\n```",
                    "```json\n" + inner + "\n```\nExplanation",
                    "```json\n" + inner + "\n```\n```json\n" + inner + "\n```",
                    "```python\n" + inner + "\n```"):
            with self.subTest(rejected=raw):
                result = self.reader(lambda m: raw).read("offline", "goal", "page")
                self.assertEqual(result["status"], "extraction_failed")

    def test_real_byte_limit_retains_received_valid_evidence_then_stops(self):
        case = self.cases["byte_token_mismatch"]
        result = self.reader(lambda m: Completion(case["raw"], case["provider_usage"]),
                             max_output_bytes=1162).read("offline", case["goal"], case["chunk_text"])
        self.assertEqual(result["stop_reason"], "response_over_byte_limit")
        self.assertEqual(result["usage"]["output_bytes"], 1163)
        self.assertEqual(result["usage"]["known_provider_output_tokens"], 295)
        self.assertTrue(result["evidence"])
        self.assertEqual(result["requests"][0]["raw"], case["raw"])

    def test_exact_byte_boundary_is_accepted(self):
        case = self.cases["byte_token_mismatch"]
        result = self.reader(lambda m: Completion(case["raw"], case["provider_usage"]),
                             max_output_bytes=1163).read("offline", case["goal"], case["chunk_text"])
        self.assertEqual(result["stop_reason"], "all_chunks_processed")

    def test_only_actual_provider_tokens_trigger_token_limit(self):
        case = self.cases["byte_token_mismatch"]
        # Synthetic usage probes the boundary, keeping the archived text unchanged.
        for tokens, reason in ((1024, "all_chunks_processed"), (1025, "response_over_provider_token_limit")):
            with self.subTest(provider_output_tokens=tokens):
                usage = {"prompt_tokens": 2322, "completion_tokens": tokens, "total_tokens": 2322 + tokens}
                result = self.reader(lambda m: Completion(case["raw"], usage)).read(
                    "offline", case["goal"], case["chunk_text"])
                self.assertEqual(result["stop_reason"], reason)
                self.assertTrue(result["evidence"])
                self.assertEqual(result["usage"]["known_provider_output_tokens"], tokens)

    def test_unknown_provider_usage_stays_unknown_and_bytes_are_not_tokens(self):
        case = self.cases["byte_token_mismatch"]
        for reply in (case["raw"], Completion(case["raw"], None)):
            with self.subTest(reply_type=type(reply).__name__):
                result = self.reader(lambda m: reply).read("offline", case["goal"], case["chunk_text"])
                request = result["requests"][0]
                self.assertEqual(result["stop_reason"], "all_chunks_processed")
                self.assertIsNone(request["provider_usage"])
                self.assertIsNone(request["provider_output_tokens"])
                self.assertEqual(result["usage"]["known_provider_output_tokens"], 0)
                self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 1)
                self.assertEqual(result["usage"]["output_bytes"], 1163)

    def test_output_token_allowance_does_not_reduce_page_input_unit_budget(self):
        raw = '{"evidence": [], "summary": "No match."}'
        reader = self.reader(lambda m: raw, max_output_tokens=100000)
        cost = reader.input_size(reader.messages("goal", 0, "page"))
        reader.config = ReadConfig(max_input_units=10000, max_total_input_units=cost,
                                   max_output_tokens=100000)
        result = reader.read("offline", "goal", "page")
        self.assertEqual(result["usage"]["calls"], 1)
        self.assertEqual(result["usage"]["input_units"], cost)
        self.assertEqual(result["status"], "complete")


if __name__ == "__main__":
    unittest.main()
