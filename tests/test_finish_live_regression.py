"""Replay retained failures through current controls, with no provider requests.

Retained Main responses are injections under changed prompts. Reader responses
are replayed only after exact input SHA matching. Successful terminal answers
and the new boolean Recall request are explicitly synthetic.
"""
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
with blocked_network():
    from web_eval.data import load_dataset
    from web_eval.harness import EvalLimits, run_case


FIXTURE_PATH = ROOT / "tests/fixtures/finishfix1207/finish_trajectories.json"
SCENARIOS = ("repeat_then_synthetic_final", "final_still_calls_tool", "final_forged_quote",
             "actual_recall_400_rejected", "synthetic_boolean_recall")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def sdk_object(value):
    if isinstance(value, dict):
        result = SimpleNamespace(**{key: sdk_object(item) for key, item in value.items()})
        result.model_dump = lambda **kwargs: deepcopy(value)
        return result
    if isinstance(value, list):
        return [sdk_object(item) for item in value]
    return value


def synthetic_envelope(model, *, prediction=None, arguments=None):
    message = {"role": "assistant", "content": json.dumps(prediction, ensure_ascii=False), "tool_calls": None}
    if arguments is not None:
        message.update(content=None, tool_calls=[{"id": "synthetic-bool-recall", "type": "function",
                        "function": {"name": "recall", "arguments": json.dumps(arguments)}}])
    return {"id": "synthetic-terminal-or-bool-recall", "model": model, "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if arguments is not None else "stop"}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}


class FinishReplayProvider:
    def __init__(self, scenario, arm, fixture):
        self.scenario, self.arm, self.fixture = scenario, arm, fixture
        self.retained = fixture["cases"][arm]
        self.requests, self.origins = [], []
        self.reader_index = self.main_index = self.final_index = 0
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
        actual_hash = digest(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode())
        captured = None
        if messages[0]["content"].startswith("Extract evidence relevant"):
            captured = self.retained["first_visit_readers"][self.reader_index]
            self.reader_index += 1
            if captured["messages_sha256"] != actual_hash:
                raise AssertionError("Retained Reader response requires its exact original input")
            origin = {"kind": "retained_reader_exact_input", "input_hash_matches": True}
        elif kwargs.get("tools"):
            self.main_index += 1
            if self.scenario == "synthetic_boolean_recall" and self.main_index == 2:
                payload = json.loads(messages[-1]["content"])
                # Rebind the retained second evidence span to this replay's new task ID.
                entry = next(e for e in payload["evidence"] if e["start"] == 23288)
                body = synthetic_envelope(kwargs["model"], arguments={
                    "evidence_id": entry["evidence_id"], "include_context": True})
                origin = {"kind": "synthetic_boolean_recall_request", "input_hash_matches": None}
            elif self.scenario == "synthetic_boolean_recall" and self.main_index == 3:
                body = synthetic_envelope(kwargs["model"], prediction=self.fixture["synthetic_terminal_source"]["prediction"])
                origin = {"kind": "synthetic_answer_from_earlier_valid_result", "input_hash_matches": None}
            else:
                captured = self.retained["first_two_mains"][self.main_index - 1]
                origin = {"kind": "retained_main_injected_under_changed_prompt",
                          "input_hash_matches": captured["messages_sha256"] == actual_hash}
        else:
            self.final_index += 1
            if self.final_index != 1:
                raise AssertionError("Only one finalization request may be sent")
            if "[Executor finalization]" not in messages[0]["content"]:
                raise AssertionError("Unexpected no-tools response request")
            if self.scenario == "final_still_calls_tool":
                body = deepcopy(self.retained["first_two_mains"][1]["response"])
                origin = {"kind": "synthetic_injection_of_tool_response_into_final_phase", "input_hash_matches": None}
            else:
                prediction = deepcopy(self.fixture["synthetic_terminal_source"]["prediction"])
                if self.scenario == "final_forged_quote":
                    prediction["citations"][0]["quote"] = "SYNTHETIC FORGED QUOTE NOT PRESENT IN ANY SOURCE."
                body = synthetic_envelope(kwargs["model"], prediction=prediction)
                origin = {"kind": "synthetic_terminal_answer", "input_hash_matches": None}
        if captured is not None:
            body = deepcopy(captured["response"])
            origin.update(source_path=captured["path"], source_sha256=captured["sha256"])
        self.origins.append(origin)
        result = sdk_object(body)
        result._request_id = captured["request_id"] if captured is not None else "synthetic-request"
        return result


def run_finish_replay(name, output_dir):
    if name not in SCENARIOS:
        raise ValueError(name)
    fixture = load_fixture()
    arm = "chunk_recall" if name in {"actual_recall_400_rejected", "synthetic_boolean_recall"} else "chunk"
    provider = FinishReplayProvider(name, arm, fixture)
    with blocked_network():
        _, sources, _ = load_dataset(ROOT / "data/web_reading_dev_v2")
        record = run_case(fixture["case"], sources, arm, output_dir, model="offline-finish-replay",
                          limits=EvalLimits(**fixture["limits"]), provider=provider,
                          tool_protocol="native", completion_control=True, citation_protocol="quotes_v1")
    return record, provider


def expected_result(name):
    return {"repeat_then_synthetic_final": (8, None),
            "final_still_calls_tool": (8, "invalid_model_response_envelope"),
            "final_forged_quote": (8, "final_answer_rejected"),
            "actual_recall_400_rejected": (7, "invalid_action"),
            "synthetic_boolean_recall": (8, None)}[name]


def action_events(record):
    return [json.loads(line) for line in Path(record["execution_audit"]["path"]).read_text(encoding="utf-8").splitlines()]


class FinishLiveRegressionTests(unittest.TestCase):
    def test_retained_original_records_responses_and_reader_inputs_are_unchanged(self):
        fixture = load_fixture()
        for case in fixture["cases"].values():
            for key in ("record", "first_page"):
                self.assertEqual(digest((ROOT / case[key + "_path"]).read_bytes()), case[key + "_sha256"])
            for captured in case["first_two_mains"] + case["first_visit_readers"]:
                path = ROOT / captured["path"]
                self.assertEqual(digest(path.read_bytes()), captured["sha256"])
                original = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(original["response"], captured["response"])
                self.assertEqual(digest(json.dumps(original["request"]["messages"], ensure_ascii=False, sort_keys=True).encode()),
                                 captured["messages_sha256"])
        source = fixture["synthetic_terminal_source"]
        self.assertEqual(digest((ROOT / source["record_path"]).read_bytes()), source["record_sha256"])

    def test_actual_repeated_goal_reuses_first_read_and_reserves_one_final_call(self):
        with TemporaryDirectory() as directory:
            record, provider = run_finish_replay("repeat_then_synthetic_final", Path(directory) / "case")
            events = action_events(record)
            self.assertEqual(len(list((Path(directory) / "case/runtime").glob("*/model_responses/*.json"))), 8)
        self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), (8, None))
        self.assertEqual(Counter(c["purpose"] for c in record["runtime"]["calls"]), {"main": 2, "visit": 5, "main_final": 1})
        self.assertEqual(len(record["page_result_paths"]), 1)
        self.assertEqual(len(record["tool_events"]), 1)
        self.assertEqual(len([o for o in provider.origins if o["kind"] == "retained_reader_exact_input"]), 5)
        self.assertTrue(any(e["phase"] == "read_reused" for e in events))
        self.assertTrue(any(e["phase"] == "finalization_started" and e["reason"] == "repeated_source_read" for e in events))
        self.assertNotIn("tools", provider.requests[-1])
        tool_result = json.loads(provider.requests[-1]["messages"][-1]["content"])
        self.assertEqual(tool_result["read_reuse"]["new_reader_calls_for_reused_urls"], 0)
        self.assertEqual(tool_result["read_reuse"]["fresh_urls"], [])
        self.assertTrue(tool_result["coverage"]["unread_chunks"])
        self.assertTrue(record["final_answer_validation"]["passed"])
        self.assertEqual(record["prediction"], load_fixture()["synthetic_terminal_source"]["prediction"])
        self.assertTrue(all(o["input_hash_matches"] is False for o in provider.origins if o["kind"].startswith("retained_main")))

    def test_final_phase_rejects_tool_or_forged_quote_without_further_requests(self):
        for name in ("final_still_calls_tool", "final_forged_quote"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                record, provider = run_finish_replay(name, Path(directory) / "case")
                self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), expected_result(name))
                self.assertEqual(len(record["tool_events"]), 1)
                self.assertEqual(provider.final_index, 1)
                self.assertEqual(provider.reader_index, 5)
                self.assertEqual(record["answer_origin"], "executor")

    def test_actual_recall_400_is_still_rejected_without_finalization_fallback(self):
        with TemporaryDirectory() as directory:
            record, provider = run_finish_replay("actual_recall_400_rejected", Path(directory) / "case")
            events = action_events(record)
        self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), (7, "invalid_action"))
        self.assertEqual(provider.final_index, 0)
        self.assertEqual(record["recall_call_count"], 0)
        self.assertEqual(record["execution_audit"]["detail"], "invalid_tool_arguments")
        self.assertFalse(any(e["phase"] == "finalization_started" for e in events))
        self.assertEqual(provider.origins[-1]["kind"], "retained_main_injected_under_changed_prompt")

    def test_synthetic_boolean_recall_uses_real_snapshot_without_new_reader_calls(self):
        with TemporaryDirectory() as directory:
            record, provider = run_finish_replay("synthetic_boolean_recall", Path(directory) / "case")
        self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), (8, None))
        self.assertEqual(record["recall_call_count"], 1)
        self.assertEqual(provider.reader_index, 5)
        self.assertEqual(provider.final_index, 0)
        self.assertTrue(record["final_answer_validation"]["passed"])
        returned = json.loads(provider.requests[-1]["messages"][-1]["content"])
        self.assertEqual((len(returned["context_before"]), len(returned["context_after"])), (200, 200))
        self.assertEqual(record["prediction"], load_fixture()["synthetic_terminal_source"]["prediction"])


if __name__ == "__main__":
    unittest.main()
