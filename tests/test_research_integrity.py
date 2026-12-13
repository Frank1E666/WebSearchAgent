"""Independent citation and reader tests. No calls to real providers."""
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from research.agent import Researcher, save_json
from research.audit import verify
from research.evaluate import covers
from research.policy import ProtocolError, ResearchModel
from research.retrieval import Index, split_goals, terms, segments
from research.runtime import run_once
from research.sources import Document, load_library, public_url
from research.trial import run_stage
from research.web import Web
from run_context import RunContext, bind_run
from test_research_execution import SDK, PLAN, docs, finding, note


class Base(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class SourceTests(Base):
    def test_explicit_questions_cap_without_dropping_tail(self):
        self.assertEqual(split_goals("初始问题？  第二个?\n第三条；  another; last? tail!"),
                         ["初始问题？", "第二个?", "第三条；", "another;", "last? tail!"])
        self.assertIn("历史", terms("最近的历史"))
        self.assertEqual(terms("the Task_POOL 314"), ["task_pool", "314"])

    def test_source_format_and_canonical_urls(self):
        self.assertTrue(public_url("https://docs.python.org/3/"))
        for bad in ["file:///a", "https://a.local\\x", "https://name@example.org", "https://example.org#abc",
                    "javascript:alert(1)", "http://localhost:9999", "https://a.com:90/a"]:
            self.assertFalse(public_url(bad))
        idx = docs()
        a = idx.documents["a"]
        self.assertFalse(idx.add(Document("c", "third", "https://other.org/", a.text)))
        self.assertFalse(idx.add(Document("d", "fourth", a.url, "another")))
        with self.assertRaisesRegex(ValueError, "Duplicate document"):
            idx.add(a)

    def test_long_unicode_page_preserves_tail_in_evidence(self):
        body = ("背景说明。\n" * 1300) + "结尾处给出下一版本的代号是星光。"
        idx = Index([Document("cn", "中文", "https://test.org/doc", body)])
        self.assertGreater(len(idx.chunks), 4)
        selected = idx.rank("代号", set())[0][1]
        a, b = idx.excerpt("代号", selected)
        self.assertIn("星光", body[selected.start+a:selected.start+b])
        self.assertEqual(b-a, min(520, len(selected.text)))
        self.assertTrue(all(len(c.text.encode("utf-8")) <= 3072 for c in idx.chunks))
        for a, b in segments(selected.text):
            self.assertTrue(0 < b-a <= 520)

    def test_full_fact_requires_one_interval_in_one_source(self):
        self.assertFalse(covers([["a", 1, 3], ["a", 3, 6], ["b", 0, 9]], ("a", 2, 6)))
        self.assertTrue(covers([["a", 2, 6]], ("a", 2, 6)))

    def test_frozen_fixtures_for_python_available_without_network(self):
        self.assertEqual(len(load_library("python")), 8)

    def test_supplied_contents_only_and_render_untrusted_strings_as_text(self):
        title = "<script>alert()</script>"
        body = "Atlas markup <svg onload=bad> [see](https://example.org) \x60\x60\x60"
        save_json(self.root / "pages.json", [{"id": "doc", "url": "https://example.org/a",
                                             "title": title, "text": body}])
        idx = Index(load_library(self.root / "pages.json"))
        folder, view = run_once("Atlas " + title, index=idx, reads=1, strategy="plan", output=self.root)
        self.assertEqual(view.report["findings"], [])
        html = (folder / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("<svg", html)
        self.assertNotIn("<script", html)
        self.assertIn("&lt;svg", html)
        self.assertIn("<mark>", html)
        self.assertIn("\x60\x60\x60\x60text", (folder / "report.md").read_text(encoding="utf-8"))

    def test_report_tamper_detection_and_portable_directory(self):
        folder, view = run_once("Atlas?", index=docs(), strategy="plan", reads=1, output=self.root)
        dest = folder.rename(self.root / "copied")
        self.assertEqual(verify(dest).report, view.report)
        r = view.report
        real_quote = r["evidence"][0]["quote"]
        r["evidence"][0]["quote"] = "invented"
        save_json(dest / "report.json", r)
        with self.assertRaisesRegex(ValueError, "quote_mismatch"):
            verify(dest)
        r["evidence"][0]["quote"] = real_quote
        save_json(dest / "report.json", r)
        next((dest/"snapshots").iterdir()).write_text("changed")
        with self.assertRaisesRegex(ValueError, "snapshot_changed"):
            verify(dest)

    def test_rewritten_claim_with_valid_id_is_rejected(self):
        folder, view = run_once("Atlas?", index=docs(), strategy="adaptive", reads=1, output=self.root,
                                model=ResearchModel(SDK(PLAN, note("enough"), finding)))
        view.report["findings"][0]["text"] = "This sentence was edited after the model call."
        save_json(folder/"report.json", view.report)
        with self.assertRaisesRegex(ValueError, "synthesis_response_changed"):
            verify(folder)

    def test_unmatched_query_has_no_claims_or_external_cost(self):
        _, v = run_once("No such thing?", index=docs(), strategy="plan", reads=4, output=self.root)
        self.assertEqual(v.report["status"], "no_evidence")
        self.assertEqual(v.ledger["call_count"], 0)


class Response:
    def __init__(self, body, status=200):
        self.status_code = status
        self.body = body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def iter_content(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start+size]


class FakeTransport:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.log = []

    def __call__(self, method, url, **kwargs):
        self.log.append((method, url, kwargs))
        return next(self.responses)


class WebTests(Base):
    def test_search_hit_scope_key_isolation_cache_duplicate_and_budget(self):
        transport = FakeTransport(Response(json.dumps({"organic": [
            {"link": "https://unrelated.example.org/a"}, {"link": "https://docs.example.org/a#jump"},
            {"link": "https://docs.example.org/a"}, {"link": "https://docs.example.org/b"}], "credits": 1})),
            Response("Atlas is the source."), Response("Atlas is the source."))
        web = Web("test-marker", ["docs.example.org"], search_cap=1, fetch_cap=2, transport=transport)
        idx, ctx = Index(), RunContext(self.root)
        with bind_run(ctx):
            self.assertEqual(web.expand("Atlas", idx), "web-1")
            self.assertEqual(web.discover("new"), [])
            self.assertEqual(web.expand("  atlas  ", idx), "duplicate_content")
            self.assertEqual(web.expand("more", idx), "fetch_limit")
        self.assertEqual(len(idx.documents), 1)
        self.assertEqual([d[0] for d in transport.log], ["POST", "GET", "GET"])
        self.assertEqual(transport.log[1][1], "https://r.jina.ai/https://docs.example.org/a")
        self.assertNotIn("test-marker", repr(transport.log[1:]))
        self.assertNotIn("test-marker", (ctx.directory/"run.json").read_text(encoding="utf-8"))
        self.assertTrue(all(not entry[2]["allow_redirects"] for entry in transport.log))
        self.assertEqual(ctx.summary()["call_count"], 3)

    def test_untrusted_reader_and_search_errors_stop_without_retry(self):
        for body, error in [(Response("quota", 429), "http_429"), (Response("x"*524289), "too_large"),
                            (Response("{}"), "search_protocol"), (Response("invalid"), "search_json"),
                            (Response('{"organic":[],"credits":9}'), "credit_mismatch")]:
            with self.subTest(error=error):
                transport = FakeTransport(body)
                web = Web("mock", ["example.org"], search_cap=1, fetch_cap=1, transport=transport)
                sdk = SDK(PLAN)
                ctx = RunContext(self.root)
                with self.assertRaisesRegex(ProtocolError, error):
                    Researcher(Index(), model=ResearchModel(sdk), web=web).run("Atlas?", ctx)
                self.assertEqual((len(transport.log), len(sdk.requests)), (1, 1))
                self.assertEqual(ctx.summary()["status"], "stopped")
                self.assertFalse((ctx.directory/"report.json").exists())

    def test_real_execution_path_with_scripted_url_and_sdk(self):
        transport = FakeTransport(Response('{"organic":[{"link":"https://test.org/a"}], "credits":1}'),
                                  Response("Atlas release notes."))
        sdk = SDK(PLAN, note("enough"), finding)
        web = Web("mock", ["test.org"], search_cap=1, fetch_cap=1, transport=transport)
        _, v = run_once("Which Atlas?", index=Index(), model=ResearchModel(sdk), web=web,
                        strategy="adaptive", reads=2, output=self.root)
        self.assertEqual(v.report["evidence"][0]["url"], "https://test.org/a")
        self.assertEqual([c["purpose"] for c in v.ledger["calls"]],
                         ["research_plan", "search", "fetch", "research_review", "main_final"])

    def test_irrelevant_first_hit_reuses_search_without_second_credit(self):
        hits = {"organic": [{"link": "https://test.org/a"}, {"link": "https://test.org/b"}], "credits": 1}
        transport = FakeTransport(Response(json.dumps(hits)), Response("Wind forecast."), Response("Atlas release."))
        web = Web("mock", ["test.org"], search_cap=1, fetch_cap=2, transport=transport)
        sdk = SDK(PLAN, note("enough"), finding)
        _, v = run_once("Which Atlas?", index=Index(), model=ResearchModel(sdk), web=web,
                        strategy="adaptive", reads=2, output=self.root)
        self.assertEqual(v.report["reads"], 1)
        self.assertEqual(v.report["evidence"][0]["url"], "https://test.org/b")
        self.assertEqual([method for method, url, opts in transport.log], ["POST", "GET", "GET"])
        self.assertNotIn("mock", json.dumps(v.report))

    def test_trial_gate_refuses_unapproved_or_repeated_stages(self):
        output = self.root / "trial"
        with patch("builtins.print"), patch("research.trial.provider") as provider, patch("research.trial.load_library",
                return_value=list(docs().documents.values())):
            with self.assertRaises(ValueError):
                run_stage(output, 1, None)
            with self.assertRaises(FileNotFoundError):
                run_stage(output, 2, Decimal("1.10"))
            provider.assert_not_called()
            steps = [PLAN, note("enough"), finding, note("enough"), finding]
            provider.return_value = ResearchModel(SDK(*steps*3))
            self.assertEqual(len(run_stage(output, 1, Decimal("1.10"))), 2)
            with self.assertRaises(FileExistsError):
                run_stage(output, 1, Decimal("1.10"))
            self.assertEqual(len(run_stage(output, 2, Decimal("1.10"))), 4)
            with self.assertRaises(FileExistsError):
                run_stage(output, 2, Decimal("1.10"))
            self.assertEqual(provider.call_count, 2)
