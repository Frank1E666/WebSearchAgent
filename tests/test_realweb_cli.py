"""CLI opt-in and reporting contracts; no model or network requests."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import httpx
from openai import APIStatusError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
with blocked_network():
    from web_eval import harness
    spec = importlib.util.spec_from_file_location("realweb_cli_under_test", ROOT / "scripts/run_realweb_eval.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
REAL_RUN_CASE = harness.run_case


CASE = {"case_id": "cli-fixture", "question": "What is the answer?",
        "source_ids": ["source"], "reference_answer": "PRIVATE_ANNOTATION",
        "answer_type": "short_answer", "answerable": True,
        "answer_aliases": ["PUBLIC_ANSWER"], "evidence": []}
SOURCES = {"source": {"url": "https://example.invalid/source", "text": "Public source text."}}


class BoundaryProvider:
    """Real CLI/harness/ledger integration, with a network-free SDK substitute."""
    def __init__(self, error_status=None, successes=0, usage_kind="normal"):
        self.error_status, self.successes, self.usage_kind = error_status, successes, usage_kind
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        assert kwargs["max_retries"] == 0
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def create(self, **kwargs):
        self.calls += 1
        if self.error_status and self.calls > self.successes:
            response = httpx.Response(self.error_status, request=httpx.Request("POST", "https://example.invalid"))
            raise APIStatusError("SECRET_ERROR_BODY", response=response, body={"message": "SECRET_ERROR_BODY"})
        usage = None if self.usage_kind == "missing" else SimpleNamespace(
            prompt_tokens=999999 if self.usage_kind == "exceeded" else 8,
            completion_tokens=2, total_tokens=1000001 if self.usage_kind == "exceeded" else 10)
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Extract evidence relevant"):
            content = json.dumps({"evidence": [{"quote": SOURCES["source"]["text"]}], "summary": "Fixture source."})
        elif len(messages) == 2:
            content = '<tool_call>' + json.dumps({"name": "visit", "arguments": {
                "url": SOURCES["source"]["url"], "goal": "Find answer"}}) + '</tool_call>'
        else:
            value = {"answer": "PUBLIC_ANSWER", "abstain": False, "citations": [
                {"source_id": "source", "quote": SOURCES["source"]["text"]}]}
            content = '<verify>Software fixture.</verify><answer>' + json.dumps(value) + '</answer>'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=usage)


class RealWebCliTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(blocked_network())
        self.stack.enter_context(patch.object(cli, "dataset_report", return_value={"cases": 1, "sources": 1}))
        self.stack.enter_context(patch.object(cli, "load_dataset", return_value=({}, SOURCES, [CASE])))
        self.run_case = self.stack.enter_context(patch.object(harness, "run_case"))

    def invoke(self, output, *arguments):
        with patch.object(sys, "argv", ["run_realweb_eval.py", "--output", str(output), *arguments]), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cli.main()

    def invoke_fake_live(self, output, provider):
        self.run_case.side_effect = REAL_RUN_CASE
        with patch.dict(cli.os.environ, {"DASHSCOPE_API_KEY": "offline-dummy"}), \
                patch.object(harness, "OpenAI", provider):
            self.invoke(output, "--mode", "live", "--execute-live", "--model", "offline-placeholder",
                        "--tool-protocol", "legacy",
                        "--budget-cny", "10", "--input-price-per-million", "1",
                        "--output-price-per-million", "2", "--price-source", "fixture pricing 2026-12-07")

    def test_archived_missing_end_tag_stops_batch_even_with_parseable_executor_result(self):
        fixture = json.loads((ROOT / "tests/fixtures/rwr1207/action_cases.json").read_text(encoding="utf-8"))
        # Read the actual archived assistant text, not a similar synthetic typo.
        raw = fixture["sources"]["prefix"]["main_replies"][0]["raw"]
        class MissingEndTagProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                response.choices[0].message.content = raw
                return response
        provider = MissingEndTagProvider()
        output = self.directory / "archived-missing-tag"
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.run_case.call_count, 1)
        record, = [json.loads(line) for line in (output / "records.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIsInstance(record["prediction"], dict)
        self.assertEqual(record["answer_origin"], "executor")
        self.assertFalse(record["execution_audit"]["valid"])
        self.assertEqual(record["tool_events"], [])
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(stop["runtime_stop_reason"], "invalid_action")
        self.assertEqual(stop["reason"], "protocol_requires_review")

    def test_default_validation_does_not_construct_provider_or_run_agent(self):
        output = self.directory / "validate"
        with patch.object(cli, "SmokeProvider") as provider:
            self.invoke(output)
        provider.assert_not_called()
        self.run_case.assert_not_called()
        plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["mode"], "validate")
        self.assertEqual(plan["trials"], 3)
        self.assertIsNone(plan["pessimistic_estimate_cny"])
        self.assertTrue((output / "validation.json").exists())
        self.assertFalse((output / "records.jsonl").exists())

    def test_live_requires_each_explicit_execution_and_pricing_argument(self):
        options = {"--execute-live": [], "--model": ["offline-placeholder"],
                   "--budget-cny": ["10"], "--input-price-per-million": ["1"],
                   "--output-price-per-million": ["2"],
                   "--price-source": ["https://example.invalid/pricing checked 2026-12-07"]}
        with patch.dict(cli.os.environ, {"DASHSCOPE_API_KEY": "not-a-real-key"}):
            for index, missing in enumerate(options):
                with self.subTest(missing=missing):
                    output = self.directory / f"missing-{index}"
                    arguments = [value for flag, values in options.items() if flag != missing for value in [flag, *values]]
                    with self.assertRaises(SystemExit) as error:
                        self.invoke(output, "--mode", "live", *arguments)
                    self.assertEqual(error.exception.code, 2)
                    self.assertFalse(output.exists())
        self.run_case.assert_not_called()

    def test_live_plan_exceeding_budget_stops_before_creating_output(self):
        output = self.directory / "over-budget"
        with patch.dict(cli.os.environ, {"DASHSCOPE_API_KEY": "not-a-real-key"}), \
                self.assertRaises(SystemExit) as error:
            self.invoke(output, "--mode", "live", "--execute-live", "--model", "offline-placeholder",
                        "--budget-cny", "0.01", "--input-price-per-million", "1",
                        "--output-price-per-million", "2", "--price-source", "fixture pricing 2026-12-07")
        self.assertEqual(error.exception.code, 2)
        self.assertFalse(output.exists())
        self.run_case.assert_not_called()

    def test_existing_output_is_preserved_before_any_agent_run(self):
        output = self.directory / "existing"
        output.mkdir()
        sentinel = output / "plan.json"
        original = b'{"original_evidence": true}\n'
        sentinel.write_bytes(original)
        with self.assertRaises(FileExistsError):
            self.invoke(output, "--mode", "smoke")
        self.assertEqual(sentinel.read_bytes(), original)
        self.assertEqual(list(output.iterdir()), [sentinel])
        self.run_case.assert_not_called()

    def test_smoke_runs_all_arms_without_publishing_fake_quality_scores(self):
        output = self.directory / "smoke"
        def stub_run(public, sources, arm, run_dir, **kwargs):
            self.assertEqual(set(public), {"case_id", "question", "source_ids"})
            self.assertNotIn("PRIVATE_ANNOTATION", json.dumps(public))
            self.assertFalse(kwargs["allow_live"])
            self.assertIsInstance(kwargs["provider"], cli.SmokeProvider)
            return {"case_id": public["case_id"], "arm": arm,
                    "prediction": {"answer": "INSUFFICIENT_EVIDENCE", "abstain": True, "citations": []},
                    "runtime": {"call_count": 1, "calls": [{}]},
                    "execution_audit": {"valid": True}, "answer_origin": "model",
                    "final_answer_validation": {"passed": True},
                    "history_compacted": False, "recall_call_count": 0}
        self.run_case.side_effect = stub_run
        with patch.object(cli, "score_case") as scorer:
            self.invoke(output, "--mode", "smoke")
        scorer.assert_not_called()
        self.assertEqual(self.run_case.call_count, 3)
        self.assertEqual({call.args[2] for call in self.run_case.call_args_list}, set(harness.ARMS))
        records = [json.loads(line) for line in (output / "records.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(all(row["scores"] is None and not row["quality_evaluation_performed"] for row in records))
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertFalse(summary["quality_evaluation_performed"])
        self.assertEqual(summary["real_model_calls"], 0)
        self.assertEqual(summary["model_quality_results"], "pending_live_run")
        self.assertNotIn("lexical_results", summary)
        self.assertTrue(all(summary["checks"].values()))
        self.assertEqual(json.loads((output / "human_review.json").read_text(encoding="utf-8")), [])

    def test_auth_and_rate_errors_stop_after_one_call_without_exposing_response_body(self):
        for status in (401, 429):
            with self.subTest(status=status):
                self.run_case.reset_mock()
                output = self.directory / f"status-{status}"
                provider = BoundaryProvider(error_status=status)
                with self.assertRaises(SystemExit):
                    self.invoke_fake_live(output, provider)
                self.assertEqual(provider.calls, 1)
                self.assertEqual(self.run_case.call_count, 1)
                stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
                self.assertEqual(stop["status_code"], status)
                self.assertEqual(stop["completed_trials"], 0)
                self.assertEqual(stop["failed_trial_calls"], 1)
                ledger = json.loads(Path(stop["runtime_paths"][0]).read_text(encoding="utf-8"))
                self.assertEqual(ledger["status"], "failed")
                self.assertEqual(ledger["calls"][0]["status"], "usage_unknown")
                self.assertTrue(list(output.rglob("execution.log")))
                self.assertTrue(all("SECRET_ERROR_BODY" not in p.read_text(encoding="utf-8")
                                    for p in output.rglob("*") if p.is_file()))

    def test_api_failure_preserves_the_completed_trial_and_never_starts_third_arm(self):
        output = self.directory / "failed-second-trial"
        provider = BoundaryProvider(error_status=429, successes=3)
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        self.assertEqual(provider.calls, 4)
        self.assertEqual(self.run_case.call_count, 2)
        records = [json.loads(line) for line in (output / "records.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["prediction"]["answer"], "PUBLIC_ANSWER")
        self.assertTrue(Path(records[0]["model_input_trace"]).exists())
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["completed_trials"], 1)
        self.assertEqual(summary["real_model_calls"], 4)
        self.assertEqual(len(json.loads((output / "human_review.json").read_text(encoding="utf-8"))), 1)

    def test_missing_or_excess_usage_saves_result_then_stops_next_trial(self):
        for usage_kind, field in (("missing", "usage_unknown_requests"), ("exceeded", "reservation_exceeded_requests")):
            with self.subTest(usage=usage_kind):
                self.run_case.reset_mock()
                output = self.directory / f"usage-{usage_kind}"
                provider = BoundaryProvider(usage_kind=usage_kind)
                with self.assertRaises(SystemExit):
                    self.invoke_fake_live(output, provider)
                self.assertEqual(provider.calls, 1)
                self.assertEqual(self.run_case.call_count, 1)
                self.assertEqual(len((output / "records.jsonl").read_text(encoding="utf-8").splitlines()), 1)
                stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
                self.assertEqual(stop["reason"], "usage_accounting_requires_review")
                self.assertEqual(len(stop[field]), 1)

    def test_main_output_limit_stops_batch_even_without_reader_failure(self):
        class OversizedProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                response.usage.completion_tokens = 1025
                response.usage.total_tokens = 1033
                return response
        output = self.directory / "main-output-limit"
        provider = OversizedProvider()
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(stop["completed_trials"], 1)
        self.assertEqual(stop["reason"], "protocol_requires_review")
        self.assertEqual(stop["runtime_stop_reason"], "response_over_provider_token_limit")
        self.assertEqual(stop["reader_failure_paths"], [])

    def test_malformed_model_answer_stops_batch_after_preserving_result(self):
        class MalformedProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                response.choices[0].message.content = '<verify>Fixture.</verify><answer>not-json</answer>'
                return response
        output = self.directory / "malformed"
        provider = MalformedProvider()
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(stop["reason"], "protocol_requires_review")
        self.assertTrue(stop["invalid_final_output"])
        self.assertEqual(stop["completed_trials"], 1)

    def test_reader_protocol_failure_cannot_hide_behind_valid_final_answer(self):
        class ReaderFailureProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                if self.calls == 1:
                    response.choices[0].message.content = '<tool_call>' + json.dumps({
                        "name": "visit", "arguments": {"url": SOURCES["source"]["url"], "goal": "Find answer"}}) + '</tool_call>'
                elif kwargs["messages"][0]["content"].startswith("Extract evidence relevant"):
                    response.choices[0].message.content = 'Broken JSON reply'
                return response
        output = self.directory / "reader-malformed"
        provider = ReaderFailureProvider()
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(provider.calls, 2)  # main + first invalid reader; no retry or final
        self.assertEqual(stop["reason"], "protocol_requires_review")
        self.assertEqual(stop["runtime_stop_reason"], "reader_protocol_error")
        self.assertFalse(stop["invalid_final_output"])
        self.assertEqual(len(stop["reader_failure_paths"]), 1)

    def test_empty_model_response_stops_whole_batch_after_one_call(self):
        class EmptyProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                response.choices[0].message.content = ""
                return response
        output = self.directory / "empty-model"
        provider = EmptyProvider()
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.run_case.call_count, 1)
        self.assertEqual(stop["runtime_stop_reason"], "empty_model_response")

    def test_invalid_tool_arguments_stop_before_another_model_or_trial(self):
        class InvalidToolProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                response.choices[0].message.content = '<tool_call>{"name":"visit","arguments":{}}</tool_call>'
                return response
        output = self.directory / "invalid-tool-arguments"
        provider = InvalidToolProvider()
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.run_case.call_count, 1)
        self.assertEqual(stop["runtime_stop_reason"], "tool_protocol_error")

    def test_inconsistent_usage_stops_batch_even_when_total_within_reservation(self):
        class InconsistentProvider(BoundaryProvider):
            def create(self, **kwargs):
                response = super().create(**kwargs)
                response.usage.total_tokens = 9  # prompt 8 + completion 2 != 9
                return response
        output = self.directory / "inconsistent-usage"
        provider = InconsistentProvider()
        with self.assertRaises(SystemExit):
            self.invoke_fake_live(output, provider)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.run_case.call_count, 1)
        self.assertEqual(stop["reason"], "usage_accounting_requires_review")

    def test_controlled_executor_stop_remains_failure_and_does_not_abort_batch(self):
        output = self.directory / "controlled-stop"
        def stopped(public, sources, arm, run_dir, **kwargs):
            return {"case_id": public["case_id"], "arm": arm,
                    "prediction": {"answer": "", "abstain": True, "citations": [],
                                   "answer_origin": "executor", "status": "stopped", "stop_reason": "no_progress"},
                    "answer_origin": "executor", "execution_status": "stopped",
                    "execution_audit": {"valid": True}, "final_answer_validation": {"passed": False},
                    "runtime": {"call_count": 0, "accounted_tokens": 0, "calls": []},
                    "history_compacted": False, "recall_call_count": 0, "page_result_paths": []}
        self.run_case.side_effect = stopped
        with patch.dict(cli.os.environ, {"DASHSCOPE_API_KEY": "offline-dummy"}):
            self.invoke(output, "--mode", "live", "--execute-live", "--model", "offline-placeholder",
                        "--budget-cny", "10", "--input-price-per-million", "1",
                        "--output-price-per-million", "2", "--price-source", "fixture pricing 2026-12-07")
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["executor_stopped_trials"], 3)
        self.assertIsNone(summary["batch_stop_reason"])
        self.assertTrue(all(row["exact_matches"] == 0 for row in summary["lexical_results"].values()))


if __name__ == "__main__":
    unittest.main()
