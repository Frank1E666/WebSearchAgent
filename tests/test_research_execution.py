"""Only local documents and scripted SDK responses. No model skill or answer quality scores."""
from contextlib import nullcontext
from decimal import Decimal
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from model_requests import estimate_input_units, ModelResponseProtocolError
from run_context import RunContext, RunStopped

from research.agent import Researcher
from research.audit import verify
from research.policy import (ResearchModel, ProtocolError, MODEL, parse_note, parse_findings, parse_plan,
                             pack_evidence, messages_for, RESERVE, WRITE, OUTPUT)
from research.retrieval import Index
from research.runtime import execute, usage_cost, cost_ceiling, provider
from research.sources import Document, read_json


def docs():
    return Index([Document("a", "First article", "https://example.org/a", "Atlas was later called Beacon."),
                  Document("b", "Second article", "https://example.org/b", "Beacon uses a journal to replay jobs.")])


def note(status, query="", select=(1,)):
    return {"note": "Observation", "status": status, "select": list(select), "next_query": query}


def finding(payload):
    return {"findings": [{"text": "A supported test claim", "evidence_ids": [
        item["evidence_id"] for item in payload["evidence"]]}]}


PLAN = {"tasks": [{"goal": "How does Atlas work?", "query": "Atlas"}]}


class SDK:
    def __init__(self, *steps, usage=True, finish="stop", model=MODEL):
        self.steps = iter(steps)
        self.requests = []
        self.usage, self.finish, self.model = usage, finish, model

    def __call__(self, **kwargs):
        assert kwargs["max_retries"] == 0
        return nullcontext(NS(chat=NS(completions=NS(create=self.create))))

    def create(self, **request):
        assert request["model"] == MODEL and request["extra_body"]["enable_thinking"] is False
        assert request["extra_body"]["response_format"]["type"] == "json_object"
        payload = json.loads(request["messages"][1]["content"])
        self.requests.append(payload)
        reply = next(self.steps)
        if callable(reply):
            reply = reply(payload)
        if reply is None:
            return NS(choices=[])
        raw = reply if isinstance(reply, str) else json.dumps(reply)
        return NS(model=self.model, choices=[NS(message=NS(role="assistant", content=raw),
                                               finish_reason=self.finish)],
                  usage=NS(prompt_tokens=100, completion_tokens=20, total_tokens=120) if self.usage else None)


class LoopTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "no-credential-test-marker"})
        env.start()
        self.addCleanup(env.stop)

    def go(self, sdk, reads=4, strategy="adaptive", **limits):
        self.ctx = RunContext(self.root, **limits)
        self.folder = self.ctx.directory
        agent = Researcher(docs(), strategy=strategy, reads=reads, model=ResearchModel(sdk))
        result = agent.run("How does Atlas work?", self.ctx)
        self.assertEqual(verify(self.folder).report, result)
        return result

    def test_followup_uses_new_entity_and_stops_without_spending_the_rest(self):
        sdk = SDK(PLAN, note("more", "Beacon journal"), note("enough"), finding)
        result = self.go(sdk)
        self.assertEqual((result["status"], result["stop"], result["reads"]), ("draft", "all_goals_answered", 2))
        self.assertEqual(sdk.requests[2]["query"], "Beacon journal")
        self.assertEqual(sdk.requests[2]["previous_evidence"], ["Atlas was later called Beacon."])
        self.assertEqual([e["doc"] for e in result["evidence"]], ["a", "b"])
        self.assertEqual(len(result["findings"][0]["evidence_ids"]), 2)
        ledger = read_json(self.folder/"run.json")
        self.assertEqual([c["purpose"] for c in ledger["calls"]],
                         ["research_plan", "research_review", "research_review", "main_final"])
        self.assertEqual(usage_cost(ledger), Decimal("0.000536"))
        for f in self.folder.rglob("*.json"):
            self.assertNotIn("no-credential-test-marker", f.read_text(encoding="utf-8"))

    def test_static_schedule_cannot_find_new_entity(self):
        sdk = SDK(PLAN, note("more", "Beacon journal"), finding)
        r = self.go(sdk, strategy="plan")
        self.assertEqual((r["status"], r["stop"], r["reads"]), ("partial", "no_progress", 1))
        self.assertEqual(r["gaps"], ["T1"])

    def test_conflict_does_not_disappear_when_later_observation_is_confident(self):
        result = self.go(SDK(PLAN, note("conflict", "Beacon"), note("enough"), finding))
        self.assertTrue(result["tasks"][0]["conflict"])
        self.assertEqual((result["status"], result["gaps"]), ("partial", ["T1"]))
        self.assertEqual(result["stop"], "conflict_pending")

    def test_no_progress_has_no_synthesis_request(self):
        sdk = SDK(PLAN, note("more", "Beacon", []), note("more", "Atlas", []))
        result = self.go(sdk)
        self.assertEqual((result["stop"], result["status"]), ("no_progress", "insufficient"))
        self.assertEqual(len(sdk.requests), 3)

    def test_reserve_prevents_an_exploratory_call_and_preserves_synthesis(self):
        sdk = SDK(PLAN, note("more", "Beacon"), finding)
        r = self.go(sdk, max_calls=3)
        self.assertEqual((r["stop"], r["status"]), ("reserved_calls", "partial"))
        self.assertEqual(len(sdk.requests[-1]["evidence"]), 1)
        self.assertEqual(self.ctx.summary()["calls"][-1]["purpose"], "main_final")
        self.assertEqual(len(sdk.requests), 3)

    def test_no_plan_if_minimum_budget_missing(self):
        for key, limit in (("max_tokens_estimate", RESERVE), ("timeout_seconds", 15), ("max_calls", 1)):
            sdk = SDK()
            r = self.go(sdk, **{key: limit})
            self.assertEqual((r["status"], len(sdk.requests)), ("insufficient", 0))
            self.assertTrue(r["stop"].startswith("reserved_"))

    def test_deadline_blocks_next_step_and_keeps_the_read_receipt(self):
        now = [100.0]

        def late(payload):
            now[0] += 101
            return note("enough")

        with self.assertRaisesRegex(RunStopped, "deadline_exceeded"):
            self.go(SDK(PLAN, late), clock=lambda: now[0], timeout_seconds=100)
        self.assertEqual(self.ctx.summary()["call_count"], 2)
        self.assertIn('"action": "read"', (self.folder/"events.jsonl").read_text())
        self.assertFalse((self.folder/"report.json").exists())
        self.assertTrue(list((self.folder/"snapshots").iterdir()))

    def test_bad_protocol_has_no_retry_or_unverified_report(self):
        invalid = {"findings": [{"text": "Unsupported", "evidence_ids": ["ev_other_run"]}]}
        cases = [(SDK("not json"), "invalid_json"), (SDK(PLAN, usage=False), "unexpected_usage"),
                 (SDK(PLAN, finish="length"), "unexpected_finish"), (SDK(PLAN, model="other"), "unexpected_model"),
                 (SDK(PLAN, note("enough", select=[999])), "invalid_segment_selection"),
                 (SDK(PLAN, note("enough"), invalid), "invalid_or_uncited_finding"),
                 (SDK(None), "missing_response_choices")]
        for sdk, error in cases:
            with self.subTest(error=error), self.assertRaisesRegex((ProtocolError, ModelResponseProtocolError), error):
                self.go(sdk)
            self.assertEqual(self.ctx.summary()["stop_reason"], error)
            self.assertFalse((self.folder/"report.json").exists())
            self.assertEqual(len(list((self.folder/"model_responses").glob("*.json"))), len(sdk.requests))

    def test_omitted_cards_cannot_be_cited(self):
        cards = [{"evidence_id": str(i), "quote": "中" * 520} for i in range(24)]
        offered = pack_evidence("which?", [], cards)
        self.assertTrue(0 < len(offered) < len(cards))
        self.assertEqual(offered, cards[:len(offered)])
        payload = {"question": "which?", "tasks": [], "evidence": offered}
        self.assertLessEqual(estimate_input_units(messages_for(WRITE, payload)) + OUTPUT, RESERVE)
        with self.assertRaisesRegex(ProtocolError, "invalid_or_uncited"):
            parse_findings(finding({"evidence": cards}), {e["evidence_id"] for e in offered})

    def test_json_contract(self):
        with self.assertRaisesRegex(ProtocolError, "duplicate"):
            parse_plan({"tasks": PLAN["tasks"]*2})
        for item in (note("enough", select=[]), note("more", ""), note("conflict", "A", []),
                     note("more", "query", [True]), note("enough", select=[1, 1])):
            with self.assertRaises(ProtocolError):
                parse_note(item, 1)
        for text, ids in [("http://example.org/x", ["good"]), ("a", []), ("b", ["good", "good"])]:
            with self.assertRaises(ProtocolError):
                parse_findings({"findings": [{"text": text, "evidence_ids": ids}]}, {"good"})

    def test_budget_and_domain_options_fail_before_provider(self):
        self.assertEqual(cost_ceiling(6), Decimal("1.0368"))
        with patch("research.runtime.provider") as f:
            for kwargs in (dict(mode="model"), dict(mode="model", approved_cny=Decimal(".1")),
                           dict(mode="web", credits=1), dict(mode="web", credits=0, domains=["example.org"]),
                           dict(mode="offline", credits=1), dict(mode="offline", approved_cny=Decimal("1"))):
                with self.assertRaises(ValueError):
                    execute("question", output=self.root, **kwargs)
            f.assert_not_called()

    def test_provider_error_redacts_body_and_disallows_more_calls(self):
        class ServiceError(Exception):
            status_code = 403
        class Client(SDK):
            def create(self, **request):
                raise ServiceError("hidden-response-text")
        ctx = RunContext(self.root)
        with patch.dict("sys.modules", {"openai": NS(OpenAI=Client(), APIError=ServiceError)}):
            with self.assertRaisesRegex(ProtocolError, "model_ServiceError_403"):
                Researcher(docs(), model=provider()).run("Atlas?", ctx)
        self.assertEqual(ctx.summary()["call_count"], 1)
        self.assertEqual(ctx.summary()["usage_unknown_count"], 1)
        for f in ctx.directory.rglob("*.json*"):
            self.assertNotIn("hidden-response-text", f.read_text(encoding="utf-8"))
