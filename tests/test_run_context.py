"""CPU-only task budget, cancellation and interrupted-call accounting tests."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_context import Completion, RunContext, RunStopped, bind_run, current_run


class RunContextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def run_context(self, **kwargs):
        return RunContext(self.root, **kwargs)

    def test_all_purposes_share_budget_and_provider_usage_is_reconciled(self):
        run = self.run_context(max_tokens_estimate=100, max_calls=4)
        replies = []
        for purpose in ("planner", "checker", "main", "visit"):
            replies.append(run.external_call(purpose, lambda: Completion("ok", {
                "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
                model="offline", input_estimate=50, output_reservation=5))
        self.assertEqual(len(replies), 4)
        self.assertEqual(run.summary()["accounted_tokens"], 60)
        run.check()  # Last paid response remains usable after its admission.
        with self.assertRaisesRegex(RunStopped, "call_budget_exhausted"):
            run.external_call("scratchpad", lambda: self.fail("Must not execute"))
        self.assertEqual(run.summary()["call_count"], 4)

    def test_unknown_usage_retains_full_reservation_on_success_and_error(self):
        run = self.run_context(max_tokens_estimate=100)
        run.external_call("main", lambda: Completion("reply"), model="offline",
                          input_estimate=30, output_reservation=20)
        def failed():
            raise TimeoutError("secret header must not be recorded")
        with self.assertRaises(TimeoutError):
            run.external_call("visit", failed, model="offline",
                              input_estimate=30, output_reservation=20)
        with self.assertRaisesRegex(RunStopped, "token_budget_exhausted"):
            run.external_call("retry", lambda: self.fail("Must not execute"),
                              model="offline", input_estimate=1)
        saved = (run.directory / "run.json").read_text(encoding="utf-8")
        summary = json.loads(saved)
        self.assertNotIn("secret header", saved)
        self.assertEqual(summary["accounted_tokens"], 100)
        self.assertEqual(summary["usage_unknown_count"], 2)
        self.assertEqual(summary["calls"][1]["error_type"], "TimeoutError")

    def test_concurrent_reservations_do_not_oversubscribe(self):
        run = self.run_context(max_tokens_estimate=100)
        barrier = threading.Barrier(2)
        entered = threading.Event()
        release = threading.Event()
        outcomes = []
        def operation():
            entered.set()
            self.assertTrue(release.wait(2))
            return Completion("saved")
        def worker():
            barrier.wait(2)
            try:
                run.external_call("visit", operation, model="offline",
                                  input_estimate=50, output_reservation=10)
                return "admitted"
            except RunStopped as stopped:
                return stopped.reason
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            self.assertTrue(entered.wait(2))
            # One worker is in the operation; the other must be denied before it.
            deadline = time.monotonic() + 2
            while not any(f.done() for f in futures) and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertTrue(any(f.done() for f in futures))
            self.assertEqual(run.summary()["in_flight_reservation"], 60)
            release.set()
            outcomes = [f.result() for f in futures]
        self.assertCountEqual(outcomes, ["admitted", "token_budget_exhausted"])
        self.assertEqual(run.summary()["accounted_tokens"], 60)
        self.assertEqual(run.summary()["call_count"], 1)

    def test_checkpoint_exists_before_request_and_interrupt_is_not_free(self):
        run = self.run_context()
        def operation():
            saved = json.loads((run.directory / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["calls"][0]["status"], "in_flight")
            self.assertEqual(saved["in_flight_reservation"], 25)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            run.external_call("main", operation, model="offline", input_estimate=20,
                              output_reservation=5)
        saved = json.loads((run.directory / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["calls"][0]["status"], "usage_unknown")
        self.assertEqual(saved["accounted_tokens"], 25)
        self.assertEqual(saved["in_flight_reservation"], 0)

    def test_budget_denial_is_terminal_even_when_inflight_usage_frees_reservation(self):
        run = self.run_context(max_tokens_estimate=100)
        entered, release = threading.Event(), threading.Event()
        def first():
            entered.set()
            self.assertTrue(release.wait(2))
            return Completion("Paid reply", {"total_tokens": 5})
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(run.external_call, "visit", first, model="offline",
                                  input_estimate=90, output_reservation=10)
            self.assertTrue(entered.wait(2))
            with self.assertRaisesRegex(RunStopped, "token_budget_exhausted"):
                run.external_call("other_page", lambda: self.fail("Must not execute"),
                                  model="offline", input_estimate=1)
            release.set()
            self.assertEqual(pending.result(timeout=2).content, "Paid reply")
        self.assertEqual(run.summary()["accounted_tokens"], 5)
        self.assertEqual(run.summary()["remaining_estimate"], 95)
        with self.assertRaisesRegex(RunStopped, "token_budget_exhausted"):
            run.external_call("retry", lambda: self.fail("Budget denial must remain terminal"))
        self.assertEqual(run.summary()["stop_reason"], "token_budget_exhausted")
        self.assertEqual(run.summary()["call_count"], 1)

    def test_deadline_blocks_request_before_invoking_operation(self):
        now = [10.0]
        run = self.run_context(timeout_seconds=5, clock=lambda: now[0])
        self.assertEqual(run.remaining_seconds(cap=120), 5)
        now[0] = 15.0
        with self.assertRaisesRegex(RunStopped, "deadline_exceeded"):
            run.external_call("search", lambda: self.fail("Must not execute"))
        self.assertEqual(run.summary()["call_count"], 0)
        self.assertEqual(run.summary()["stop_reason"], "deadline_exceeded")

    def test_cancel_wakes_backoff_and_late_finish_keeps_stop_reason(self):
        run = self.run_context()
        entered = threading.Event()
        def worker():
            entered.set()
            with self.assertRaisesRegex(RunStopped, "http_timeout"):
                run.sleep(10)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker)
            self.assertTrue(entered.wait(2))
            run.cancel("http_timeout")
            future.result(timeout=2)
        run.finish("finished")
        self.assertEqual(run.summary()["status"], "stopped")
        self.assertEqual(run.summary()["stop_reason"], "http_timeout")
        with self.assertRaisesRegex(RunStopped, "http_timeout"):
            run.external_call("new_call", lambda: self.fail("Must not execute"))

    def test_admitted_response_is_retained_after_cancellation(self):
        run = self.run_context()
        def operation():
            run.cancel("http_timeout")
            return Completion("Already paid evidence", {"total_tokens": 19})
        reply = run.external_call("visit", operation, model="offline",
                                  input_estimate=20, output_reservation=5)
        self.assertEqual(reply.content, "Already paid evidence")
        self.assertEqual(run.summary()["accounted_tokens"], 19)
        self.assertEqual(run.summary()["calls"][0]["status"], "finished")
        self.assertEqual(run.summary()["status"], "stopped")

    def test_actual_usage_over_estimate_prevents_next_admission(self):
        run = self.run_context(max_tokens_estimate=30)
        run.external_call("main", lambda: Completion("ok", {"total_tokens": 40}),
                          model="offline", input_estimate=10, output_reservation=5)
        with self.assertRaisesRegex(RunStopped, "token_budget_exhausted"):
            run.external_call("retry", lambda: self.fail("Must not execute"),
                              model="offline", input_estimate=1)
        self.assertEqual(run.summary()["accounted_tokens"], 40)
        self.assertEqual(run.summary()["remaining_estimate"], 0)

    def test_search_and_fetch_share_call_limit_but_do_not_invent_token_fees(self):
        run = self.run_context(max_calls=2)
        run.external_call("search", lambda: {"items": []})
        run.external_call("fetch", lambda: "source")
        with self.assertRaisesRegex(RunStopped, "call_budget_exhausted"):
            run.external_call("main", lambda: self.fail("Must not execute"))
        self.assertEqual(run.summary()["accounted_tokens"], 0)
        self.assertEqual(run.summary()["usage_unknown_count"], 0)

    def test_exhausted_token_budget_also_prevents_new_search_requests(self):
        run = self.run_context(max_tokens_estimate=10)
        run.external_call("main", lambda: Completion("ok", {"total_tokens": 10}),
                          model="offline", input_estimate=5, output_reservation=5)
        with self.assertRaisesRegex(RunStopped, "token_budget_exhausted"):
            run.external_call("search", lambda: self.fail("Must not execute"))

    def test_usage_without_total_uses_prompt_and_completion(self):
        run = self.run_context()
        run.external_call("main", lambda: Completion("ok", {
            "prompt_tokens": 7, "completion_tokens": 3}), model="offline",
            input_estimate=20, output_reservation=5)
        self.assertEqual(run.summary()["accounted_tokens"], 10)

    def test_context_is_nested_and_reset_on_failure(self):
        first, second = self.run_context(), self.run_context()
        self.assertIsNone(current_run())
        with bind_run(first):
            self.assertIs(current_run(), first)
            with self.assertRaises(ValueError), bind_run(second):
                self.assertIs(current_run(), second)
                raise ValueError("fixture")
            self.assertIs(current_run(), first)
        self.assertIsNone(current_run())


if __name__ == "__main__":
    unittest.main()
