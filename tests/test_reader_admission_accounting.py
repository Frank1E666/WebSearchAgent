"""Replay the real denied Reader attempt offline; never access a model or key."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
from archive_paths import archived_artifact_path
from page_reader import ExtractionError, PageReader, ReadConfig
from run_context import Completion, RunContext, RunStopped, bind_run


RECORD = ROOT / "artifacts/nativerun1207/s1/runs/webdev_001__chunk/record.json"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def archived_page():
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    page_path = archived_artifact_path(record["page_result_paths"][-1])
    page = json.loads(page_path.read_text(encoding="utf-8"))
    content = archived_artifact_path(page["snapshot_path"]).read_text(encoding="utf-8")
    assert page["stop_reason"] == "call_budget_exhausted"
    assert len(page["requests"]) == 5
    assert page["requests"][-1]["raw"] is None
    assert hashlib.sha256(content.encode()).hexdigest() == page["snapshot_sha256"]
    before = json.loads((ROOT / "artifacts/finishfix1207/preserved_before.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(page_path.read_bytes()).hexdigest() == before[page_path.relative_to(ROOT).as_posix()]
    return page, content


class ReaderAdmissionAccountingTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(blocked_network())

    def replay(self, *, reserve_final=False):
        page, content = archived_page()
        # The four remaining admitted requests mirror the real task's final
        # Visit. Earlier Main/Reader requests are not rerun or fabricated here.
        context = RunContext(self.root / "runtime", max_calls=5 if reserve_final else 4,
                             max_tokens_estimate=120000, timeout_seconds=180)
        if reserve_final:
            context.reserve_finalization(tokens=4096, seconds=10)
        inputs, dispatched = [], []

        def generate(messages):
            expected = page["requests"][len(inputs)]
            self.assertEqual(digest(messages), digest(expected["messages"]))
            inputs.append(digest(messages))

            def operation():
                dispatched.append(expected["index"])
                self.assertIsNotNone(expected["raw"], "The denied attempt must never enter the provider substitute")
                return Completion(expected["raw"], expected["provider_usage"])

            return context.external_call("visit", operation, model="offline-record-replay",
                                         input_estimate=expected["input_units"],
                                         output_reservation=expected["max_output_tokens"])

        reader = PageReader(lambda text: len(text.encode("utf-8")), generate,
                            self.root / "pages", ReadConfig(**page["config"]))
        with bind_run(context):
            if reserve_final:
                result = reader.read(page["url"], page["goal"], content)
            else:
                with self.assertRaisesRegex(RunStopped, "call_budget_exhausted"):
                    reader.read(page["url"], page["goal"], content)
                result = json.loads(next((self.root / "pages").glob("*/result.json")).read_text(encoding="utf-8"))
        return result, context, page, inputs, dispatched

    def test_real_fifth_attempt_is_denied_not_unknown_paid_usage(self):
        result, context, archived, inputs, dispatched = self.replay()
        usage = result["usage"]
        self.assertEqual(len(inputs), 5)
        self.assertEqual(len(dispatched), 4)
        self.assertEqual([usage[k] for k in ("calls", "attempted_calls", "admitted_calls", "completed_calls", "denied_calls", "failed_calls")], [5, 5, 4, 4, 1, 0])
        self.assertEqual(usage["provider_usage_unknown_calls"], 0)
        self.assertEqual(usage["ledger_calls"], 4)
        self.assertEqual(usage["callback_calls"], 0)
        self.assertEqual(usage["attempted_input_units"], archived["usage"]["input_units"])
        self.assertEqual(usage["input_units"], sum(r["input_units"] for r in archived["requests"][:4]))
        self.assertEqual(usage["reserved_input_units"], 0)
        self.assertEqual(result["requests"][-1]["admission_status"], "denied")
        self.assertEqual(result["requests"][-1]["charged_input_units"], 0)
        self.assertEqual(context.summary()["call_count"], 4)
        self.assertEqual(context.summary()["usage_unknown_count"], 0)
        self.assertEqual([r["raw"] for r in result["requests"][:4]], [r["raw"] for r in archived["requests"][:4]])
        self.assertEqual([(e["start"], e["end"], e["quote"]) for e in result["evidence"]],
                         [(e["start"], e["end"], e["quote"]) for e in archived["evidence"]])

    def test_final_reserve_preserves_partial_evidence_without_cancelling_task(self):
        result, context, archived, inputs, dispatched = self.replay(reserve_final=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["stop_reason"], "finalization_reserved")
        self.assertEqual(result["requests"][-1]["status"], "denied")
        self.assertEqual(result["usage"]["admitted_calls"], 4)
        self.assertEqual(result["usage"]["denied_calls"], 1)
        self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 0)
        self.assertTrue(result["evidence"])
        self.assertTrue(context.exploration_exhausted)
        self.assertIsNone(context.summary()["stop_reason"])
        context.begin_finalization("reader_reserve")
        with bind_run(context):
            context.external_call("main_final", lambda: Completion("synthetic final", {
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}),
                model="offline-final", input_estimate=10, output_reservation=10)
        self.assertEqual(context.summary()["call_count"], 5)

    def test_admitted_response_without_usage_remains_unknown(self):
        context = RunContext(self.root / "runtime", max_calls=1)
        def generate(messages):
            return context.external_call("visit", lambda: Completion('{"evidence":[],"summary":"No match."}'),
                                         model="offline-no-usage", input_estimate=900, output_reservation=100)
        reader = PageReader(len, generate, self.root / "pages", ReadConfig(max_input_units=1100))
        with bind_run(context), self.assertRaisesRegex(RunStopped, "call_budget_exhausted"):
            reader.read("offline", "goal", "Text section.\n\n" * 120)
        result = json.loads(next((self.root / "pages").glob("*/result.json")).read_text(encoding="utf-8"))
        self.assertEqual(result["usage"]["attempted_calls"], 2)
        self.assertEqual(result["usage"]["admitted_calls"], 1)
        self.assertEqual(result["usage"]["completed_calls"], 1)
        self.assertEqual(result["usage"]["denied_calls"], 1)
        self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 1)
        self.assertEqual(context.summary()["usage_unknown_count"], 1)

    def test_admitted_transport_failure_is_not_a_denial(self):
        context = RunContext(self.root / "runtime")
        def failed():
            raise ExtractionError("offline_transport_failure")
        def generate(messages):
            return context.external_call("visit", failed, model="offline-failure",
                                         input_estimate=900, output_reservation=100)
        reader = PageReader(len, generate, self.root / "pages", ReadConfig(retries_per_chunk=0))
        with bind_run(context):
            result = reader.read("offline", "goal", "Preserve this source")
        self.assertEqual(result["usage"]["admitted_calls"], 1)
        self.assertEqual(result["usage"]["completed_calls"], 0)
        self.assertEqual(result["usage"]["failed_calls"], 1)
        self.assertEqual(result["usage"]["denied_calls"], 0)
        self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 1)
        self.assertEqual(result["requests"][0]["accounting_scope"], "external_ledger")

    def test_plain_callback_is_labelled_without_claiming_sdk_usage(self):
        reader = PageReader(len, lambda messages: '{"evidence":[],"summary":"No match."}', self.root / "pages")
        result = reader.read("offline", "goal", "A source")
        self.assertEqual(result["usage"]["callback_calls"], 1)
        self.assertEqual(result["usage"]["ledger_calls"], 0)
        self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 1)
        self.assertEqual(result["requests"][0]["accounting_scope"], "callback_assumed_dispatch")

    def test_context_cancellation_before_generate_is_denied_and_re_raised(self):
        context = RunContext(self.root / "runtime")
        context.cancel("http_timeout")
        called = []
        reader = PageReader(len, lambda m: called.append(m), self.root / "pages")
        with bind_run(context), self.assertRaisesRegex(RunStopped, "http_timeout"):
            reader.read("offline", "goal", "A source")
        result = json.loads(next((self.root / "pages").glob("*/result.json")).read_text(encoding="utf-8"))
        self.assertEqual(called, [])
        self.assertEqual(result["usage"]["denied_calls"], 1)
        self.assertEqual(result["usage"]["admitted_calls"], 0)
        self.assertEqual(result["usage"]["provider_usage_unknown_calls"], 0)
        self.assertEqual(result["usage"]["input_units"], 0)

    def test_concurrent_readers_capture_only_their_own_admitted_calls(self):
        context = RunContext(self.root / "runtime", max_calls=2)
        barrier = threading.Barrier(2)
        def read_one(index):
            def generate(messages):
                def operation():
                    barrier.wait(timeout=5)
                    return Completion('{"evidence":[],"summary":"No match."}', {
                        "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
                return context.external_call("visit", operation, model="offline-thread",
                                             input_estimate=900, output_reservation=100)
            with bind_run(context):
                return PageReader(len, generate, self.root / "pages").read(f"offline-{index}", "goal", "A source")
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(read_one, range(2)))
        self.assertEqual([r["usage"]["admitted_calls"] for r in results], [1, 1])
        ids = [r["requests"][0]["ledger_request_ids"] for r in results]
        self.assertEqual([len(value) for value in ids], [1, 1])
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(context.summary()["call_count"], 2)


if __name__ == "__main__":
    unittest.main()
