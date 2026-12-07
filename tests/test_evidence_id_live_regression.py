"""Network-blocked replay of the real sixth-citation whitespace failure.

Captured Reader replies require exactly matching inputs. The successful ID
selection is a synthetic test input, never a newly observed model success.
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
    from run_context import current_run
    from web_eval.data import load_dataset
    from web_eval.harness import EvalLimits, run_case


FIXTURE_PATH = ROOT / "tests/fixtures/evidenceid1207/failure.json"
SCENARIOS = ("captured_quote_rejected", "captured_quote_rejected_by_id_schema",
             "synthetic_id_materialization", "synthetic_unknown_id",
             "synthetic_cross_run_id", "synthetic_unreturned_id",
             "synthetic_snapshot_changed")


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


class EvidenceIdReplayProvider:
    def __init__(self, scenario, fixture):
        self.scenario, self.fixture = scenario, fixture
        self.readers = [r for r in fixture["retained"] if r["purpose"] == "visit"]
        self.mains = [r for r in fixture["retained"] if r["purpose"] == "main"]
        self.requests, self.origins = [], []
        self.reader_index = self.main_index = 0
        self.synthetic_selection = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        assert kwargs["max_retries"] == 0
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def _id_answer(self, messages):
        # Coordinate mapping is deliberate synthetic test construction. It is
        # not a runtime repair of model output or an automatic text matcher.
        payload = json.loads(messages[-1]["content"])
        entries = {(e["start"], e["end"]): e for e in payload["evidence"]}
        prediction = json.loads(self.mains[-1]["response"]["choices"][0]["message"]["content"])
        prediction["citations"] = [{"evidence_id": entries[(s["start"], s["end"])]["evidence_id"]}
                                   for s in self.fixture["synthetic_selection"]["spans"]]
        if self.scenario == "synthetic_unknown_id":
            prediction["citations"][0]["evidence_id"] = "ev_not_registered_in_any_task"
        elif self.scenario == "synthetic_cross_run_id":
            prediction["citations"][0]["evidence_id"] = self.fixture["synthetic_selection"]["spans"][0]["evidence_id"]
        elif self.scenario == "synthetic_unreturned_id":
            page = deepcopy(payload)
            text = Path(page["snapshot_path"]).read_text(encoding="utf-8")
            page["evidence"] = [{"start": 0, "end": 5, "quote": text[:5]}]
            current_run().evidence_store.add_page(page)
            prediction["citations"][0]["evidence_id"] = page["evidence"][0]["evidence_id"]
            # Registered, but never exposed by a completed tool response.
            assert prediction["citations"][0]["evidence_id"] not in current_run().action_state.returned_evidence_ids
        elif self.scenario == "synthetic_snapshot_changed":
            path = Path(payload["snapshot_path"])
            path.write_bytes(path.read_bytes() + b"\nSYNTHETIC TEST TAMPERING\n")
        self.synthetic_selection = deepcopy(prediction)
        return prediction

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        messages = kwargs["messages"]
        messages_hash = digest(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode())
        captured = None
        if messages[0]["content"].startswith("Extract evidence relevant"):
            captured = self.readers[self.reader_index]
            self.reader_index += 1
            if captured["messages_sha256"] != messages_hash:
                raise AssertionError("Captured Reader reply requires exact original input")
            origin = {"kind": "captured_reader_exact_input", "input_hash_matches": True}
        else:
            self.main_index += 1
            if self.main_index > 2:
                raise AssertionError("No retry or third Main request is allowed in this replay")
            if self.main_index == 1 or self.scenario.startswith("captured_quote"):
                captured = self.mains[self.main_index - 1]
                origin = {"kind": "captured_main_injected_under_changed_prompt",
                          "input_hash_matches": captured["messages_sha256"] == messages_hash}
            else:
                prediction = self._id_answer(messages)
                body = {
                    "id": "synthetic-id-selection", "model": kwargs["model"],
                    "object": "chat.completion", "synthetic_fixture": True,
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {
                        "role": "assistant", "content": json.dumps(prediction, ensure_ascii=False),
                        "tool_calls": None}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
                }
                origin = {"kind": "synthetic_ID_selection_not_observed_model_behavior",
                          "input_hash_matches": None}
        if captured is not None:
            body = deepcopy(captured["response"])
            origin.update(source_path=captured["path"], source_sha256=captured["sha256"])
        self.origins.append(origin)
        result = sdk_object(body)
        result._request_id = captured["request_id"] if captured else "synthetic-id-selection"
        return result


def run_evidence_id_replay(name, output_dir):
    if name not in SCENARIOS:
        raise ValueError(name)
    fixture = load_fixture()
    provider = EvidenceIdReplayProvider(name, fixture)
    protocol = "quotes_v1" if name == "captured_quote_rejected" else "evidence_ids_v1"
    with blocked_network():
        _, sources, _ = load_dataset(ROOT / "data/web_reading_dev_v2")
        record = run_case(fixture["case"], sources, "chunk", output_dir,
                          model="offline-evidence-id-replay", limits=EvalLimits(**fixture["limits"]),
                          provider=provider, tool_protocol="native", citation_protocol=protocol)
    return record, provider


def expected_reason(name):
    return {"captured_quote_rejected": "quote_not_in_returned_evidence",
            "captured_quote_rejected_by_id_schema": "citation_schema",
            "synthetic_id_materialization": None,
            "synthetic_unknown_id": "unknown_evidence_in_this_run",
            "synthetic_cross_run_id": "unknown_evidence_in_this_run",
            "synthetic_unreturned_id": "evidence_not_returned",
            "synthetic_snapshot_changed": "snapshot_changed"}[name]


def replay_checks(name, record, provider):
    expected = expected_reason(name)
    validation = record["final_answer_validation"]
    checks = {"seven_scripted_calls_only": len(provider.requests) == 7,
              "five_exact_reader_inputs": provider.reader_index == 5,
              "two_main_calls_only": provider.main_index == 2,
              "expected_validation_reason": validation.get("reason") == expected,
              "expected_status": record["execution_status"] == ("finished" if expected is None else "stopped")}
    if expected is None:
        text = (FIXTURE_PATH.parent / provider.fixture["snapshot"]["path"]).read_text(encoding="utf-8")
        spans = provider.fixture["synthetic_selection"]["spans"]
        prediction = record["prediction"]
        checks.update(
            six_quotes_materialized=len(prediction["citations"]) == 6,
            exact_registered_spans=[(c["start"], c["end"]) for c in prediction["citations"]]
                                   == [(s["start"], s["end"]) for s in spans],
            exact_snapshot_quotes=all(c["quote"] == text[c["start"]:c["end"]] for c in prediction["citations"]),
            model_ID_selection_preserved=validation["model_answer"] == provider.synthetic_selection,
            materialized_answer_recorded=validation["materialized_answer"] == prediction,
            no_synthetic_semantic_repair=prediction["answer"] == json.loads(
                provider.mains[-1]["response"]["choices"][0]["message"]["content"])["answer"],
        )
    else:
        checks["executor_stop_not_model_success"] = record["answer_origin"] == "executor"
    return checks


class EvidenceIdLiveRegressionTests(unittest.TestCase):
    def test_captured_source_records_and_snapshot_are_byte_identical(self):
        fixture = load_fixture()
        for name, expected in fixture["original_source_files"].items():
            with self.subTest(path=name):
                self.assertEqual(digest((ROOT / name).read_bytes()), expected)
        self.assertEqual(digest((FIXTURE_PATH.parent / fixture["snapshot"]["path"]).read_bytes()),
                         fixture["snapshot"]["sha256"])
        for capture in fixture["retained"]:
            original = json.loads((ROOT / capture["path"]).read_text(encoding="utf-8"))
            self.assertEqual(original["response"], capture["response"])
            self.assertEqual(digest(json.dumps(original["request"]["messages"],
                                               ensure_ascii=False, sort_keys=True).encode()),
                             capture["messages_sha256"])

    def test_original_extra_space_remains_present_and_exact_failure_is_not_repaired(self):
        fixture = load_fixture()
        raw = json.loads(fixture["retained"][-1]["response"]["choices"][0]["message"]["content"])
        text = (FIXTURE_PATH.parent / fixture["snapshot"]["path"]).read_text(encoding="utf-8")
        bad_quote = raw["citations"][5]["quote"]
        self.assertIn("finally\n block.", bad_quote)
        self.assertNotIn(bad_quote, text)
        sixth = fixture["synthetic_selection"]["spans"][5]
        self.assertIn("finally\nblock.", text[sixth["start"]:sixth["end"]])

    def test_captured_quote_is_rejected_under_explicit_old_contract(self):
        self.check_replay("captured_quote_rejected")

    def test_native_ID_contract_does_not_fallback_to_old_quote_contract(self):
        self.check_replay("captured_quote_rejected_by_id_schema")

    def test_synthetic_ID_final_uses_exact_snapshot_and_preserves_raw_choice(self):
        self.check_replay("synthetic_id_materialization")

    def test_unknown_and_cross_run_IDs_stop_without_more_calls(self):
        for name in ("synthetic_unknown_id", "synthetic_cross_run_id"):
            with self.subTest(name=name):
                self.check_replay(name)

    def test_registered_but_not_returned_ID_is_rejected(self):
        self.check_replay("synthetic_unreturned_id")

    def test_changed_snapshot_is_rejected(self):
        self.check_replay("synthetic_snapshot_changed")

    def check_replay(self, name):
        with TemporaryDirectory() as directory:
            record, provider = run_evidence_id_replay(name, Path(directory) / "case")
            checks = replay_checks(name, record, provider)
            self.assertTrue(all(checks.values()), checks)
            self.assertEqual(len(list((Path(directory) / "case/runtime").glob("*/model_responses/*.json"))), 7)


if __name__ == "__main__":
    unittest.main()
