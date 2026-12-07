"""Actual Agent loop and SDK adapter, with deterministic offline provider replies."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from offline_test_support import blocked_network
with blocked_network():
    import react_agent
    from model_requests import complete
    from run_context import RunContext, RunStopped, bind_run, current_run
    from openai import APIConnectionError
    import httpx


def response(text, usage=True):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=2, completion_tokens=3, total_tokens=5)
              if usage else None,
    )


class Provider:
    """SDK-shaped fake: no network, retries or production credentials recorded."""
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []
        self.retry_settings = []
        self.close_count = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        self.retry_settings.append(kwargs["max_retries"])
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close_count += 1

    def create(self, **kwargs):
        self.requests.append(kwargs)
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply() if callable(reply) else reply


class Stream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        return iter(self.chunks)

    def close(self):
        self.closed = True


class AgentRuntimeLimitTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(blocked_network())
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.dict(os.environ, {
            "ENABLE_THINKING": "false", "MAIN_MAX_OUTPUT_TOKENS": "32",
            "AUX_MAX_OUTPUT_TOKENS": "32",
        }))
        self.agent = object.__new__(react_agent.MultiTurnReactAgent)
        self.agent.tool_protocol = "legacy"  # Archived XML protocol fixtures.
        self.agent.system_message = "Offline fixture"
        self.agent.function_map = {}
        self.agent.llm_generate_cfg = {"temperature": 0}
        self.task = {"item": {"question": "How many?", "answer": ""}, "rollout_id": 1}

    def run_agent(self, provider, context):
        with patch.object(react_agent, "OpenAI", provider):
            return self.agent._run(self.task, "offline", "Question: ", run_context=context)

    def assert_executor_stop(self, result, reason):
        terminal = json.loads(result["prediction"])
        self.assertEqual(terminal, {
            "answer": "", "abstain": True, "citations": [],
            "answer_origin": "executor", "status": "stopped", "stop_reason": reason,
        })
        self.assertEqual(result["answer_origin"], "executor")
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["stop_reason"], reason)

    def test_planner_and_main_share_global_call_limit_with_explicit_terminal_reason(self):
        provider = Provider([response('[{"step":1,"task":"Find fact"}]')])
        context = RunContext(self.root, max_calls=1)
        result = self.run_agent(provider, context)
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(provider.retry_settings, [0])
        self.assertEqual(result["termination"], "call_budget_exhausted")
        self.assertEqual(result["runtime"]["stop_reason"], "call_budget_exhausted")
        self.assertEqual(result["runtime"]["status"], "stopped")
        self.assertEqual(result["runtime"]["calls"][0]["purpose"], "planner")
        self.assert_executor_stop(result, "call_budget_exhausted")
        self.assertIsNone(current_run())

    def test_late_final_reply_is_saved_but_never_labelled_finished(self):
        now = [0.0]
        context = RunContext(self.root, timeout_seconds=1, clock=lambda: now[0])
        def late_reply():
            now[0] = 2.0
            return response("<answer>42</answer>")
        provider = Provider([response('[{"step":1,"task":"Find fact"}]'), late_reply])
        result = self.run_agent(provider, context)
        self.assertEqual(result["termination"], "deadline_exceeded")
        self.assertEqual(result["runtime"]["status"], "stopped")
        self.assertEqual(result["runtime"]["stop_reason"], "deadline_exceeded")
        self.assertTrue(any("<answer>42</answer>" in m["content"] for m in result["messages"]))
        self.assertEqual(result["runtime"]["accounted_tokens"], 10)
        self.assertEqual(len(provider.requests), 2)
        saved = json.loads((context.directory / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["termination"], "deadline_exceeded")
        self.assert_executor_stop(saved, "deadline_exceeded")

    def test_turn_exhaustion_keeps_last_reply_and_does_not_invent_answer(self):
        provider = Provider([response('<tool_call>{"name":"recall","arguments":{}}</tool_call>')])
        self.agent.function_map = {"recall": SimpleNamespace(call=lambda args: '{"status":"ok","evidence":[]}')}
        context = RunContext(self.root)
        with patch.object(self.agent, "decompose_question", return_value=""), \
             patch.object(self.agent, "count_tokens", return_value=10), \
             patch.object(react_agent, "MAX_LLM_CALL_PER_RUN", 1):
            result = self.run_agent(provider, context)
        self.assert_executor_stop(result, "model_turn_budget_exhausted")
        self.assertTrue(result["messages"][-1]["content"].startswith('<tool_response>'))
        self.assertEqual(len(provider.requests), 1)

    def test_context_overflow_stops_without_paying_for_a_guess(self):
        provider = Provider([response('<tool_call>{"name":"recall","arguments":{}}</tool_call>')])
        self.agent.function_map = {"recall": SimpleNamespace(call=lambda args: '{"status":"ok","evidence":[]}')}
        context = RunContext(self.root)
        with patch.object(self.agent, "decompose_question", return_value=""), \
             patch.object(self.agent, "count_tokens", return_value=101), \
             patch.object(react_agent, "MAX_TOKEN_LENGTH", 100):
            result = self.run_agent(provider, context)
        self.assert_executor_stop(result, "context_budget_exhausted")
        self.assertEqual(len(provider.requests), 1)
        self.assertTrue(result["messages"][-1]["content"].startswith('<tool_response>'))

    def test_real_model_answer_keeps_its_original_shape_and_origin(self):
        provider = Provider([response("<verify>Shape fixture only.</verify><answer>42</answer>")])
        context = RunContext(self.root)
        # This unit checks termination/origin preservation. Citation validation
        # is exercised separately with real structured source fixtures.
        with patch.object(self.agent, "decompose_question", return_value=""), \
             patch.object(self.agent, "_validate_final_answer", return_value={"passed": True, "status": "fixture_only"}):
            result = self.run_agent(provider, context)
        self.assertEqual(result["prediction"], "42")
        self.assertEqual(result["answer_origin"], "model")
        self.assertEqual(result["status"], "finished")
        self.assertIsNone(result["stop_reason"])

    def test_token_reservation_stop_is_not_a_model_abstention(self):
        provider = Provider([])
        result = self.run_agent(provider, RunContext(self.root, max_tokens_estimate=1))
        self.assert_executor_stop(result, "token_budget_exhausted")
        self.assertEqual(provider.requests, [])

    def test_recall_remains_usable_without_counting_as_repeated_visit(self):
        provider = Provider([
            response('<tool_call>{"name":"recall","arguments":{}}</tool_call>'),
            response('<tool_call>{"name":"recall","arguments":{"offset":20}}</tool_call>'),
            response('<tool_call>{"name":"recall","arguments":{"evidence_id":"e1"}}</tool_call>'),
            response('<verify>Source checked.</verify><answer>42</answer>'),
        ])
        self.agent.function_map = {"recall": SimpleNamespace(call=lambda args: '{"evidence":[]}')}
        context = RunContext(self.root)
        with patch.object(self.agent, "decompose_question", return_value=""), \
             patch.object(self.agent, "count_tokens", return_value=10), \
             patch.object(self.agent, "update_scratchpad", return_value=""), \
             patch.object(self.agent, "_validate_final_answer", return_value={"passed": True, "status": "fixture_only"}):
            result = self.run_agent(provider, context)
        self.assertEqual(result["prediction"], "42")
        self.assertEqual(result["status"], "finished")
        self.assertEqual(len(provider.requests), 4)
        self.assertFalse((context.directory / "visit_progress.jsonl").exists())

    def test_unverified_answer_at_turn_limit_is_not_accepted(self):
        provider = Provider([
            response('<tool_call>{"name":"recall","arguments":{}}</tool_call>'),
            response('<answer>42</answer>'),
        ])
        self.agent.function_map = {"recall": SimpleNamespace(call=lambda args: '{"evidence":[]}')}
        with patch.object(self.agent, "decompose_question", return_value=""), \
             patch.object(self.agent, "count_tokens", return_value=10), \
             patch.object(react_agent, "MAX_LLM_CALL_PER_RUN", 2):
            result = self.run_agent(provider, RunContext(self.root))
        self.assert_executor_stop(result, "invalid_action")
        self.assertIn('<answer>42</answer>', result["messages"][-1]["content"])
        self.assertEqual(len(provider.requests), 2)

    def test_failed_sdk_attempt_is_counted_and_retry_cannot_bypass_global_limit(self):
        error = APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
        provider = Provider([response('[{"step":1,"task":"Find fact"}]'), error])
        context = RunContext(self.root, max_calls=2)
        result = self.run_agent(provider, context)
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(provider.retry_settings, [0, 0])
        self.assertEqual(result["termination"], "call_budget_exhausted")
        self.assertEqual(result["runtime"]["usage_unknown_count"], 1)
        failed = result["runtime"]["calls"][1]
        self.assertEqual(failed["purpose"], "main")
        self.assertEqual(failed["accounted_tokens"], failed["reserved_estimate"])

    def test_unknown_tool_is_rejected_before_dispatch(self):
        raw = '<tool_call>{"name":"not_registered","arguments":{}}</tool_call>'
        provider = Provider([response(raw)])
        context = RunContext(self.root)
        with patch.object(self.agent, "decompose_question", return_value=""), \
             patch.object(self.agent, "_call_tool") as dispatch:
            result = self.run_agent(provider, context)
        dispatch.assert_not_called()
        self.assert_executor_stop(result, "invalid_action")
        self.assertEqual(result["execution_audit"]["detail"], "tool_not_available")
        self.assertEqual(result["messages"][-1]["content"], raw)
        events = [json.loads(line) for line in (context.directory / "action_events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[-1]["phase"], "rejected")
        self.assertFalse(any(e["phase"] == "started" for e in events))

    def test_nonstream_missing_usage_keeps_reservation(self):
        provider = Provider([response("answer", usage=False)])
        context = RunContext(self.root)
        with bind_run(context):
            answer = complete([{"role": "user", "content": "hi"}], "offline",
                              purpose="main", client_factory=provider, max_output_tokens=10)
        self.assertEqual(answer, "answer")
        call = context.summary()["calls"][0]
        self.assertEqual(call["status"], "usage_unknown")
        self.assertEqual(call["accounted_tokens"], 44)
        self.assertEqual(provider.requests[0]["max_tokens"], 10)

    def test_stream_collects_final_usage_and_closes_response(self):
        stream = Stream([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                content="reply", reasoning_content=None))], usage=None),
            SimpleNamespace(choices=[], usage=SimpleNamespace(
                prompt_tokens=3, completion_tokens=4, total_tokens=7)),
        ])
        provider = Provider([stream])
        context = RunContext(self.root)
        with bind_run(context):
            text = complete([{"role": "user", "content": "hi"}], "offline",
                            purpose="main", client_factory=provider, stream=True)
        self.assertEqual(text, "reply")
        self.assertTrue(stream.closed)
        self.assertEqual(context.summary()["accounted_tokens"], 7)
        self.assertEqual(provider.requests[0]["stream_options"], {"include_usage": True})

    def test_stream_missing_final_usage_is_not_zero_cost(self):
        stream = Stream([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
            content="reply", reasoning_content=None))], usage=None)])
        provider = Provider([stream])
        context = RunContext(self.root)
        with bind_run(context):
            complete([{"role": "user", "content": "hi"}], "offline", purpose="main",
                     client_factory=provider, stream=True, max_output_tokens=10)
        self.assertTrue(stream.closed)
        self.assertEqual(context.summary()["usage_unknown_count"], 1)
        self.assertEqual(context.summary()["accounted_tokens"], 44)

    def test_exception_does_not_leak_task_context_into_next_request(self):
        context = RunContext(self.root)
        with patch.object(self.agent, "decompose_question", side_effect=ValueError("fixture")):
            with self.assertRaisesRegex(ValueError, "fixture"):
                self.agent._run(self.task, "offline", "Question: ", run_context=context)
        self.assertEqual(context.summary()["status"], "failed")
        self.assertIsNone(current_run())


if __name__ == "__main__":
    unittest.main()
