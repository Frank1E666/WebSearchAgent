"""Real retained replies through the current executor; all providers are offline.

Captured usage values are replay data, not new token consumption or charges.
The original live prefix record is the before observation, not a new model run.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
with blocked_network():
    from web_eval.data import load_dataset
    from web_eval.harness import FrozenVisit, run_case

FIXTURE_PATH = ROOT / "tests/fixtures/rwr1207/action_cases.json"


def load_fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def digest(value):
    return hashlib.sha256(value).hexdigest()


class ArchivedProvider:
    def __init__(self, main_replies, reader_replies=()):
        self.main_replies = iter(deepcopy(main_replies))
        self.reader_replies = iter(deepcopy(reader_replies))
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        assert kwargs["max_retries"] == 0
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Extract evidence relevant"):
            reply = next(self.reader_replies)
            actual = digest(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode())
            if actual != reply["messages_sha256"]:
                raise AssertionError("Retained reader reply no longer corresponds to the supplied chunk")
        elif messages[0]["content"].startswith("Preserve evidence_id"):
            raise AssertionError("No replay scenario needs a Scratchpad request")
        else:
            reply = next(self.main_replies)
        return SimpleNamespace(
            id="offline-replay-" + str(len(self.requests)),
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply["raw"]), finish_reason="stop")],
            usage=SimpleNamespace(**reply["provider_usage"]),
        )


def run_replay(name, output_dir):
    """Named CPU replay, shared by regression tests and the report script."""
    fixture = load_fixture()
    prefix, chunk = fixture["sources"]["prefix"], fixture["sources"]["chunk"]
    _, sources, _ = load_dataset(ROOT / "data/web_reading_dev_v2")
    readers = []
    arm = "chunk"
    if name == "missing_end_tag":
        mains = prefix["main_replies"]
        arm = "prefix"
    elif name == "final_without_read":
        mains = [prefix["main_replies"][1]]
    elif name == "fake_quote_after_read":
        mains = [chunk["main_replies"][0], prefix["main_replies"][1]]
        readers = chunk["reader_replies"]
    elif name == "valid_archived_answer":
        mains, readers = chunk["main_replies"], chunk["reader_replies"]
    elif name == "invalid_visit_then_answer":
        first = deepcopy(chunk["main_replies"][0])
        first["raw"] = '<tool_call>{"name":"visit","arguments":{"url":"https://outside.invalid/","goal":"Find timeout behavior"}}</tool_call>'
        mains = [first, chunk["main_replies"][1]]
    elif name == "failed_visit_then_answer":
        mains = chunk["main_replies"]
    else:
        raise ValueError(name)
    provider = ArchivedProvider(mains, readers)
    with blocked_network():
        if name == "failed_visit_then_answer":
            with patch.object(FrozenVisit, "call", return_value=json.dumps({"status": "error", "error": "offline injected fetch failure"})):
                record = run_case(fixture["case"], sources, arm, output_dir, model="offline-replay", provider=provider)
        else:
            record = run_case(fixture["case"], sources, arm, output_dir, model="offline-replay", provider=provider)
    return record, provider


def action_events(record):
    runtime_dir = Path(record["runtime"]["result_path"]).parent
    return [json.loads(line) for line in (runtime_dir / "action_events.jsonl").read_text(encoding="utf-8").splitlines()]


class ActionLiveRegressionTests(unittest.TestCase):
    def test_fixture_matches_original_records_logs_and_reader_requests(self):
        fixture = load_fixture()
        for arm, source in fixture["sources"].items():
            with self.subTest(arm=arm):
                for label in ("record", "execution_log"):
                    self.assertEqual(digest((ROOT / source[label + "_path"]).read_bytes()), source[label + "_sha256"])
                original = json.loads((ROOT / source["record_path"]).read_text(encoding="utf-8"))
                assistants = [m["content"] for m in original["raw_result"]["messages"] if m["role"] == "assistant"]
                self.assertEqual(assistants, [r["raw"] for r in source["main_replies"]])
                for reply in source["main_replies"]:
                    self.assertEqual(digest(reply["raw"].encode()), reply["raw_sha256"])
        chunk = fixture["sources"]["chunk"]
        self.assertEqual(digest((ROOT / chunk["reader_page_path"]).read_bytes()), chunk["reader_page_sha256"])
        page = json.loads((ROOT / chunk["reader_page_path"]).read_text(encoding="utf-8"))
        self.assertEqual([q["raw"] for q in page["requests"]], [r["raw"] for r in chunk["reader_replies"]])

    def test_missing_end_tag_stops_after_first_main_before_dispatch_or_second_main(self):
        with TemporaryDirectory() as directory:
            record, provider = run_replay("missing_end_tag", Path(directory) / "case")
            events = action_events(record)
            self.assertEqual(events[-1]["phase"], "rejected")
            self.assertFalse(any(event["phase"] == "started" for event in events))
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(record["runtime"]["stop_reason"], "invalid_action")
        self.assertEqual(record["tool_events"], [])
        self.assertEqual(record["page_result_paths"], [])
        self.assertEqual(record["answer_origin"], "executor")
        self.assertEqual(record["raw_result"]["messages"][-1]["content"], load_fixture()["sources"]["prefix"]["main_replies"][0]["raw"])

    def test_real_fabricated_final_without_read_is_rejected(self):
        with TemporaryDirectory() as directory:
            record, provider = run_replay("final_without_read", Path(directory) / "case")
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(record["runtime"]["stop_reason"], "final_answer_rejected")
        self.assertEqual(record["answer_origin"], "executor")
        self.assertEqual(record["page_result_paths"], [])
        self.assertEqual(record["final_answer_validation"]["reason"], "answer_without_source_read")

    def test_reading_real_page_does_not_legitimize_fabricated_quote(self):
        with TemporaryDirectory() as directory:
            record, provider = run_replay("fake_quote_after_read", Path(directory) / "case")
            self.assertTrue(record["extracted_evidence"])
            self.assertTrue(action_events(record))
        self.assertEqual(len(provider.requests), 7)
        self.assertEqual(record["runtime"]["stop_reason"], "final_answer_rejected")
        self.assertEqual(record["answer_origin"], "executor")
        self.assertEqual(record["final_answer_validation"]["reason"], "quote_not_in_returned_evidence")

    def test_valid_archived_read_and_answer_are_accepted(self):
        with TemporaryDirectory() as directory:
            record, provider = run_replay("valid_archived_answer", Path(directory) / "case")
            self.assertTrue(action_events(record))
        original = load_fixture()["sources"]["chunk"]["observed_original_prediction"]
        self.assertEqual(record["prediction"], original)
        self.assertEqual(len(provider.requests), 7)
        self.assertEqual(record["execution_status"], "finished")
        self.assertEqual(record["answer_origin"], "model")
        self.assertTrue(record["execution_audit"]["valid"])
        self.assertTrue(record["final_answer_validation"]["passed"])
        self.assertEqual(len(record["final_answer_validation"]["citations"]), 2)

    def test_invalid_or_failed_visit_does_not_count_as_source_read(self):
        for name in ("invalid_visit_then_answer", "failed_visit_then_answer"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                record, provider = run_replay(name, Path(directory) / "case")
                self.assertTrue(action_events(record))
                self.assertEqual(record["answer_origin"], "executor")
                self.assertEqual(record["runtime"]["stop_reason"],
                                 "tool_protocol_error" if name == "invalid_visit_then_answer" else "final_answer_rejected")
                self.assertEqual(record["page_result_paths"], [])
                self.assertEqual(len(provider.requests), 1 if name == "invalid_visit_then_answer" else 2)
                self.assertEqual(record["execution_audit"]["checked_urls"], [])


if __name__ == "__main__":
    unittest.main()
