"""Archived text is real; every native SDK envelope here is explicitly synthetic.

This is an offline executor/transport regression, not evidence that a provider
would produce native tool calls for the same prompt. Captured token usage is
replay data and is not new consumption or a billing measurement.
"""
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
    from web_eval.harness import run_case
    from run_context import Completion

FIXTURE_PATH = ROOT / "tests/fixtures/native1207/retained_replies.json"
SCENARIOS = (
    "rwr1207_prefix_legacy", "rwr1207_prefix_native_unknown",
    "actrun1207_chunk_recall_legacy", "actrun1207_chunk_recall_native_unknown",
    "rwr1207_prefix_native_stop", "actrun1207_chunk_recall_native_stop",
    "native_valid_read", "native_final_without_read", "native_fake_quote_after_read",
    "native_bad_arguments", "native_finish_mismatch",
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def synthetic_call(payload, *, call_id="synthetic_call_1", finish_reason="tool_calls", usage=None):
    return {"content": None, "tool_calls": [{"id": call_id, "type": "function", "function": {
        "name": payload["name"], "arguments": json.dumps(payload["arguments"], ensure_ascii=False)}}],
        "finish_reason": finish_reason, "usage": usage or {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}


def synthetic_final(prediction, usage):
    return {"content": json.dumps(prediction, ensure_ascii=False), "tool_calls": [],
            "finish_reason": "stop", "usage": usage}


def sdk_object(value):
    if isinstance(value, dict):
        result = SimpleNamespace(**{k: sdk_object(v) for k, v in value.items()})
        result.model_dump = lambda **kwargs: deepcopy(value)
        return result
    if isinstance(value, list):
        return [sdk_object(v) for v in value]
    return value


class NativeReplayProvider:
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
            captured = next(self.reader_replies)
            actual = digest(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode())
            if actual != captured["messages_sha256"]:
                raise AssertionError("Reader replay no longer matches the exact retained request")
            reply = {"content": captured["raw"], "tool_calls": [], "finish_reason": "stop",
                     "usage": captured["provider_usage"]}
        elif messages[0]["content"].startswith("Preserve evidence_id"):
            raise AssertionError("These retained-reply scenarios do not use Scratchpad")
        else:
            reply = next(self.main_replies)
        envelope = {"id": "synthetic_native_replay_" + str(len(self.requests)),
                    "object": "chat.completion", "created": 0, "model": kwargs["model"],
                    "choices": [{"index": 0, "finish_reason": reply["finish_reason"], "message": {
                        "role": "assistant", "content": reply["content"], "tool_calls": reply["tool_calls"]}}],
                    "usage": reply["usage"]}
        result = sdk_object(envelope)
        result._request_id = "synthetic_request_" + str(len(self.requests))
        return result


def run_native_replay(name, output_dir):
    fixture = load_fixture()
    positive = fixture["positive"]
    protocol, readers, arm = "native", [], "chunk"
    first = synthetic_call(positive["tool_payload"], usage=positive["main_usage"][0])
    final = synthetic_final(positive["final_prediction"], positive["main_usage"][1])
    failure = next((row for row in fixture["failures"] if name.startswith(row["name"])), None)
    if failure:
        protocol = "legacy" if name.endswith("_legacy") else "native"
        arm = "prefix" if failure["name"] == "rwr1207_prefix" else "chunk_recall"
        # Unknown finish reason stays None. The separate *_native_stop scenario
        # is a declared counterfactual, not recovered metadata.
        reason = "stop" if name.endswith("_native_stop") else None
        mains = [{"content": failure["raw"], "tool_calls": [],
                  "finish_reason": reason, "usage": failure["provider_usage"]}]
    elif name == "native_valid_read":
        mains, readers = [first, final], positive["reader_replies"]
    elif name == "native_final_without_read":
        mains = [final]
    elif name == "native_fake_quote_after_read":
        bad = deepcopy(positive["final_prediction"])
        old = json.loads((ROOT / fixture["failures"][0]["record_path"]).read_text(encoding="utf-8"))
        bad["citations"] = old["prediction"]["citations"]
        mains, readers = [first, synthetic_final(bad, positive["main_usage"][1])], positive["reader_replies"]
    elif name == "native_bad_arguments":
        first["tool_calls"][0]["function"]["arguments"] = '{"url":'
        mains = [first]
    elif name == "native_finish_mismatch":
        first["finish_reason"] = "stop"
        mains = [first]
    else:
        raise ValueError(name)
    provider = NativeReplayProvider(mains, readers)
    with blocked_network():
        _, sources, _ = load_dataset(ROOT / "data/web_reading_dev_v2")
        record = run_case(fixture["case"], sources, arm, output_dir,
                          model="offline-native-replay", provider=provider, tool_protocol=protocol,
                          citation_protocol="quotes_v1")
    return record, provider


def expected_result(name):
    if name == "native_valid_read":
        return 7, None
    if name == "native_fake_quote_after_read":
        return 7, "final_answer_rejected"
    if name == "native_final_without_read":
        return 1, "final_answer_rejected"
    return 1, "invalid_action"


class NativeLiveRegressionTests(unittest.TestCase):
    def test_two_failure_fixtures_match_original_bytes_and_do_not_invent_metadata(self):
        fixture = load_fixture()
        self.assertEqual(len(fixture["failures"]), 2)
        for source in fixture["failures"]:
            with self.subTest(source=source["name"]):
                path = ROOT / source["record_path"]
                self.assertEqual(digest(path.read_bytes()), source["record_sha256"])
                original = json.loads(path.read_text(encoding="utf-8"))
                raw = next(m["content"] for m in original["raw_result"]["messages"] if m["role"] == "assistant")
                self.assertEqual(raw, source["raw"])
                self.assertEqual(digest(raw.encode()), source["raw_sha256"])
                self.assertIsNone(source["original_finish_reason"])
                self.assertIsNone(source["original_tool_calls"])
                self.assertNotIn("</tool_call>", raw)
        source = fixture["positive"]
        for key in ("record", "reader_page"):
            self.assertEqual(digest((ROOT / source[key + "_path"]).read_bytes()), source[key + "_sha256"])
        page = json.loads((ROOT / source["reader_page_path"]).read_text(encoding="utf-8"))
        self.assertEqual([q["raw"] for q in page["requests"]], [q["raw"] for q in source["reader_replies"]])

    def test_both_archived_missing_tags_remain_rejected_without_dispatch_in_both_modes(self):
        for name in SCENARIOS[:6]:
            with self.subTest(name=name), TemporaryDirectory() as directory:
                record, provider = run_native_replay(name, Path(directory) / "case")
                self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), expected_result(name))
                self.assertEqual(record["tool_events"], [])
                self.assertEqual(record["page_result_paths"], [])
                self.assertEqual(record["answer_origin"], "executor")
                original = next(f for f in load_fixture()["failures"] if name.startswith(f["name"]))
                self.assertEqual(record["raw_result"]["messages"][-1]["content"], original["raw"])

    def test_synthetic_native_envelopes_can_represent_both_archived_argument_objects(self):
        with blocked_network():
            from native_protocol import parse_native_action
        for source in load_fixture()["failures"]:
            with self.subTest(source=source["name"]):
                payload = source["parsed_payload_for_synthetic_fixture_only"]
                envelope = synthetic_call(payload)
                reply = Completion("", source["provider_usage"],
                                   message={"role": "assistant", "content": None, "tool_calls": envelope["tool_calls"]},
                                   metadata={"finish_reason": "tool_calls"})
                action = parse_native_action(reply, {"visit"}, set())
                self.assertEqual(action.tool_name, payload["name"])
                self.assertEqual(action.arguments, payload["arguments"])
                self.assertEqual(action.call_id, "synthetic_call_1")

    def test_native_reading_positive_control_keeps_tool_pair_and_real_citations(self):
        with TemporaryDirectory() as directory:
            record, provider = run_native_replay("native_valid_read", Path(directory) / "case")
            response_files = list((Path(directory) / "case/runtime").glob("*/model_responses/*.json"))
            self.assertEqual(len(response_files), 7)
        self.assertEqual(record["prediction"], load_fixture()["positive"]["final_prediction"])
        self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), (7, None))
        self.assertEqual(record["answer_origin"], "model")
        self.assertTrue(record["final_answer_validation"]["passed"])
        self.assertEqual(len(record["final_answer_validation"]["citations"]), 2)
        self.assertEqual(len(record["tool_events"]), 1)
        first, last = provider.requests[0], provider.requests[-1]
        self.assertIn("tools", first)
        self.assertFalse(first["parallel_tool_calls"])
        messages = last["messages"]
        call = next(m for m in messages if m.get("tool_calls"))
        reply = next(m for m in messages if m["role"] == "tool")
        self.assertEqual(reply["tool_call_id"], call["tool_calls"][0]["id"])
        self.assertIsNone(call["content"])
        self.assertTrue(json.loads(reply["content"])["evidence"])

    def test_native_transport_does_not_bypass_argument_finish_or_evidence_guards(self):
        for name in SCENARIOS[7:]:
            with self.subTest(name=name), TemporaryDirectory() as directory:
                record, provider = run_native_replay(name, Path(directory) / "case")
                self.assertEqual((len(provider.requests), record["runtime"]["stop_reason"]), expected_result(name))
                self.assertEqual(record["answer_origin"], "executor")
                if name == "native_final_without_read":
                    self.assertEqual(record["final_answer_validation"]["reason"], "answer_without_source_read")
                elif name == "native_fake_quote_after_read":
                    self.assertEqual(record["final_answer_validation"]["reason"], "quote_not_in_returned_evidence")
                else:
                    self.assertEqual(record["tool_events"], [])


if __name__ == "__main__":
    unittest.main()
