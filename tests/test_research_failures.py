"""Research failures, incomplete stages and model-only budget accounting, all offline."""
from decimal import Decimal
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from model_errors import ModelResponseProtocolError, ProtocolError, ProviderError
from replay_arrearage import replay
from research.__main__ import main
from research.agent import Researcher
from research.budget import audit_budget, summarize, usage_cost
from research.policy import MODEL, ResearchModel
from research.sources import read_json
from research.trial import run_stage, single_run
from run_context import Completion, RunContext, RunStopped
from test_research_execution import PLAN, SDK, docs, finding, note


class BadRequestError(Exception):
    status_code = 400


class FailureTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "replay"
        env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "private-key-marker"})
        env.start()
        self.addCleanup(env.stop)

    def test_frame02_real_request_and_audit_reconstruct_billing_not_a_full_id(self):
        # The planner fails before retrieval. No untracked library cache is needed in CI.
        with patch("research.trial.load_library", return_value=[]):
            result = replay(self.output)
        stage = self.output / "stage1"
        ledger = read_json(single_run(stage / "frame-02/planner") / "run.json")
        self.assertEqual(set(result["historical_audit"]), {"model", "status_code", "error_code", "usage_display"})
        self.assertEqual(result["historical_local_error"], {"type": "ProtocolError", "status_code": None,
                                                          "request_id": None})
        self.assertEqual(result["replay_error"], {"type": "BadRequestError", "status_code": 400,
                         "code": "Arrearage", "category": "billing", "request_id": None, "retryable": False})
        call, = ledger["calls"]
        self.assertEqual(call["request_id"], ledger["run_id"] + ":1")
        self.assertIsNone(call["provider_request_id"])
        self.assertEqual((call["provider_error_code"], call["error_type"], call["status_code"]),
                         ("Arrearage", "BadRequestError", 400))
        self.assertEqual((ledger["stop_category"], call["error_category"], call["retryable"]),
                         ("billing", "billing", False))
        self.assertEqual((call["input_estimate"], call["output_reservation"], ledger["remaining_estimate"]),
                         (950, 800, 2250))
        summary = read_json(stage / "budget.json")
        self.assertEqual(summary, audit_budget(stage))
        self.assertEqual(summary["stop_categories"], {"billing": 1})
        self.assertEqual((summary["model_calls"], summary["failed_model_calls"], summary["known_usage_calls"],
                          summary["usage_unknown_calls"]), (1, 1, 0, 1))
        self.assertEqual((summary["unknown_reserved_units"], summary["reservation_value_cny"]), (1750, "0.004725"))
        self.assertIsNone(summary["estimated_cost_cny"])
        self.assertIsNone(summary["total_usage_tokens"])
        self.assertIsNone(summary["known_usage_estimate_cny"])
        self.assertIsNone(summary["billed_cny"])
        with self.assertRaisesRegex(ValueError, "unknown_cost"):
            usage_cost(ledger)
        with patch("research.trial.load_library", return_value=[]), patch("research.trial.provider") as client:
            with self.assertRaises(FileNotFoundError):
                run_stage(self.output, 2, Decimal("1.10"))
            client.assert_not_called()
        for file in self.output.rglob("*.json"):
            self.assertNotRegex(file.read_text(encoding="utf-8"), "private-body-marker|offline-marker")

    def test_status_is_not_a_billing_diagnosis(self):
        examples = [
            ("BadRequestError", 400, None, "bad_request", False),
            ("BadRequestError", 400, "Unfamiliar.Code", "bad_request", False),
            ("BadRequestError", 400, "context_length_exceeded", "context_length", False),
            ("APIStatusError", 403, "Arrearage", "billing", False),
            ("APIStatusError", 401, "InvalidApiKey", "authentication", False),
            ("APIStatusError", 403, None, "permission", False),
            ("RateLimitError", 429, "insufficient_quota", "quota", False),
            ("RateLimitError", 429, None, "rate_limit", True),
            ("APIStatusError", 503, None, "server", True),
            ("APIConnectionError", None, None, "connection", True),
            ("APITimeoutError", None, None, "timeout", True),
            ("APIError", None, None, "provider_unknown", False),
        ]
        for name, status, code, category, retryable in examples:
            with self.subTest(name=name, status=status, code=code):
                err = type(name, (Exception,), {"status_code": status, "code": code})("Arrearage in free text")
                details = ProviderError(err).details
                self.assertEqual((details["category"], details["retryable"], details["code"]),
                                 (category, retryable, code))

    def test_header_body_and_sdk_precedence_without_copying_a_completion_id(self):
        for sdk, headers, body, expected in [
            ("sdk-1", {"X-Request-ID": "header-2"}, {"request_id": "body-3"}, "sdk-1"),
            (None, {"X-Request-ID": "header-2"}, {"request_id": "body-3"}, "header-2"),
            (None, {"X-DashScope-Request-ID": "vendor-4"}, {}, "vendor-4"),
            (None, {}, {"request_id": "body-3"}, "body-3"),
            (None, {}, {"error": {"requestId": "nested-5"}}, "nested-5"),
            (None, {}, {"id": "completion-id"}, None),
        ]:
            with self.subTest(expected=expected):
                err = BadRequestError()
                err.request_id, err.response, err.body = sdk, NS(headers=headers), body
                self.assertEqual(ProviderError(err).details["request_id"], expected)

    def test_no_free_text_or_secret_in_diagnostics(self):
        for unsafe in ("sk-test1234", "line\nbreak", "x" * 129, "Authorization: secret", {"data": "secret"}):
            err = BadRequestError("secret")
            err.code = err.request_id = unsafe
            err.body = {"error": {"code": "Arrearage", "message": "secret"}, "description": "secret"}
            err.response = NS(headers={"Authorization": "secret", "x-request-id": unsafe})
            safe = ProviderError(err)
            self.assertIsNone(safe.details["request_id"])
            self.assertEqual(safe.details["code"], "Arrearage")
            self.assertNotIn("secret", str(safe) + json.dumps(safe.details))

    def test_numeric_code_is_preserved_and_invalid_http_status_is_ignored(self):
        err = BadRequestError("private")
        err.code, err.status_code = 10001, "private"
        details = ProviderError(err).details
        self.assertEqual((details["code"], details["status_code"]), ("10001", None))

    def test_failure_in_reader_keeps_planner_usage_and_stops_both_writers(self):
        class RejectReader(SDK):
            def create(self, **kwargs):
                if not self.requests:
                    return super().create(**kwargs)
                self.requests.append("rejected")
                err = BadRequestError("private-text-marker")
                err.body = {"error": {"code": "Arrearage", "message": "private-text-marker"}}
                err.response = NS(headers={"X-Request-ID": "synthetic-full-1234567890", "Authorization": "private-auth"})
                raise err

        scripted = RejectReader(PLAN)
        with patch.dict("sys.modules", {"openai": NS(OpenAI=scripted, APIError=BadRequestError)}), \
                patch("research.trial.load_library", return_value=list(docs().documents.values())), \
                patch("builtins.print"), self.assertRaises(ProviderError):
            run_stage(self.output, 1, Decimal(".35"))
        self.assertEqual(len(scripted.requests), 2)
        stage = self.output / "stage1"
        run = single_run(stage / "frame-02/plan")
        ledger = read_json(run / "run.json")
        call, = ledger["calls"]
        raw = read_json(Path(call["response_path"]))
        self.assertEqual(call["purpose"], "research_review")
        self.assertEqual(call["provider_request_id"], "synthetic-full-1234567890")
        self.assertEqual(raw["error"]["request_id"], call["provider_request_id"])
        self.assertNotEqual(call["request_id"], call["provider_request_id"])
        self.assertIsNone(raw["response"])
        self.assertFalse((stage / "frame-02/adaptive").exists())
        self.assertFalse((stage / "receipt.json").exists())
        self.assertFalse((run / "report.json").exists())
        summary = read_json(stage / "budget.json")
        self.assertEqual(summary["model_calls"], 2)
        self.assertEqual(summary["known_usage_tokens"], 120)
        self.assertEqual(summary["unknown_reserved_units"], call["reserved_estimate"])
        self.assertEqual(summary["occupied_units"], 120 + call["reserved_estimate"])
        self.assertEqual(Decimal(summary["known_usage_estimate_cny"]), Decimal(".000134"))
        self.assertIsNone(summary["estimated_cost_cny"])
        for file in stage.rglob("*.json*"):
            self.assertNotRegex(file.read_text(encoding="utf-8"), "private-text-marker|private-auth|private-key-marker")

    def test_completed_pair_counts_shared_plan_once(self):
        scripted = SDK(PLAN, note("enough"), finding, note("enough"), finding)
        with patch("research.trial.provider", return_value=ResearchModel(scripted)), \
                patch("research.trial.load_library", return_value=list(docs().documents.values())), patch("builtins.print"):
            run_stage(self.output, 1, Decimal(".35"))
        summary = read_json(self.output / "stage1/budget.json")
        self.assertEqual((summary["runs"], summary["model_calls"], summary["known_usage_tokens"]), (3, 5, 600))
        self.assertEqual(Decimal(summary["estimated_cost_cny"]), Decimal(".00067"))
        self.assertIsNone(summary["billed_cny"])

    def test_invalid_json_after_response_retains_known_usage(self):
        ctx = RunContext(self.root)
        with self.assertRaisesRegex(ProtocolError, "invalid_json"):
            Researcher(docs(), model=ResearchModel(SDK("bad json"))).run("Atlas?", ctx)
        report = audit_budget(ctx.directory)
        self.assertEqual(report["stop_categories"], {"protocol": 1})
        self.assertEqual((report["known_usage_tokens"], report["failed_model_calls"]), (120, 0))
        self.assertEqual(Decimal(report["estimated_cost_cny"]), Decimal(".000134"))

    def test_different_response_model_keeps_tokens_without_guessing_a_price(self):
        ctx = RunContext(self.root)
        with self.assertRaisesRegex(ProtocolError, "unexpected_model"):
            Researcher(docs(), model=ResearchModel(SDK(PLAN, model="another-model"))).run("Atlas?", ctx)
        report = audit_budget(ctx.directory)
        self.assertEqual((report["unpriced_usage_calls"], report["total_usage_tokens"]), (1, 120))
        self.assertIsNone(report["estimated_cost_cny"])
        self.assertIsNone(report["known_usage_estimate_cny"])

    def test_budget_command_only_reads_ledgers_and_never_trusts_a_cached_total(self):
        ctx = RunContext(self.root)
        ctx.external_call("planner", lambda: Completion("reply"), model=MODEL, input_estimate=80)
        ctx.finish()
        cached = ctx.directory / "budget.json"
        cached.write_text('{"estimated_cost_cny":"0.0"}', encoding="utf-8")
        before = {f: f.read_bytes() for f in ctx.directory.iterdir()}
        with patch("research.runtime.provider") as client, patch("sys.stdout", new_callable=io.StringIO) as captured:
            main(["budget", str(ctx.directory)])
        client.assert_not_called()
        self.assertIsNone(json.loads(captured.getvalue())["estimated_cost_cny"])
        self.assertEqual(before, {f: f.read_bytes() for f in ctx.directory.iterdir()})
        with self.assertRaisesRegex(ValueError, "no_run_ledgers"):
            audit_budget(self.root)

    def test_changed_reservation_or_duplicate_call_is_not_a_free_request(self):
        ctx = RunContext(self.root)
        ctx.external_call("planner", lambda: Completion("reply"), model=MODEL, input_estimate=80)
        changed = ctx.summary()
        changed["calls"][0]["reserved_estimate"] = 0
        with self.assertRaisesRegex(ValueError, "invalid_reservation"):
            summarize([changed])
        duplicate = ctx.summary()
        duplicate["calls"] *= 2
        duplicate.update(call_count=2, accounted_tokens=160)
        with self.assertRaisesRegex(ValueError, "inconsistent_run_ledger"):
            summarize([duplicate])

    def test_local_deadline_and_remote_timeout_are_separate(self):
        now = [0.0]
        ctx = RunContext(self.root, clock=lambda: now[0], timeout_seconds=10)
        now[0] = 11
        with self.assertRaises(RunStopped):
            ctx.external_call("planner", self.fail, model=MODEL)
        report = audit_budget(ctx.directory)
        self.assertEqual((report["stop_categories"], report["model_calls"]), ({"deadline": 1}, 0))

    def test_malformed_choices_with_valid_usage_are_still_accounted(self):
        class Empty(SDK):
            def create(self, **kwargs):
                return NS(choices=[], _request_id="synthetic-123",
                          usage=NS(prompt_tokens=100, completion_tokens=20, total_tokens=120))
        ctx = RunContext(self.root)
        with self.assertRaises(ModelResponseProtocolError):
            Researcher(docs(), model=ResearchModel(Empty())).run("Atlas?", ctx)
        call, = ctx.summary()["calls"]
        self.assertEqual((call["status"], call["provider_request_id"]), ("failed", "synthetic-123"))
        self.assertEqual(read_json(Path(call["response_path"]))["error"]["request_id"], "synthetic-123")
        report = audit_budget(ctx.directory)
        self.assertEqual((report["known_usage_tokens"], report["usage_unknown_calls"]), (120, 0))

    def test_invalid_usage_cannot_reduce_the_budget(self):
        for change in (dict(total_tokens=-1), dict(total_tokens=True), dict(total_tokens=1),
                       dict(prompt_tokens=None), dict(completion_tokens=-1, total_tokens=99)):
            class Invalid(SDK):
                def create(self, **kwargs):
                    result = super().create(**kwargs)
                    vars(result.usage).update(change)
                    return result
            ctx = RunContext(self.root)
            with self.subTest(change=change), self.assertRaisesRegex(ProtocolError, "unexpected_usage"):
                Researcher(docs(), model=ResearchModel(Invalid(PLAN))).run("Atlas?", ctx)
            call, = ctx.summary()["calls"]
            self.assertEqual(ctx.summary()["stop_category"], "usage")
            self.assertEqual(call["accounted_tokens"], call["reserved_estimate"])
            self.assertIsNone(audit_budget(ctx.directory)["estimated_cost_cny"])

    def test_in_flight_then_unknown_budget_never_counts_twice(self):
        ctx = RunContext(self.root, max_tokens_estimate=80)
        ctx.external_call("fetch", lambda: "data")
        ctx.external_call("planner", lambda: Completion("ok", {"prompt_tokens": 11, "completion_tokens": 9}),
                          model=MODEL, input_estimate=30)

        def check_pending():
            report = audit_budget(ctx.directory)
            self.assertEqual((report["occupied_units"], report["known_usage_tokens"], report["non_model_calls_excluded"]),
                             (80, 20, 1))
            self.assertEqual((report["in_flight_reserved_units"], report["unknown_reserved_units"]), (60, 0))
            self.assertIsNone(report["estimated_cost_cny"])
            raise TimeoutError("private-text-marker")

        with self.assertRaises(TimeoutError):
            ctx.external_call("reader", check_pending, model=MODEL, input_estimate=50, output_reservation=10)
        with self.assertRaisesRegex(RunStopped, "token_budget_exhausted"):
            ctx.external_call("again", self.fail, model=MODEL, input_estimate=1)
        report = audit_budget(ctx.directory)
        self.assertEqual((report["in_flight_reserved_units"], report["unknown_reserved_units"]), (0, 60))
        self.assertEqual((report["model_calls"], report["occupied_units"]), (2, 80))
        self.assertEqual(report["stop_categories"], {"budget": 1})
        with self.assertRaisesRegex(ValueError, "duplicate_run"):
            summarize([ctx.summary(), ctx.summary()])
