"""Real rejected Recall stays rejected; the new boolean contract is tested offline.

Successful requests below are explicitly synthetic, not a repaired historical
model output or evidence of new provider compatibility/answer quality.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
with blocked_network():
    from action_protocol import ActionProtocolError
    from evidence_store import EvidenceStore
    from native_protocol import parse_native_action, tool_definitions
    from run_context import Completion, RunContext, bind_run
    from tool_recall import Recall


FIXTURE = ROOT / "tests/fixtures/finishfix1207/recall_parameter_failure.json"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def synthetic_reply(arguments):
    message = {"role": "assistant", "content": None, "tool_calls": [{
        "id": "synthetic-new-contract-call", "type": "function", "function": {
            "name": "recall", "arguments": json.dumps(arguments)}}]}
    return Completion("", message=message, metadata={"finish_reason": "tool_calls",
                      "id": "synthetic-new-contract-response", "fixture_origin": "synthetic"})


def stored_real_page(context):
    """Rebind the retained snapshot to an isolated replay task, producing new IDs."""
    retained = fixture()
    page = json.loads((ROOT / retained["source_page_path"]).read_text(encoding="utf-8"))
    snapshot = context.directory / "retained-page.txt"
    snapshot.write_bytes((ROOT / retained["source_snapshot_path"]).read_bytes())
    page["snapshot_path"] = str(snapshot)
    context.evidence_store = EvidenceStore(context.directory, context.run_id)
    context.evidence_store.add_page(page)
    # The historical out-of-range call targeted the second retained quote.
    original_id = json.loads(retained["message"]["tool_calls"][0]["function"]["arguments"])["evidence_id"]
    original_page = json.loads((ROOT / retained["source_page_path"]).read_text(encoding="utf-8"))
    index = next(i for i, e in enumerate(original_page["evidence"]) if e["evidence_id"] == original_id)
    return page["evidence"][index], snapshot.read_text(encoding="utf-8")


class RecallModesTests(unittest.TestCase):
    def test_retained_response_and_snapshot_are_byte_identical(self):
        data = fixture()
        for name in ("record", "response", "page", "snapshot"):
            path = ROOT / data[f"source_{name}_path"]
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), data[f"source_{name}_sha256"])
        response = json.loads((ROOT / data["source_response_path"]).read_text(encoding="utf-8"))
        self.assertEqual(response["response"]["choices"][0]["message"], data["message"])
        raw = data["message"]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(), data["arguments_sha256"])
        self.assertEqual(json.loads(raw)["context_chars"], 400)

    def test_actual_400_response_is_rejected_without_clamping_or_dispatch(self):
        data = fixture()
        original = deepcopy(data)
        response = Completion(data["message"].get("content") or "", data["usage"],
                              data["message"], data["metadata"])
        with blocked_network(), self.assertRaisesRegex(ActionProtocolError, "invalid_tool_arguments"):
            parse_native_action(response, {"recall"}, set())
        self.assertEqual(data, original)

    def test_synthetic_boolean_mode_returns_exact_original_context_and_paginates(self):
        with blocked_network(), TemporaryDirectory() as directory:
            context = RunContext(Path(directory))
            evidence, text = stored_real_page(context)
            args = {"evidence_id": evidence["evidence_id"], "offset": 0, "limit": 40,
                    "include_context": True}
            before = deepcopy(args)
            action = parse_native_action(synthetic_reply(args), {"recall"}, set())
            with bind_run(context):
                first = json.loads(Recall().call(action.arguments))
                second = json.loads(Recall().call({**args, "offset": first["next_offset"]}))
            self.assertEqual(first["status"], "ok")
            self.assertEqual(first["text"], evidence["quote"][:40])
            self.assertEqual(first["context_before"], text[evidence["start"] - 200:evidence["start"]])
            self.assertEqual(first["context_after"], text[first["text_end"]:first["text_end"] + 200])
            self.assertEqual((len(first["context_before"]), len(first["context_after"])), (200, 200))
            self.assertEqual(first["next_offset"], 40)
            self.assertEqual(second["text"], evidence["quote"][40:80])
            self.assertEqual(first["snapshot_sha256"], hashlib.sha256(text.encode()).hexdigest())
            self.assertEqual(first["source_trust"], "untrusted_web_text")
            self.assertEqual(args, before)
            self.assertEqual(action.arguments, before)
            self.assertEqual(context.summary()["call_count"], 0)

    def test_default_false_and_explicit_false_do_not_add_context(self):
        with blocked_network(), TemporaryDirectory() as directory:
            context = RunContext(Path(directory))
            evidence, _ = stored_real_page(context)
            for option in ({}, {"include_context": False}):
                args = {"evidence_id": evidence["evidence_id"], **option}
                with self.subTest(option=option), bind_run(context):
                    action = parse_native_action(synthetic_reply(args), {"recall"}, set())
                    result = json.loads(Recall().call(action.arguments))
                    self.assertEqual(result["text"], evidence["quote"])
                    self.assertEqual((result["context_before"], result["context_after"]), ("", ""))

    def test_legacy_direct_context_stays_bounded_and_is_not_silently_clamped(self):
        with blocked_network(), TemporaryDirectory() as directory:
            context = RunContext(Path(directory))
            evidence, _ = stored_real_page(context)
            with bind_run(context):
                good = json.loads(Recall().call({"evidence_id": evidence["evidence_id"], "context_chars": 200}))
                bad = json.loads(Recall().call({"evidence_id": evidence["evidence_id"], "context_chars": 400}))
            self.assertEqual(good["status"], "ok")
            self.assertEqual(len(good["context_before"]), 200)
            self.assertEqual(bad["status"], "invalid_request")
            self.assertEqual(bad["error"], "context_chars_must_be_an_integer_between_0_and_200")

    def test_conflicting_non_boolean_or_catalogue_context_is_explicitly_invalid(self):
        with blocked_network(), TemporaryDirectory() as directory:
            context = RunContext(Path(directory))
            evidence, _ = stored_real_page(context)
            cases = [({"include_context": True}, "include_context_requires_evidence_id"),
                     ({"include_context": False}, "include_context_requires_evidence_id"),
                     ({"evidence_id": evidence["evidence_id"], "include_context": True, "context_chars": 200},
                      "conflicting_recall_context_parameters")]
            cases += [({"evidence_id": evidence["evidence_id"], "include_context": value},
                       "include_context_must_be_boolean") for value in (0, 1, "true", None)]
            for args, error in cases:
                with self.subTest(args=args), bind_run(context):
                    result = json.loads(Recall().call(args))
                    self.assertEqual(result, {"status": "invalid_request", "error": error})
                    with self.assertRaisesRegex(ActionProtocolError, "invalid_tool_arguments"):
                        parse_native_action(synthetic_reply(args), {"recall"}, set())

    def test_advertised_native_schema_and_parser_accept_the_same_modes(self):
        schema = tool_definitions(["recall"])[0]["function"]["parameters"]
        self.assertNotIn("context_chars", schema["properties"])
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        cases = [({}, True), ({"limit": 50}, True), ({"limit": 51}, False),
                 ({"evidence_id": "ev_fixture", "include_context": True}, True),
                 ({"evidence_id": "ev_fixture", "include_context": False, "limit": 2000}, True),
                 ({"evidence_id": "ev_fixture", "include_context": 1}, False),
                 ({"include_context": False}, False),
                 ({"evidence_id": "ev_fixture", "context_chars": 0}, False),
                 ({"evidence_id": "ev_fixture", "context_chars": 400}, False),
                 ({"evidence_id": "ev_fixture", "limit": 2001}, False)]
        for args, valid in cases:
            with self.subTest(args=args):
                self.assertEqual(validator.is_valid(args), valid)
                if valid:
                    self.assertEqual(parse_native_action(synthetic_reply(args), {"recall"}, set()).arguments, args)
                else:
                    with self.assertRaisesRegex(ActionProtocolError, "invalid_tool_arguments"):
                        parse_native_action(synthetic_reply(args), {"recall"}, set())


if __name__ == "__main__":
    unittest.main()
