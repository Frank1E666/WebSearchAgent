"""Synthetic native replies exercise the real Agent loop, Recall and verifier.

No response here is a captured provider response. HTTP and socket entry points
are blocked; fixtures write exact source text only into temporary directories.
"""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from offline_test_support import blocked_network
with blocked_network():
    import react_agent
    from action_protocol import ActionProtocolError
    from native_protocol import assistant_message, parse_native_action, tool_definitions, trim_native_history
    from run_context import Completion, RunContext, current_run
    from tool_recall import Recall


URL = "https://example.invalid/native-fixture"
FACT = "The synthetic sample has seven parts."


def reply(content=None, *, calls=None, finish="stop"):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return Completion(content or "", message=message, metadata={
        "finish_reason": finish, "id": "synthetic-response", "fixture_origin": "synthetic"})


def tool_reply(name="visit", args=None, call_id="call_1", **kwargs):
    if args is None:
        args = {"url": URL, "goal": "Find the number of parts"}
    return reply(calls=[{"id": call_id, "type": "function", "function": {
        "name": name, "arguments": json.dumps(args)}}], finish="tool_calls", **kwargs)


class StoredVisit:
    """A local source fixture, using the production evidence index."""
    def __init__(self):
        self.calls = []
        self.page = None

    def call(self, args):
        self.calls.append(deepcopy(args))
        context = current_run()
        source = context.directory / "source.txt"
        source.write_bytes(FACT.encode("utf-8"))
        self.page = {
            "url": URL, "status": "complete", "source_kind": "synthetic_offline_fixture",
            "snapshot_path": str(source), "snapshot_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "evidence": [{"quote": FACT, "start": 0, "end": len(FACT)}],
            "coverage": {"processed_chunks": [0], "checked_ranges": [[0, len(FACT)]]},
        }
        context.evidence_store.add_page(self.page)
        return json.dumps(self.page)

    def final(self, quote=None):
        citation = {"evidence_id": self.page["evidence"][0]["evidence_id"]}
        if quote is not None:
            citation["quote"] = quote  # Deliberate old-protocol injection, rejected in native mode.
        return reply(json.dumps({"answer": "seven", "abstain": False, "citations": [citation]}))


class NativeProtocolTests(unittest.TestCase):
    def test_native_prompts_request_ids_not_model_written_quotes(self):
        from prompt import NATIVE_SYSTEM_PROMPT
        from web_eval.harness import NATIVE_SYSTEM, NATIVE_QUOTE_SYSTEM
        for system in (NATIVE_SYSTEM_PROMPT, NATIVE_SYSTEM):
            with self.subTest(system=system[:30]):
                self.assertIn('"evidence_id"', system)
                self.assertNotIn('"quote":', system)
                self.assertNotIn('"source_id":', system)
        self.assertIn('"source_id":', NATIVE_QUOTE_SYSTEM)
        self.assertIn('"quote":', NATIVE_QUOTE_SYSTEM)

    def test_null_content_and_commentary_both_preserve_native_call(self):
        for content in (None, "I will read the source."):
            with self.subTest(content=content):
                response = tool_reply(content=content)
                action = parse_native_action(response, {"visit"}, set())
                self.assertEqual((action.kind, action.tool_name, action.call_id), ("tool", "visit", "call_1"))
                self.assertEqual(assistant_message(response), response.message)

    def test_finish_reason_must_match_complete_action(self):
        for finish in (None, "length", "content_filter", "stop"):
            with self.subTest(finish=finish):
                response = tool_reply()
                response.metadata["finish_reason"] = finish
                with self.assertRaisesRegex(ActionProtocolError, "tool_calls_finish_reason_mismatch"):
                    parse_native_action(response, {"visit"}, set())
        for finish in (None, "length", "content_filter", "tool_calls"):
            with self.subTest(no_call_finish=finish):
                with self.assertRaisesRegex(ActionProtocolError, "invalid_native_finish_reason"):
                    parse_native_action(reply("{}", finish=finish), {"visit"}, set())

    def test_no_xml_fallback(self):
        for text in ('<tool_call>{"name":"visit","arguments":{}}',
                     '<tool_call>{"name":"visit","arguments":{}}</tool_call>'):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ActionProtocolError, "text_protocol_not_allowed_in_native_mode"):
                    parse_native_action(reply(text), {"visit"}, set())

    def test_call_ids_and_single_call_are_required(self):
        for call_id, expected in (("", "invalid_native_tool_call"), ("call_1", "repeated_tool_call_id")):
            with self.subTest(call_id=call_id):
                with self.assertRaisesRegex(ActionProtocolError, expected):
                    parse_native_action(tool_reply(call_id=call_id), {"visit"}, {"call_1"})
        response = tool_reply()
        response.message["tool_calls"].append(deepcopy(response.message["tool_calls"][0]))
        with self.assertRaisesRegex(ActionProtocolError, "multiple_native_tool_calls"):
            parse_native_action(response, {"visit"}, set())

    def test_arguments_must_match_advertised_tool_contract(self):
        bad = [("visit", {"url": "file:///secret", "goal": "read"}),
               ("visit", {"url": URL, "goal": "read", "invented": 1}),
               ("search", {"query": "not an array"}),
               ("search", {"query": [""]}),
               ("recall", {"offset": True}), ("recall", {"limit": 51}),
               ("recall", {"context_chars": 5})]
        for name, args in bad:
            with self.subTest(name=name, args=args):
                with self.assertRaisesRegex(ActionProtocolError, "invalid_tool_arguments"):
                    parse_native_action(tool_reply(name, args), {name}, set())
        with self.assertRaisesRegex(ActionProtocolError, "tool_not_available"):
            parse_native_action(tool_reply(), {"recall"}, set())
        response = tool_reply()
        response.message["tool_calls"][0]["function"]["arguments"] = '{"url":"x","url":"y"}'
        with self.assertRaisesRegex(ActionProtocolError, "duplicate_tool_json_key"):
            parse_native_action(response, {"visit"}, set())

    def test_recall_schema_and_parser_agree_on_catalogue_and_evidence_limits(self):
        schema = tool_definitions(["recall"])[0]["function"]["parameters"]
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        cases = [({}, True), ({"offset": 2, "limit": 50}, True),
                 ({"evidence_id": "ev_fixture", "limit": 1200}, True),
                 ({"evidence_id": "ev_fixture", "limit": 2000, "include_context": True}, True),
                 ({"limit": 51}, False), ({"limit": 1200}, False),
                 ({"include_context": False}, False), ({"offset": True}, False),
                 ({"evidence_id": "", "limit": 1200}, False),
                 ({"evidence_id": "ev_fixture", "limit": 2001}, False),
                 ({"evidence_id": "ev_fixture", "include_context": 1}, False),
                 ({"evidence_id": "ev_fixture", "context_chars": 200}, False),
                 ({"evidence_id": "ev_fixture", "extra": "invalid"}, False)]
        for args, accepted in cases:
            with self.subTest(args=args):
                self.assertEqual(validator.is_valid(args), accepted)
                if accepted:
                    self.assertEqual(parse_native_action(tool_reply("recall", args), {"recall"}, set()).arguments, args)
                else:
                    with self.assertRaisesRegex(ActionProtocolError, "invalid_tool_arguments"):
                        parse_native_action(tool_reply("recall", args), {"recall"}, set())

    def test_history_rejects_orphan_and_mismatched_results(self):
        prefix = [{"role": "system", "content": "system"}, {"role": "user", "content": "question"}]
        request = assistant_message(tool_reply())
        with self.assertRaisesRegex(ActionProtocolError, "missing_tool_result"):
            trim_native_history(prefix + [request])
        with self.assertRaisesRegex(ActionProtocolError, "mismatched_tool_result"):
            trim_native_history(prefix + [request, {"role": "tool", "tool_call_id": "other", "content": "{}"}])


class NativeAgentCoreTests(unittest.TestCase):
    def run_agent(self, provider):
        """Return copied artifacts before the test's temporary directory closes."""
        with blocked_network(), TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(redirect_stdout(io.StringIO()))
            agent = object.__new__(react_agent.MultiTurnReactAgent)
            agent.system_message = "Synthetic offline native Agent"
            visit = StoredVisit()
            agent.function_map = {"visit": visit, "recall": Recall()}
            inputs = []

            def next_reply(messages, model):
                inputs.append(deepcopy(messages))
                return provider(len(inputs), visit)

            stack.enter_context(patch.object(agent, "call_native_server", side_effect=next_reply))
            stack.enter_context(patch.object(agent, "call_server", side_effect=AssertionError("Legacy fallback")))
            stack.enter_context(patch.object(agent, "decompose_question", return_value=""))
            stack.enter_context(patch.object(agent, "_decomposer_call", return_value="Synthetic unverified notes; recall original evidence."))
            context = RunContext(directory)
            result = agent._run({"item": {"question": "How many parts?"}, "rollout_id": 1},
                                "synthetic-offline-model", "Question: ", run_context=context)
            events = [json.loads(line) for line in (context.directory / "action_events.jsonl").read_text().splitlines()]
            return result, inputs, events, visit

    def test_visit_tool_pair_then_verified_final(self):
        result, inputs, events, visit = self.run_agent(lambda n, v: tool_reply() if n == 1 else v.final())
        self.assertEqual(result["status"], "finished")
        self.assertTrue(result["final_answer_validation"]["passed"])
        self.assertEqual(len(visit.calls), 1)
        self.assertEqual(inputs[1][-2]["tool_calls"][0]["id"], "call_1")
        self.assertEqual(inputs[1][-1]["role"], "tool")
        self.assertEqual(inputs[1][-1]["tool_call_id"], "call_1")
        self.assertEqual(json.loads(inputs[1][-1]["content"]), visit.page)
        self.assertEqual(next(e for e in events if e["phase"] == "started")["tool_call_id"], "call_1")
        selection = json.loads(result["model_answer_raw"])
        materialized = json.loads(result["prediction"])
        self.assertEqual(set(selection["citations"][0]), {"evidence_id"})
        self.assertEqual(materialized["citations"][0]["quote"], FACT)
        self.assertEqual(materialized["citations"][0]["start"], 0)
        self.assertEqual(materialized["citations"][0]["end"], len(FACT))
        self.assertEqual(result["final_answer_validation"]["model_answer"], selection)
        self.assertEqual(result["final_answer_validation"]["materialized_answer"], materialized)
        self.assertEqual(result["messages"][-1]["content"], result["model_answer_raw"])
        self.assertEqual(result["citation_protocol"], "evidence_ids_v1")

    def test_native_final_cannot_bypass_source_execution(self):
        result, _, _, visit = self.run_agent(lambda n, v: reply(json.dumps({
            "answer": "seven", "abstain": False, "citations": []})))
        self.assertEqual(result["stop_reason"], "final_answer_rejected")
        self.assertEqual(result["final_answer_validation"]["reason"], "answer_without_source_read")
        self.assertEqual(visit.calls, [])

    def test_original_final_text_keeps_outer_whitespace(self):
        def provider(turn, visit):
            if turn == 1:
                return tool_reply()
            text = visit.final().content
            return reply("\n  " + text + "\n")
        result, _, _, _ = self.run_agent(provider)
        self.assertEqual(result["status"], "finished")
        self.assertTrue(result["model_answer_raw"].startswith("\n  "))
        self.assertTrue(result["model_answer_raw"].endswith("\n"))
        self.assertEqual(result["model_answer_raw"], result["messages"][-1]["content"])

    def test_native_final_cannot_cite_text_not_returned(self):
        result, _, _, _ = self.run_agent(lambda n, v: tool_reply() if n == 1 else v.final("It has eight parts."))
        self.assertEqual(result["stop_reason"], "final_answer_rejected")
        self.assertEqual(result["final_answer_validation"]["reason"], "citation_schema")

    def test_repeated_id_never_executes_again(self):
        result, _, _, visit = self.run_agent(lambda n, v: tool_reply())
        self.assertEqual(result["execution_audit"]["detail"], "repeated_tool_call_id")
        self.assertEqual(len(visit.calls), 1)

    def test_invalid_native_replies_are_preserved_without_dispatch(self):
        responses = [reply('<tool_call>{"name":"visit","arguments":{}}'), tool_reply()]
        responses[1].metadata["finish_reason"] = "length"
        for response in responses:
            with self.subTest(response=response):
                result, _, events, visit = self.run_agent(lambda n, v: response)
                self.assertEqual(result["stop_reason"], "invalid_action")
                self.assertEqual(visit.calls, [])
                observed = next(e for e in events if e["phase"] == "response_received")
                self.assertEqual(observed["raw"], {"message": response.message, "metadata": response.metadata})

    def test_recall_after_compaction_keeps_pairs_and_exact_evidence(self):
        def provider(n, visit):
            if n == 1:
                return tool_reply()
            if n <= 7:
                args = {} if n % 2 == 0 else {"evidence_id": visit.page["evidence"][0]["evidence_id"]}
                return tool_reply("recall", args, call_id=f"call_{n}")
            return visit.final()

        result, inputs, _, visit = self.run_agent(provider)
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["execution_audit"]["completed_tool_calls"], 7)
        self.assertEqual(len(visit.calls), 1)
        after_trim = inputs[6]
        self.assertEqual(len(after_trim), 8)
        self.assertEqual(after_trim[2]["tool_calls"][0]["id"], "call_4")
        self.assertIn("Unverified Research Notes", after_trim[1]["content"])
        self.assertIn(visit.page["evidence"][0]["evidence_id"], after_trim[1]["content"])
        for messages in inputs:
            for index in range(2, len(messages), 2):
                self.assertEqual(messages[index]["role"], "assistant")
                self.assertEqual(messages[index + 1]["role"], "tool")
                self.assertEqual(messages[index]["tool_calls"][0]["id"], messages[index + 1]["tool_call_id"])
                json.loads(messages[index + 1]["content"])

    def test_native_transport_requests_one_call_and_never_retries(self):
        agent = object.__new__(react_agent.MultiTurnReactAgent)
        agent.function_map = {"visit": object(), "recall": object()}
        agent.llm_generate_cfg = {}
        with blocked_network(), patch.object(react_agent, "complete", return_value=tool_reply()) as call:
            agent.call_native_server([], "synthetic-model")
            args = call.call_args.kwargs
            self.assertEqual(args["tool_choice"], "auto")
            self.assertFalse(args["parallel_tool_calls"])
            self.assertTrue(args["return_completion"])
            self.assertFalse(args.get("stream", False))
            self.assertNotIn("stop", args)
            self.assertEqual([t["function"]["name"] for t in args["tools"]], ["visit", "recall"])
        with blocked_network(), patch.object(react_agent, "complete", side_effect=RuntimeError("synthetic failure")) as call:
            with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
                agent.call_native_server([], "synthetic-model")
            self.assertEqual(call.call_count, 1)

    def test_native_size_estimate_counts_null_tool_content_and_schema(self):
        agent = object.__new__(react_agent.MultiTurnReactAgent)
        agent.function_map = {"visit": object()}
        message = assistant_message(tool_reply())
        expected = len(json.dumps({"messages": [message], "tools": tool_definitions(agent.function_map)},
                                  ensure_ascii=False).encode("utf-8"))
        self.assertEqual(agent.count_tokens([message]), expected)
        self.assertGreater(expected, len(json.dumps([message])))


if __name__ == "__main__":
    unittest.main()
