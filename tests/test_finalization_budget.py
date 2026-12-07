"""Offline final-answer reservations and the real native execution path.

All provider completions below are synthetic; no model or network is contacted.
"""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
with blocked_network():
    import react_agent
    from run_context import (Completion, RunContext, RunStopped, ExplorationBudgetExhausted,
                             capture_external_calls, current_run)
    from page_reader import PageReader, ReadConfig
    from test_native_agent_core import StoredVisit, URL, FACT, tool_reply, reply


def completion(tokens=10):
    return Completion("synthetic", {"prompt_tokens": tokens, "completion_tokens": 0,
                                    "total_tokens": tokens})


class FinalReservationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def context(self, **kwargs):
        return RunContext(self.directory.name, **kwargs)

    def test_last_call_is_held_without_cancelling_and_final_is_once(self):
        context = self.context(max_calls=3, max_tokens_estimate=1000, timeout_seconds=100)
        context.reserve_finalization(200, 10)
        for _ in range(2):
            context.external_call("visit", completion, model="offline", input_estimate=20)
        with capture_external_calls() as captured:
            with self.assertRaises(ExplorationBudgetExhausted):
                context.external_call("scratchpad", lambda: self.fail("Must not dispatch"))
        self.assertEqual(captured, [])
        self.assertEqual(context.summary()["status"], "running")
        context.begin_finalization("exploration_budget_reserved")
        context.external_call("main_final", completion, model="offline", input_estimate=20)
        self.assertEqual(context.summary()["call_count"], 3)
        with self.assertRaisesRegex(RunStopped, "finalization_call_not_allowed"):
            context.external_call("main_final", lambda: self.fail("No second final request"))

    def test_token_reserve_and_actual_final_request_admission(self):
        context = self.context(max_calls=5, max_tokens_estimate=1000, timeout_seconds=100)
        context.reserve_finalization(200, 10)
        context.external_call("visit", lambda: completion(700), model="offline", input_estimate=700)
        with self.assertRaises(ExplorationBudgetExhausted):
            context.external_call("visit", lambda: self.fail("Held for final"), input_estimate=101)
        context.begin_finalization("token_reserve")
        with self.assertRaisesRegex(RunStopped, "finalization_budget_insufficient"):
            context.external_call("main_final", lambda: self.fail("Cannot exceed total"), input_estimate=301)
        self.assertEqual(context.summary()["call_count"], 1)

    def test_exploration_timeout_cannot_take_reserved_final_seconds(self):
        now = [0.0]
        context = self.context(max_calls=5, max_tokens_estimate=1000, timeout_seconds=100,
                               clock=lambda: now[0])
        context.reserve_finalization(200, 10)
        now[0] = 80
        self.assertEqual(context.remaining_seconds(120), 10)
        now[0] = 91
        with self.assertRaises(ExplorationBudgetExhausted) as stopped:
            context.external_call("visit", lambda: self.fail("No exploration in final time"))
        self.assertEqual(stopped.exception.dimension, "time")
        context.begin_finalization("time_reserve")
        self.assertEqual(context.remaining_seconds(120), 9)
        now[0] = 100
        with self.assertRaisesRegex(RunStopped, "deadline_exceeded"):
            context.external_call("main_final", lambda: self.fail("Deadline remains binding"))

    def test_cancellation_never_unlocks_final_call(self):
        for reason in ("cancelled", "invalid_action", "usage_accounting_requires_review",
                       "final_answer_rejected", "reader_protocol_error"):
            with self.subTest(reason=reason):
                context = self.context()
                context.reserve_finalization(200, 10)
                context.cancel(reason)
                with self.assertRaisesRegex(RunStopped, reason):
                    context.begin_finalization("must_not_override_cancel")
                self.assertEqual(context.summary()["call_count"], 0)

    def test_capture_tracks_only_its_own_admissions_and_settled_errors(self):
        context = self.context()
        with capture_external_calls() as first:
            context.external_call("visit", completion, model="offline")
        with capture_external_calls() as second:
            with self.assertRaisesRegex(RuntimeError, "offline failure"):
                context.external_call("visit", lambda: (_ for _ in ()).throw(RuntimeError("offline failure")),
                                      model="offline", input_estimate=20)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first[0]["request_id"], second[0]["request_id"])
        self.assertEqual(first[0]["status"], "finished")
        self.assertEqual(second[0]["status"], "usage_unknown")
        self.assertEqual(second[0]["error_type"], "RuntimeError")


class FinalizationFlowTests(unittest.TestCase):
    def run_agent(self, provider, *, visit=None, max_calls=12):
        with ExitStack() as stack:
            directory = stack.enter_context(TemporaryDirectory())
            stack.enter_context(blocked_network())
            stack.enter_context(redirect_stdout(io.StringIO()))
            agent = object.__new__(react_agent.MultiTurnReactAgent)
            agent.system_message = "Synthetic offline final answer fixture"
            agent.final_output_tokens = 64
            agent.final_tokens_estimate = 500
            visit = visit or StoredVisit()
            agent.function_map = {"visit": visit}
            inputs = []
            def native(messages, model, *, final=False):
                inputs.append({"messages": deepcopy(messages), "final": final})
                value = provider(len(inputs), visit, final)
                value = Completion(value.content, {"prompt_tokens": 10, "completion_tokens": 10,
                                                    "total_tokens": 20}, value.message, value.metadata)
                return current_run().external_call("main_final" if final else "main", lambda: value,
                                                   model="synthetic-offline", input_estimate=100,
                                                   output_reservation=64)
            stack.enter_context(patch.object(agent, "call_native_server", side_effect=native))
            stack.enter_context(patch.object(agent, "decompose_question", return_value=""))
            stack.enter_context(patch.object(agent, "_init_tool"))
            stack.enter_context(patch.object(agent, "count_tokens", return_value=0))
            stack.enter_context(patch.object(agent, "update_scratchpad", side_effect=AssertionError("No summary required")))
            context = RunContext(directory, max_calls=max_calls, max_tokens_estimate=100000,
                                 timeout_seconds=100)
            result = agent._run({"item": {"question": "How many parts?"}, "rollout_id": 1},
                                "synthetic-offline", "Question: ", run_context=context)
            events = [json.loads(line) for line in (context.directory / "action_events.jsonl").read_text(encoding="utf-8").splitlines()]
            return result, inputs, events, visit

    def test_repeat_visit_reuses_actual_result_then_one_grounded_final(self):
        def provider(turn, visit, final):
            if final:
                return visit.final()
            return tool_reply(args={"url": URL, "goal": "new unrelated example" if turn == 2 else "number of parts"},
                              call_id=f"call_{turn}")
        result, inputs, events, visit = self.run_agent(provider)
        self.assertEqual(len(visit.calls), 1)
        self.assertEqual([x["final"] for x in inputs], [False, False, True])
        self.assertTrue(result["final_answer_validation"]["passed"])
        self.assertEqual(result["runtime"]["call_count"], 3)
        self.assertEqual(result["runtime"]["finalization_reason"], "repeated_source_read")
        self.assertEqual(sum(e["phase"] == "read_reused" for e in events), 1)
        self.assertIn("Evidence checkpoint", inputs[1]["messages"][0]["content"])
        self.assertIn("No tools are available", inputs[2]["messages"][0]["content"])

    def test_final_phase_still_rejects_fabricated_quote(self):
        result, inputs, _, _ = self.run_agent(lambda turn, visit, final: visit.final("Invented unsupported quote")
                                             if final else tool_reply(call_id=f"call_{turn}"))
        self.assertEqual(result["stop_reason"], "final_answer_rejected")
        self.assertEqual(len(inputs), 3)

    def test_final_phase_rejects_another_tool_without_dispatch(self):
        result, inputs, _, visit = self.run_agent(lambda turn, visit, final: tool_reply(call_id=f"call_{turn}"))
        self.assertEqual(result["stop_reason"], "invalid_action")
        self.assertEqual(len(inputs), 3)
        self.assertEqual(len(visit.calls), 1)

    def test_invalid_response_never_creates_finalization_request(self):
        bad = tool_reply()
        bad.metadata["finish_reason"] = "length"
        result, inputs, _, visit = self.run_agent(lambda *args: bad)
        self.assertEqual(result["stop_reason"], "invalid_action")
        self.assertEqual(len(inputs), 1)
        self.assertEqual(visit.calls, [])

    def test_partial_reader_returns_evidence_before_using_reserved_final_call(self):
        class ReadingVisit(StoredVisit):
            def call(self, args):
                self.calls.append(deepcopy(args))
                context = current_run()
                def generate(messages):
                    text = json.loads(messages[1]["content"])["webpage_content"]
                    raw = json.dumps({"evidence": [{"quote": FACT}] if FACT in text else [],
                                      "summary": "Synthetic fixture source only."})
                    return context.external_call("visit", lambda: Completion(raw, {
                        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
                        model="synthetic-offline", input_estimate=500, output_reservation=64)
                reader = PageReader(len, generate, context.directory / "pages", ReadConfig(
                    max_input_units=1100, max_output_tokens=64, max_calls=8,
                    max_total_input_units=10000, overlap_chars=0))
                self.page = reader.read(URL, "Find number of parts", FACT + "\n" + "padding words. " * 600)
                return json.dumps({k: v for k, v in self.page.items() if k not in {"requests", "chunks"}})
        visit = ReadingVisit()
        result, inputs, events, visit = self.run_agent(
            lambda turn, v, final: v.final() if final else tool_reply(), visit=visit, max_calls=4)
        self.assertEqual(result["status"], "finished")
        self.assertTrue(result["final_answer_validation"]["passed"])
        self.assertEqual([c["purpose"] for c in result["runtime"]["calls"]],
                         ["main", "visit", "visit", "main_final"])
        self.assertEqual([x["final"] for x in inputs], [False, True])
        tool_result = json.loads(inputs[-1]["messages"][-1]["content"])
        self.assertEqual(tool_result["status"], "partial")
        self.assertEqual(tool_result["stop_reason"], "finalization_reserved")
        self.assertTrue(tool_result["coverage"]["unread_chunks"])
        self.assertTrue(any(e["phase"] == "returned" for e in events))
        self.assertEqual(result["runtime"]["usage_unknown_count"], 0)

    def test_pre_cancelled_context_has_structured_stop_and_no_requests(self):
        with TemporaryDirectory() as directory, blocked_network(), redirect_stdout(io.StringIO()):
            agent = object.__new__(react_agent.MultiTurnReactAgent)
            agent.function_map = {"visit": StoredVisit()}
            context = RunContext(directory)
            context.cancel("cancelled")
            with patch.object(agent, "_init_tool"), patch.object(agent, "call_native_server") as model:
                result = agent._run({"item": {"question": "How many parts?"}, "rollout_id": 1},
                                    "synthetic-offline", "Question: ", run_context=context)
            model.assert_not_called()
            self.assertEqual(result["stop_reason"], "cancelled")
            self.assertEqual(result["runtime"]["call_count"], 0)

    def test_final_transport_has_no_tools_and_has_its_own_ledger_purpose(self):
        agent = object.__new__(react_agent.MultiTurnReactAgent)
        agent.llm_generate_cfg = {}
        agent.function_map = {"visit": object()}
        with blocked_network(), patch.object(react_agent, "complete", return_value=reply("{}")) as call:
            agent.call_native_server([], "synthetic-offline", final=True)
        self.assertEqual(call.call_args.kwargs["purpose"], "main_final")
        self.assertIsNone(call.call_args.kwargs["tools"])
        self.assertIsNone(call.call_args.kwargs["tool_choice"])


if __name__ == "__main__":
    unittest.main()
