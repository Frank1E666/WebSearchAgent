"""CPU-only tests of actual partitioning, provenance and request accounting."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from page_reader import ExtractionError, PageReader, ReadConfig


def answer(*quotes, summary="Candidate evidence from this chunk."):
    return json.dumps({"evidence": [{"quote": q} for q in quotes], "summary": summary},
                      ensure_ascii=False)


class PageReaderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Path(self.directory.name)

    def reader(self, generate=None, **changes):
        values = dict(max_input_units=1400, max_output_tokens=600,
                      max_calls=64, max_total_input_units=100000, retries_per_chunk=2)
        values.update(changes)
        return PageReader(len, generate or (lambda messages: answer()), self.store, ReadConfig(**values))

    def test_partition_reassembles_every_character_and_fits_actual_prompts(self):
        content = "标题\n\n" + "😀数据 retained. " * 400 + "\n\nThe last line."
        reader = self.reader(overlap_chars=0)
        chunks = reader.split("find data", content)
        self.assertGreater(len(chunks), 2)
        self.assertEqual("".join(content[c["start"]:c["end"]] for c in chunks), content)
        self.assertEqual(chunks[0]["start"], 0)
        self.assertEqual(chunks[-1]["end"], len(content))
        for left, right in zip(chunks, chunks[1:]):
            self.assertEqual(left["end"], right["start"])
        for chunk in chunks:
            self.assertLessEqual(reader.input_size(reader.messages(
                "find data", chunk["id"], content[chunk["start"]:chunk["end"]])), 1400)

    def test_tail_unicode_quote_is_retained_with_exact_snapshot_offsets(self):
        quote = "独角兽于2026年发布了 Aurora。"
        content = ("Unrelated background.\n\n" * 250) + quote
        seen = []

        def generate(messages):
            text = json.loads(messages[1]["content"])["webpage_content"]
            seen.append(text)
            return answer(quote) if quote in text else answer()

        result = self.reader(generate).read("https://example.invalid", "Aurora", content)
        self.assertEqual(result["status"], "complete")
        self.assertIn(quote, seen[0], "Relevant tail should be inspected first")
        self.assertEqual(Path(result["snapshot_path"]).read_text(encoding="utf-8"), content)
        self.assertEqual(result["coverage"]["checked_chars"], len(content))
        self.assertEqual(result["coverage"]["checked_ranges"], [[0, len(content)]])
        item = result["evidence"][0]
        self.assertEqual(content[item["start"]:item["end"]], quote)

    def test_long_paragraph_prefers_sentence_boundaries(self):
        content = "A complete sentence. " * 400
        chunks = self.reader().split("sentence", content)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(content[c["start"]:c["end"]].endswith(". ") for c in chunks))

    def test_overlap_preserves_short_fact_crossing_a_hard_split(self):
        goal = "fact"
        blank = "x" * 5000
        boundary = self.reader(overlap_chars=0).split(goal, blank)[0]["end"]
        quote = "[FACT Aurora was released in the year 2026]"
        start = boundary - 20
        content = blank[:start] + quote + blank[start + len(quote):]

        def generate(messages):
            text = json.loads(messages[1]["content"])["webpage_content"]
            return answer(quote) if quote in text else answer()

        old = self.reader(generate, overlap_chars=0).read("offline", goal, content)
        new = self.reader(generate, overlap_chars=128).read("offline", goal, content)
        self.assertEqual(old["evidence"], [])
        self.assertEqual(len(new["evidence"]), 1)
        self.assertEqual(new["evidence"][0]["quote"], quote)
        self.assertEqual(new["coverage"]["checked_chars"], len(content))
        self.assertGreater(sum(c["end"] - c["start"] for c in new["chunks"]), len(content))

    def test_overlap_deduplicates_identical_evidence_spans(self):
        content = "x" * 5000
        reader = self.reader()
        chunks = reader.split("goal", content)
        start = chunks[1]["start"] + 5
        quote = "unique"
        content = content[:start] + quote + content[start + len(quote):]

        def generate(messages):
            text = json.loads(messages[1]["content"])["webpage_content"]
            return answer(quote) if quote in text else answer()

        result = self.reader(generate).read("offline", "goal", content)
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(result["evidence"][0]["start"], start)

    def test_budget_limit_returns_partial_coverage_and_explicit_unread_chunks(self):
        content = "Some content.\n\n" * 400
        result = self.reader(max_calls=1).read("offline", "none", content)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["stop_reason"], "max_calls")
        self.assertEqual(len(result["requests"]), 1)
        self.assertTrue(result["coverage"]["unread_chunks"])
        self.assertLess(result["coverage"]["checked_chars"], len(content))
        self.assertEqual(result["evidence_status"], "not_found_in_checked_text")

    def test_insufficient_total_budget_prevents_first_request_and_keeps_page(self):
        called = []
        reader = self.reader(lambda m: called.append(m), max_total_input_units=5)
        result = reader.read("offline", "goal", "Preserve me")
        self.assertEqual(called, [])
        self.assertEqual(result["usage"]["calls"], 0)
        self.assertEqual(result["stop_reason"], "max_total_input_units")
        self.assertEqual(Path(result["snapshot_path"]).read_text(), "Preserve me")

    def test_empty_reply_is_bounded_and_each_attempt_is_charged(self):
        result = self.reader(lambda m: "").read("offline", "goal", "Some page")
        self.assertEqual(result["status"], "extraction_failed")
        self.assertEqual(result["usage"]["calls"], 3)
        self.assertEqual(result["usage"]["input_units"],
                         sum(r["input_units"] for r in result["requests"]))
        self.assertTrue(all(r["status"] == "failed" for r in result["requests"]))

    def test_fourth_valid_reply_is_processed_without_changing_input(self):
        replies = iter(["invalid", "invalid", "invalid", answer("seven parts")])
        result = self.reader(lambda m: next(replies), retries_per_chunk=3).read(
            "offline", "parts", "There are seven parts.")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["usage"]["calls"], 4)
        self.assertEqual(result["evidence"][0]["quote"], "seven parts")
        self.assertEqual(result["requests"][0]["messages"], result["requests"][-1]["messages"])

    def test_fabricated_quote_cannot_become_evidence(self):
        result = self.reader(lambda m: answer("this is absent")).read("offline", "goal", "Only this exists.")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["status"], "extraction_failed")
        self.assertTrue(all(r["error"] == "quote_not_in_supplied_chunk" for r in result["requests"]))

    def test_schema_error_is_not_accepted_as_success(self):
        for raw in ('[]', '{"evidence": [], "summary": 3}',
                    '{"evidence": [{"quote": ""}], "summary": ""}',
                    '{"evidence": [], "summary": "", "extra": 1}'):
            with self.subTest(raw=raw):
                result = self.reader(lambda m: raw, retries_per_chunk=0).read("offline", "goal", "page")
                self.assertEqual(result["status"], "extraction_failed")

    def test_repeated_quote_reports_one_location_and_occurrence_count(self):
        content = "a " * 200
        result = self.reader(lambda m: answer("a", "a")).read("offline", "a", content)
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(result["evidence"][0]["start"], 0)
        self.assertEqual(result["evidence"][0]["occurrence_count"], 200)

    def test_transport_failure_is_recorded_then_retried(self):
        calls = []

        def generate(messages):
            calls.append(messages)
            if len(calls) == 1:
                raise ExtractionError("offline_timeout")
            return answer("kept")

        result = self.reader(generate).read("offline", "goal", "kept")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["requests"][0]["error"], "offline_timeout")
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 2)

    def test_interruption_leaves_prior_evidence_and_in_flight_request(self):
        calls = []

        def generate(messages):
            calls.append(messages)
            if len(calls) == 2:
                raise KeyboardInterrupt()
            text = json.loads(messages[1]["content"])["webpage_content"]
            return answer(text[:20])

        reader = self.reader(generate)
        with self.assertRaises(KeyboardInterrupt):
            reader.read("offline", "goal", "Long evidence paragraph.\n\n" * 200)
        result = json.loads(next(self.store.glob("*/result.json")).read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["requests"][-1]["status"], "in_flight")
        self.assertEqual(len(result["coverage"]["processed_chunks"]), 1)
        self.assertEqual(len(result["coverage"]["in_flight_chunks"]), 1)
        self.assertEqual(len(result["evidence"]), 1)
        self.assertTrue(Path(result["snapshot_path"]).exists())

    def test_oversized_reply_stops_and_records_bytes_separately(self):
        result = self.reader(lambda m: "x" * 1000, max_output_bytes=600).read("offline", "goal", "page")
        self.assertEqual(result["status"], "extraction_failed")
        self.assertEqual(result["stop_reason"], "response_over_byte_limit")
        self.assertEqual(result["usage"]["calls"], 1)
        self.assertEqual(result["usage"]["output_bytes"], 1000)
        self.assertEqual(result["usage"]["input_units"], result["requests"][0]["input_units"])

    def test_valid_chinese_reply_over_byte_limit_keeps_evidence_then_stops(self):
        quote = "Aurora发布于2026年。"
        content = quote + "\n\n" + "背景文字。\n\n" * 500
        reader = PageReader(
            lambda text: len(text.encode("utf-8")),
            lambda messages: answer(quote, summary="这是一份较长的中文摘要。" * 20),
            self.store,
            ReadConfig(max_input_units=1400, max_output_bytes=64,
                       max_calls=64, max_total_input_units=100000),
        )
        result = reader.read("offline", "Aurora", content)
        self.assertEqual(result["usage"]["calls"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["stop_reason"], "response_over_byte_limit")
        self.assertEqual(result["evidence"][0]["quote"], quote)
        self.assertEqual(result["requests"][0]["status"], "processed")
        self.assertGreater(result["requests"][0]["output_bytes"], 64)
        self.assertIsNone(result["requests"][0]["provider_output_tokens"])
        self.assertTrue(result["coverage"]["unread_chunks"])

    def test_full_scan_without_evidence_is_not_claimed_to_prove_absence(self):
        result = self.reader().read("offline", "goal", "No matching item here")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["evidence_status"], "not_found_in_checked_text")
        self.assertEqual(result["evidence_validation"], "exact_quote_presence_only_not_entailment")

    def test_each_visit_keeps_an_independent_snapshot(self):
        reader = self.reader()
        first = reader.read("same-url", "goal", "version one")
        second = reader.read("same-url", "goal", "version two")
        self.assertNotEqual(first["snapshot_path"], second["snapshot_path"])
        self.assertEqual(Path(first["snapshot_path"]).read_text(), "version one")

    def test_impossible_prompt_retains_snapshot_and_calls_nothing(self):
        result = self.reader(max_input_units=3).read("offline", "goal", "page")
        self.assertEqual(result["status"], "extraction_failed")
        self.assertEqual(result["usage"]["calls"], 0)
        self.assertTrue(Path(result["snapshot_path"]).exists())

    def test_empty_content_is_reported_without_a_model_call(self):
        result = self.reader().read("offline", "goal", "")
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["stop_reason"], "empty_page")
        self.assertEqual(result["usage"]["calls"], 0)


if __name__ == "__main__":
    unittest.main()
