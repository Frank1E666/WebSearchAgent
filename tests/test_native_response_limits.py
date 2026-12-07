"""Native non-tool responses must finish normally; fixtures never reach a network."""
from contextlib import ExitStack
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
from test_model_response_records import Provider, response
from run_context import RunContext, RunStopped, bind_run
with blocked_network():
    from web_eval.harness import EvaluationAgent, EvalLimits


CONTENT = '{"evidence":[{"quote":"Alpha"}],"summary":"Alpha"}'


class NativeResponseLimitTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(blocked_network())
        self.stack.enter_context(patch.dict("os.environ", {"DASHSCOPE_API_KEY": "offline-no-key"}))
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.context = RunContext(self.directory / "runtime", max_tokens_estimate=100000)
        self.stack.enter_context(bind_run(self.context))

    def agent(self, reply, protocol="native"):
        provider = Provider(reply)
        return EvaluationAgent({}, "chunk", "offline", EvalLimits(), provider,
                               self.directory / "trace.jsonl", tool_protocol=protocol), provider

    def check_rejected(self, reply, *, purpose="visit"):
        agent, provider = self.agent(reply)
        received = agent._complete([{"role": "user", "content": "Extract Alpha"}], purpose,
                                   100, return_completion=True)
        self.assertEqual(received.content, reply.choices[0].message.content or "")
        self.assertEqual(self.context.summary()["stop_reason"], "invalid_model_response_envelope")
        archive = json.loads(Path(received.metadata["response_path"]).read_text(encoding="utf-8"))
        self.assertEqual(archive["response"]["choices"][0]["message"]["content"], reply.choices[0].message.content)
        self.assertEqual(archive["metadata"]["finish_reason"], getattr(reply.choices[0], "finish_reason", None))
        anomaly = json.loads((self.context.directory / "model_response_anomaly.json").read_text(encoding="utf-8"))
        self.assertEqual(anomaly["response_metadata"]["response_path"], received.metadata["response_path"])
        with self.assertRaises(RunStopped):
            agent._complete([{"role": "user", "content": "Must not be called"}], purpose, 100)
        self.assertEqual(len(provider.requests), 1)

    def test_valid_reader_json_with_length_finish_stops_before_next_call(self):
        self.check_rejected(response(CONTENT, finish_reason="length"))

    def test_scratchpad_length_finish_stops(self):
        self.check_rejected(response("Useful but truncated scratchpad text", finish_reason="length"),
                            purpose="scratchpad")

    def test_missing_finish_reason_is_not_invented(self):
        old = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            role="assistant", content=CONTENT))], usage=SimpleNamespace(
                prompt_tokens=8, completion_tokens=2, total_tokens=10))
        self.check_rejected(old)

    def test_non_tool_response_cannot_return_tool_calls(self):
        calls = [{"id": "unexpected", "type": "function", "function": {
            "name": "visit", "arguments": "{}"}}]
        self.check_rejected(response(None, tool_calls=calls, finish_reason="tool_calls"))

    def test_refusal_cannot_be_accepted_as_extracted_evidence(self):
        reply = response(CONTENT)
        reply.choices[0].message.refusal = "refused"
        self.check_rejected(reply)

    def test_stop_finish_accepts_reader_response(self):
        agent, provider = self.agent(response(CONTENT))
        received = agent._complete([{"role": "user", "content": "Extract Alpha"}], "visit", 100,
                                   return_completion=True)
        self.assertEqual(received.content, CONTENT)
        self.assertIsNone(self.context.summary()["stop_reason"])
        self.assertEqual(len(provider.requests), 1)

    def test_explicit_legacy_replay_keeps_missing_metadata_unknown(self):
        old = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=CONTENT))],
                              usage=SimpleNamespace(prompt_tokens=8, completion_tokens=2, total_tokens=10))
        agent, _ = self.agent(old, protocol="legacy")
        received = agent._complete([{"role": "user", "content": "Extract Alpha"}], "visit", 100,
                                   return_completion=True)
        self.assertIsNone(received.metadata["finish_reason"])
        self.assertIsNone(self.context.summary()["stop_reason"])


if __name__ == "__main__":
    unittest.main()
