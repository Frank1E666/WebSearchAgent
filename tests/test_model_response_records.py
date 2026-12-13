"""Decoded response evidence and native transport, with all networking blocked."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from openai import APIStatusError
from openai.types.chat import ChatCompletion

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from offline_test_support import blocked_network
from model_errors import ProviderError
from model_requests import ModelResponseProtocolError, complete
from run_context import Completion, RunContext, RunStopped, bind_run


SECRET = "private-fixture-only-DO-NOT-LOG"
TOOLS = [{"type": "function", "function": {"name": "visit", "description": "Read a page",
          "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}}]


def response(content="answer", *, tool_calls=None, finish_reason="stop", extra_choice=False):
    choices = [{"index": 0, "finish_reason": finish_reason, "message": {
        "role": "assistant", "content": content, "tool_calls": tool_calls}}]
    if extra_choice:
        choices.append({"index": 1, "finish_reason": "length", "message": {"role": "assistant", "content": "other"}})
    result = ChatCompletion(id="completion-fixture", created=123, model="returned-model-snapshot",
                            object="chat.completion", choices=choices,
                            usage={"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
                            vendor_field={"trace": "retained"})
    result._request_id = "provider-request-fixture"
    return result


class Provider:
    def __init__(self, value=None, error=None):
        self.value = value or response()
        self.error = error
        self.requests = []
        self.clients = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        self.clients.append(kwargs)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if self.error:
            raise self.error
        return self.value


class Stream:
    def __init__(self, chunks, error=None):
        self.chunks, self.error, self.closed = chunks, error, False
        self._request_id = "stream-request-fixture"

    def __iter__(self):
        yield from self.chunks
        if self.error:
            raise self.error

    def close(self):
        self.closed = True


def chunk(content=None, *, reasoning=None, finish=None, usage=None, tool_calls=None):
    return SimpleNamespace(id="stream-id", model="stream-model", usage=usage,
        choices=[SimpleNamespace(index=0, finish_reason=finish,
                    delta=SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=tool_calls))])


class ModelResponseRecordTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(blocked_network())
        self.stack.enter_context(patch.dict(os.environ, {"DASHSCOPE_API_KEY": SECRET}))
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.context = RunContext(self.directory, max_tokens_estimate=100000, max_calls=20)
        self.stack.enter_context(bind_run(self.context))

    def call(self, provider, **kwargs):
        return complete([{"role": "user", "content": "question"}], "requested-model",
                        purpose="main", client_factory=provider, return_completion=True, **kwargs)

    def saved(self):
        path = Path(self.context.summary()["calls"][-1]["response_path"])
        return json.loads(path.read_text(encoding="utf-8"))

    def test_non_stream_full_sdk_body_and_metadata_are_retained(self):
        reply = self.call(Provider(response(extra_choice=True)))
        self.assertEqual(reply.content, "answer")
        self.assertEqual(reply.message["role"], "assistant")
        self.assertEqual(reply.metadata["id"], "completion-fixture")
        self.assertEqual(reply.metadata["response_model"], "returned-model-snapshot")
        self.assertEqual(reply.metadata["request_id"], "provider-request-fixture")
        self.assertEqual(reply.metadata["finish_reason"], "stop")
        saved = self.saved()
        self.assertEqual(saved["kind"], "sdk_decoded_response_not_http_bytes")
        self.assertEqual(saved["response"]["choices"][1]["finish_reason"], "length")
        self.assertEqual(saved["response"]["vendor_field"], {"trace": "retained"})
        self.assertEqual(saved["response"]["usage"]["total_tokens"], 10)
        self.assertEqual(saved["request"]["model"], "requested-model")
        self.assertNotIn(SECRET, json.dumps(saved))
        self.assertNotIn("api_key", saved["request"])

    def test_native_request_and_null_content_survive_transport(self):
        tool_calls = [{"id": "call-visit", "type": "function", "function": {
            "name": "visit", "arguments": '{"url":"https://example.invalid"}'}}]
        provider = Provider(response(None, tool_calls=tool_calls, finish_reason="tool_calls"))
        reply = self.call(provider, tools=TOOLS, tool_choice="auto", parallel_tool_calls=False)
        self.assertEqual(reply.content, "")
        self.assertIsNone(reply.message["content"])
        self.assertEqual(reply.message["tool_calls"], tool_calls)
        self.assertEqual(reply.metadata["finish_reason"], "tool_calls")
        self.assertEqual(provider.requests[0]["tools"], TOOLS)
        self.assertEqual(provider.requests[0]["tool_choice"], "auto")
        self.assertIs(provider.requests[0]["parallel_tool_calls"], False)
        self.assertIsNone(self.saved()["response"]["choices"][0]["message"]["content"])

    def test_structured_message_and_tool_schema_are_reserved(self):
        messages = [{"role": "assistant", "content": None, "tool_calls": [
            {"id": "call-long", "type": "function", "function": {"name": "visit", "arguments": "x" * 500}}]},
            {"role": "tool", "tool_call_id": "call-long", "content": "page"}]
        provider = Provider()
        complete(messages, "requested-model", purpose="main", client_factory=provider,
                 tools=TOOLS, tool_choice="auto", parallel_tool_calls=False)
        payload = {"messages": messages, "tools": TOOLS, "tool_choice": "auto", "parallel_tool_calls": False}
        expected = len(json.dumps(payload, ensure_ascii=False).encode()) + 32 * len(messages)
        self.assertEqual(self.context.summary()["calls"][-1]["input_estimate"], expected)
        self.assertGreater(expected, 500)
        self.assertEqual(self.saved()["request"]["messages"], messages)

    def test_schema_can_exhaust_budget_before_sdk_is_constructed(self):
        provider = Provider()
        context = RunContext(self.directory / "small", max_tokens_estimate=200)
        with bind_run(context), self.assertRaises(RunStopped):
            self.call(provider, max_output_tokens=1, tools=TOOLS)
        self.assertEqual(provider.requests, [])
        self.assertEqual(provider.clients, [])
        self.assertEqual(context.summary()["call_count"], 0)

    def test_legacy_text_estimate_and_string_api_are_unchanged(self):
        messages = [{"role": "user", "content": "你好"}]
        value = complete(messages, "requested-model", purpose="visit", client_factory=Provider())
        self.assertEqual(value, "answer")
        self.assertEqual(self.context.summary()["calls"][-1]["input_estimate"], len("你好".encode()) + 32)
        self.assertEqual(Completion("old", {"total_tokens": 1}).message, None)

    def test_missing_historical_metadata_stays_unknown(self):
        old = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="old raw"))], usage=None)
        reply = self.call(Provider(old))
        self.assertIsNone(reply.metadata["finish_reason"])
        self.assertIsNone(reply.metadata["id"])
        self.assertIsNone(reply.metadata["response_model"])
        self.assertIsNone(reply.metadata["request_id"])
        self.assertEqual(self.saved()["response"]["choices"][0]["message"]["content"], "old raw")

    def test_missing_choices_preserves_response_and_has_explicit_protocol_error(self):
        for choices in ([], None):
            with self.subTest(choices=choices):
                malformed = SimpleNamespace(id="bad-response", choices=choices, usage=None)
                with self.assertRaisesRegex(ModelResponseProtocolError, "missing_response_choices"):
                    self.call(Provider(malformed))
                self.assertEqual(self.saved()["response"]["choices"], choices)
                self.assertEqual(self.saved()["status"], "failed")
                self.assertEqual(self.saved()["error"]["type"], "ModelResponseProtocolError")
                self.assertEqual(self.context.summary()["calls"][-1]["outcome"], "failed")

    def test_missing_message_preserves_response_and_has_explicit_protocol_error(self):
        malformed = SimpleNamespace(choices=[SimpleNamespace(index=0, message=None)], usage=None)
        with self.assertRaisesRegex(ModelResponseProtocolError, "missing_response_message"):
            self.call(Provider(malformed))
        self.assertIsNone(self.saved()["response"]["choices"][0]["message"])
        self.assertEqual(self.saved()["error"]["type"], "ModelResponseProtocolError")

    def test_api_error_has_safe_record_and_ledger_reference(self):
        response_error = httpx.Response(401, request=httpx.Request("POST", "https://example.invalid",
            headers={"Authorization": SECRET}), headers={"x-request-id": "failed-request"})
        error = APIStatusError(SECRET, response=response_error, body={"key": SECRET})
        with self.assertRaises(APIStatusError):
            self.call(Provider(error=error))
        saved = self.saved()
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["error"], {"type": "APIStatusError", "status_code": 401, "request_id": "failed-request"})
        self.assertNotIn(SECRET, json.dumps(saved))
        self.assertIsNone(saved["response"])
        self.assertEqual(self.context.summary()["calls"][-1]["status"], "usage_unknown")

    def test_consumed_unbuffered_error_never_masks_the_provider_code(self):
        raw = httpx.Response(400, stream=httpx.ByteStream(b"discarded"),
                             request=httpx.Request("POST", "https://example.invalid"))
        list(raw.iter_raw())
        error = ProviderError(APIStatusError(SECRET, response=raw, body={"code": "Arrearage"}))
        self.assertEqual((error.category, error.details["code"], error.details["request_id"]),
                         ("billing", "Arrearage", None))
        self.assertNotIn(SECRET, str(error))

    def test_sdk_unwrapped_error_still_preserves_sibling_request_id(self):
        raw = httpx.Response(400, json={"request_id": "synthetic-sibling-01",
                                       "error": {"code": "Arrearage", "message": SECRET}},
                             request=httpx.Request("POST", "https://example.invalid"))
        error = ProviderError(APIStatusError(SECRET, response=raw, body=raw.json()["error"]))
        with self.assertRaises(ProviderError):
            self.call(Provider(error=error))
        saved = self.saved()
        self.assertEqual(saved["error"]["request_id"], "synthetic-sibling-01")
        self.assertEqual(self.context.summary()["calls"][0]["provider_request_id"], "synthetic-sibling-01")
        self.assertNotIn(SECRET, json.dumps(saved))

    def test_stream_retains_chunks_finish_and_uncut_received_text(self):
        usage = SimpleNamespace(prompt_tokens=8, completion_tokens=2, total_tokens=10)
        stream = Stream([chunk(reasoning="reason"), chunk("answer<stop>tail"),
                         chunk(finish="stop"), SimpleNamespace(choices=[], usage=usage)])
        reply = self.call(Provider(stream), stream=True, stop=["<stop>"])
        self.assertEqual(reply.content, "<think>reason</think>\nanswer")
        self.assertEqual(reply.message["content"], "answer<stop>tail")
        self.assertEqual(reply.metadata["finish_reason"], "stop")
        self.assertEqual(reply.metadata["request_id"], "stream-request-fixture")
        self.assertEqual(len(self.saved()["chunks"]), 4)
        self.assertTrue(stream.closed)

    def test_stream_failure_preserves_received_chunks_without_error_body(self):
        stream = Stream([chunk("paid partial")], RuntimeError(SECRET))
        with self.assertRaises(RuntimeError):
            self.call(Provider(stream), stream=True)
        saved = self.saved()
        self.assertEqual(saved["chunks"][0]["choices"][0]["delta"]["content"], "paid partial")
        self.assertEqual(saved["status"], "failed")
        self.assertIsNone(saved["metadata"]["finish_reason"])
        self.assertNotIn(SECRET, json.dumps(saved))
        self.assertTrue(stream.closed)

    def test_native_stream_is_explicitly_unsupported_before_request(self):
        provider = Provider()
        with self.assertRaisesRegex(ValueError, "native_tool_calls_require_non_streaming"):
            self.call(provider, stream=True, tools=TOOLS)
        self.assertEqual(provider.requests, [])
        self.assertEqual(self.context.summary()["call_count"], 0)

    def test_unexpected_stream_tool_delta_is_retained_and_rejected(self):
        call = SimpleNamespace(index=0, id="partial-call", type="function",
                               function=SimpleNamespace(name="visit", arguments="{"))
        stream = Stream([chunk(tool_calls=[call])])
        with self.assertRaisesRegex(ValueError, "native_tool_calls_require_non_streaming"):
            self.call(Provider(stream), stream=True)
        saved = self.saved()
        self.assertEqual(saved["chunks"][0]["choices"][0]["delta"]["tool_calls"][0]["id"], "partial-call")
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
