"""HTTP timeout/cancellation exercises the real endpoint and worker-thread boundary.

The worker models an already issued external request. Releasing that request
after HTTP timeout must not admit a second request. No network or .env is used.
"""
import asyncio
from contextlib import ExitStack
import importlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from offline_test_support import blocked_network

with blocked_network(), patch("dotenv.load_dotenv", return_value=False):
    app_module = importlib.import_module("app")
from run_context import RunStopped, bind_run


class AppRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_validated_json_answer_displays_answer_field_only(self):
        import json
        for abstain, answer, expected in ((False, "Paris", "Paris"), (True, "INSUFFICIENT_EVIDENCE", "unknown")):
            value = {"answer": json.dumps({"answer": answer, "abstain": abstain, "citations": []}),
                     "raw": {"answer_origin": "model", "final_answer_validation": {"passed": True}}}
            self.assertEqual(app_module._to_answer_text(value), expected)

    async def test_executor_terminal_envelope_is_not_displayed_as_model_answer(self):
        import json
        terminal = {"answer": "", "abstain": True, "citations": [],
                    "answer_origin": "executor", "status": "stopped", "stop_reason": "no_progress"}
        value = {"answer": "", "prediction": json.dumps(terminal), "raw": terminal}
        self.assertEqual(app_module._to_answer_text(value), "unknown")
        self.assertEqual(value["raw"]["stop_reason"], "no_progress")

    async def asyncSetUp(self):
        self.stack = ExitStack()
        directory = self.stack.enter_context(TemporaryDirectory())
        self.directory = Path(directory)
        self.stack.enter_context(patch.dict(os.environ, {"RUN_ARTIFACT_DIR": directory}))
        self.stack.enter_context(blocked_network())
        self.started = threading.Event()
        self.release = threading.Event()
        self.done = threading.Event()
        self.calls = []
        self.reason = None
        self.context = None

    async def asyncTearDown(self):
        self.release.set()
        if self.started.is_set():
            self.assertTrue(await asyncio.to_thread(self.done.wait, 2))
        self.stack.close()

    def worker(self, req, run_context=None):
        self.context = run_context
        def first():
            self.calls.append("already_issued")
            self.started.set()
            if not self.release.wait(2):
                raise AssertionError("Test never released the in-flight operation")
            return "received"
        try:
            with bind_run(run_context):
                run_context.external_call("fetch", first)
                run_context.external_call("main", lambda: self.calls.append("new_request"))
        except RunStopped as error:
            self.reason = error.reason
        finally:
            self.done.set()
        return {"answer": "unknown", "prediction": "", "termination": self.reason}

    @staticmethod
    def request(stream=False):
        return SimpleNamespace(headers={"accept": "text/event-stream" if stream else "application/json"})

    async def test_http_timeout_stops_next_request_after_inflight_returns(self):
        self.stack.enter_context(patch.object(app_module, "_run_once", side_effect=self.worker))
        self.stack.enter_context(patch.object(app_module, "REQUEST_TIMEOUT_SECONDS", 0.03))
        with self.assertRaises(app_module.HTTPException) as caught:
            await app_module.query(app_module.InvokeRequest(question="fixture"), self.request())
        self.assertEqual(caught.exception.status_code, 504)
        self.assertTrue(self.started.is_set())
        self.assertFalse(self.done.is_set(), "HTTP timeout does not kill an in-flight thread")
        self.release.set()
        self.assertTrue(await asyncio.to_thread(self.done.wait, 2))
        self.assertEqual(self.calls, ["already_issued"])
        self.assertEqual(self.reason, "deadline_exceeded")

    async def test_cancelled_http_task_stops_subsequent_external_request(self):
        self.stack.enter_context(patch.object(app_module, "_run_once", side_effect=self.worker))
        task = asyncio.create_task(app_module.query(app_module.InvokeRequest(question="fixture"), self.request()))
        self.assertTrue(await asyncio.to_thread(self.started.wait, 2))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.release.set()
        self.assertTrue(await asyncio.to_thread(self.done.wait, 2))
        self.assertEqual(self.calls, ["already_issued"])
        self.assertEqual(self.reason, "client_disconnected")

    async def test_closing_stream_signals_cancellation_to_worker(self):
        self.stack.enter_context(patch.object(app_module, "_run_once", side_effect=self.worker))
        response = await app_module.query(app_module.InvokeRequest(question="fixture"), self.request(stream=True))
        iterator = response.body_iterator
        await anext(iterator)
        self.assertTrue(await asyncio.to_thread(self.started.wait, 2))
        await iterator.aclose()
        self.release.set()
        self.assertTrue(await asyncio.to_thread(self.done.wait, 2))
        self.assertEqual(self.calls, ["already_issued"])
        self.assertEqual(self.reason, "client_disconnected")

    async def test_whitespace_question_returns_400_and_finishes_failed_run(self):
        import json
        with self.assertRaises(app_module.HTTPException) as caught:
            await app_module.query(app_module.InvokeRequest(question="   "), self.request())
        self.assertEqual(caught.exception.status_code, 400)
        receipts = list(self.directory.glob("*/run.json"))
        self.assertEqual(len(receipts), 1)
        receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["call_count"], 0)

    async def test_agent_initialization_error_finishes_failed_run(self):
        import json
        self.stack.enter_context(patch.object(app_module, "_build_agent", side_effect=RuntimeError("offline initialization fixture")))
        with self.assertRaises(app_module.HTTPException) as caught:
            await app_module.query(app_module.InvokeRequest(question="fixture"), self.request())
        self.assertEqual(caught.exception.status_code, 500)
        receipts = list(self.directory.glob("*/run.json"))
        self.assertEqual(len(receipts), 1)
        receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["call_count"], 0)


if __name__ == "__main__":
    unittest.main()
