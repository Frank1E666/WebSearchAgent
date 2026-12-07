"""Controlled harness contracts, not real-model quality measurements."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import httpx
from openai import APIStatusError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
with blocked_network():
    from web_eval.harness import ARMS, EvalLimits, PrefixReader, run_case
    from page_reader import PageReader, ReadConfig
    from run_context import Completion, RunContext, RunStopped, bind_run


CASE = {"case_id": "software-fixture", "question": "What code appears in this source?",
        "source_ids": ["fixture"]}
URL = "https://example.invalid/document"
FACT = "The recovery code is 7391."


def tool(name, args):
    return "<tool_call>" + json.dumps({"name": name, "arguments": args}) + "</tool_call>"


def finish(answer="INSUFFICIENT_EVIDENCE", quote=None):
    value = {"answer": answer, "abstain": answer == "INSUFFICIENT_EVIDENCE",
             "citations": [] if quote is None else [{"source_id": "fixture", "quote": quote}]}
    return "<verify>Fixture evidence only.</verify><answer>" + json.dumps(value) + "</answer>"


class Provider:
    """Only visible request text controls extraction; no labels or source files."""
    def __init__(self, main_replies=None):
        self.requests = []
        self.main_replies = iter(main_replies or [tool("visit", {"url": URL, "goal": "recovery code"}), finish()])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        if kwargs["max_retries"] != 0:
            raise AssertionError("hidden SDK retries enabled")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Extract evidence relevant"):
            page = json.loads(messages[1]["content"])["webpage_content"]
            evidence = [{"quote": FACT}] if FACT in page else []
            content = json.dumps({"evidence": evidence, "summary": "Fixture extraction."})
        elif messages[0]["content"].startswith("Preserve evidence_id"):
            content = "Unverified fixture notes; original evidence may be needed."
        else:
            content = next(self.main_replies)
            if callable(content):
                content = content(messages)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                               usage=SimpleNamespace(prompt_tokens=8, completion_tokens=2, total_tokens=10))


class RealWebHarnessTests(unittest.TestCase):
    def test_first_invalid_reader_response_stops_all_arms_without_retry_or_next_chunk(self):
        for arm in ARMS:
            for raw in ('broken JSON', '{"evidence":"bad","summary":"x"}',
                        '{"evidence":[{"quote":"invented text"}],"summary":"x"}'):
                with self.subTest(arm=arm, raw=raw), TemporaryDirectory() as directory, blocked_network():
                    class BadReader(Provider):
                        def create(self, **kwargs):
                            response = super().create(**kwargs)
                            if kwargs["messages"][0]["content"].startswith("Extract evidence relevant"):
                                response.choices[0].message.content = raw
                            return response
                    provider = BadReader()
                    result = run_case(CASE, {"fixture": {"url": URL, "text": FACT * 1000}}, arm,
                                      Path(directory) / "case", model="offline", provider=provider)
                    self.assertEqual(len(provider.requests), 2)
                    self.assertEqual(result["runtime"]["stop_reason"], "reader_protocol_error")
                    self.assertEqual(result["execution_audit"]["checked_urls"], [])
                    page = json.loads(Path(result["page_result_paths"][0]).read_text(encoding="utf-8"))
                    self.assertEqual(page["requests"][0]["raw"], raw)
                    self.assertEqual(len(page["requests"]), 1)
                    self.assertEqual(page["coverage"]["failed_chunks"], [page["requests"][0]["chunk_id"]])

    def test_empty_main_and_scratchpad_stop_without_repair_and_preserve_raw(self):
        for purpose in ("main", "scratchpad"):
            with self.subTest(purpose=purpose), TemporaryDirectory() as directory, blocked_network():
                class EmptyProvider(Provider):
                    def create(self, **kwargs):
                        response = super().create(**kwargs)
                        system = kwargs["messages"][0]["content"]
                        if ((purpose == "main" and len(self.requests) == 1) or
                                (purpose == "scratchpad" and system.startswith("Preserve evidence_id"))):
                            response.choices[0].message.content = ""
                        return response
                urls = [URL + str(i) for i in range(3)]
                provider = EmptyProvider([tool("visit", {"url": url, "goal": "recovery code"}) for url in urls])
                sources = {"fixture" + str(i): {"url": url, "text": FACT} for i, url in enumerate(urls)}
                result = run_case(dict(CASE, source_ids=list(sources)), sources, "chunk",
                                  Path(directory) / "case", model="offline", provider=provider)
                self.assertEqual(len(provider.requests), 1 if purpose == "main" else 7)
                self.assertEqual(result["runtime"]["stop_reason"], "empty_model_response")
                anomaly = json.loads((Path(result["runtime"]["result_path"]).parent / "model_response_anomaly.json").read_text(encoding="utf-8"))
                self.assertEqual(anomaly["raw"], "")
                self.assertEqual(anomaly["purpose"], purpose)

    def test_malformed_usage_fields_block_next_request(self):
        for field, value in (("prompt_tokens", None), ("completion_tokens", None),
                             ("prompt_tokens", -1), ("completion_tokens", True),
                             ("total_tokens", -2), ("total_tokens", 9)):
            with self.subTest(field=field, value=value), TemporaryDirectory() as directory, blocked_network():
                class BadUsage(Provider):
                    def create(self, **kwargs):
                        response = super().create(**kwargs)
                        setattr(response.usage, field, value)
                        return response
                provider = BadUsage()
                result = run_case(CASE, {"fixture": {"url": URL, "text": FACT}}, "chunk",
                                  Path(directory) / "case", model="offline", provider=provider)
                self.assertEqual(len(provider.requests), 1)
                self.assertEqual(result["runtime"]["stop_reason"], "usage_accounting_requires_review")
                anomaly = json.loads((Path(result["runtime"]["result_path"]).parent / "model_response_anomaly.json").read_text(encoding="utf-8"))
                self.assertEqual(anomaly["provider_usage"][field], value)

    def test_usage_anomaly_blocks_next_call_inside_same_trial(self):
        for fault, calls in (("missing_main_usage", 1), ("excess_output", 2), ("excess_bytes", 2)):
            with self.subTest(fault=fault), TemporaryDirectory() as directory, blocked_network():
                class AnomalousProvider(Provider):
                    def create(self, **kwargs):
                        response = super().create(**kwargs)
                        if fault == "missing_main_usage" and len(self.requests) == 1:
                            response.usage = None
                        if kwargs["messages"][0]["content"].startswith("Extract evidence relevant"):
                            if fault == "excess_output":
                                response.usage.completion_tokens = 1025
                                response.usage.total_tokens = 1033
                            elif fault == "excess_bytes":
                                response.choices[0].message.content = json.dumps({
                                    "evidence": [{"quote": FACT}], "summary": "x" * 17000})
                        return response
                provider = AnomalousProvider([tool("visit", {"url": URL, "goal": "recovery code"}), finish("7391", FACT)])
                result = run_case(CASE, {"fixture": {"url": URL, "text": FACT}}, "chunk",
                                  Path(directory) / "case", model="offline", provider=provider)
                self.assertEqual(len(provider.requests), calls)
                self.assertEqual(result["answer_origin"], "executor")
                self.assertEqual(result["execution_status"], "stopped")
                if calls == 2:
                    page = json.loads(Path(result["page_result_paths"][0]).read_text(encoding="utf-8"))
                    self.assertEqual(page["evidence"][0]["quote"], FACT)
                    expected = {"evidence": [{"quote": FACT}],
                                "summary": "x" * 17000 if fault == "excess_bytes" else "Fixture extraction."}
                    self.assertEqual(page["requests"][0]["raw"], json.dumps(expected))
                else:
                    self.assertIn("<tool_call>", result["raw_result"]["messages"][-1]["content"])

    def test_prefix_does_not_overwrite_response_limit_with_unread_suffix(self):
        for limit, reason in (({"max_output_bytes": 1}, "response_over_byte_limit"),
                              ({"max_output_tokens": 1}, "response_over_provider_token_limit")):
            with self.subTest(reason=reason), TemporaryDirectory() as directory:
                reader = PrefixReader(len, lambda messages: Completion(
                    '{"evidence":[],"summary":"none"}', {"completion_tokens": 2}),
                    Path(directory), ReadConfig(max_input_units=800, **limit))
                result = reader.read(URL, "find code", "Background text. " * 600)
                self.assertTrue(result["policy_unread_suffix"])
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["stop_reason"], reason)

    def test_reader_and_scratchpad_api_errors_propagate_without_retry(self):
        for purpose in ("visit", "scratchpad"):
            with self.subTest(purpose=purpose), TemporaryDirectory() as directory, blocked_network():
                class FailingProvider(Provider):
                    def create(self, **kwargs):
                        system = kwargs["messages"][0]["content"]
                        fail = (purpose == "visit" and system.startswith("Extract evidence relevant")
                                or purpose == "scratchpad" and system.startswith("Preserve evidence_id"))
                        if fail:
                            self.requests.append(deepcopy(kwargs))
                            response = httpx.Response(503, request=httpx.Request("POST", "https://example.invalid"))
                            raise APIStatusError("fixture provider failure", response=response, body=None)
                        return super().create(**kwargs)
                # Reach Scratchpad with different pages; repeating one successful
                # Visit now intentionally stops before that third summarization.
                urls = [URL + str(i) for i in range(3)]
                provider = FailingProvider([tool("visit", {"url": url, "goal": "recovery code"}) for url in urls])
                sources = {"fixture" + str(i): {"url": url, "title": "Fixture", "text": FACT}
                           for i, url in enumerate(urls)}
                output = Path(directory) / purpose
                with self.assertRaises(APIStatusError):
                    run_case(dict(CASE, source_ids=list(sources)), sources, "chunk", output,
                             model="offline", provider=provider)
                expected_calls = 2 if purpose == "visit" else 7
                self.assertEqual(len(provider.requests), expected_calls)
                path, = (output / "runtime").glob("*/run.json")
                ledger = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(ledger["call_count"], expected_calls)
                self.assertEqual(ledger["status"], "failed")
                self.assertEqual(ledger["calls"][-1]["error_type"], "APIStatusError")

    def test_rejects_annotations_and_live_calls_before_creating_output(self):
        with TemporaryDirectory() as directory, blocked_network():
            path = Path(directory) / "never"
            with self.assertRaisesRegex(ValueError, "annotations"):
                run_case(dict(CASE, reference_answer="SECRET_GOLD"), {}, "chunk", path,
                         model="offline", provider=Provider())
            with self.assertRaisesRegex(ValueError, "allow_live"):
                run_case(CASE, {}, "chunk", path, model="offline")
            self.assertFalse(path.exists())

    def test_prefix_preserves_whole_snapshot_but_marks_unread_suffix(self):
        text = "Ordinary introduction. " * 170 + FACT
        generated = []
        def extract(messages):
            generated.append(messages)
            page = json.loads(messages[1]["content"])["webpage_content"]
            return json.dumps({"evidence": [{"quote": page[:20]}], "summary": "Fixture."})
        with TemporaryDirectory() as directory, blocked_network():
            config = ReadConfig(max_input_units=1600, max_output_tokens=500, retries_per_chunk=0)
            reader = PrefixReader(lambda s: len(s.encode()), extract, Path(directory), config)
            result = reader.read(URL, "recovery code", text)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["coverage"]["total_chars"], len(text))
            self.assertLess(result["coverage"]["checked_chars"], len(text))
            self.assertEqual(result["coverage"]["unread_chunks"], [1])
            self.assertEqual(Path(result["snapshot_path"]).read_text(encoding="utf-8"), text)
            self.assertEqual(result["snapshot_sha256"], hashlib.sha256(text.encode()).hexdigest())
            self.assertEqual(len(generated), 1)
            self.assertNotIn(FACT, json.loads(generated[0][1]["content"])["webpage_content"])

    def test_three_arms_share_limits_and_only_chunk_reads_late_fact(self):
        sources = {"fixture": {"url": URL, "title": "Software fixture", "text": "Intro. " * 650 + FACT,
                               "reference_answer": "PRIVATE_ANNOTATION_NEVER_VISIBLE"}}
        limits = replace(EvalLimits(), input_units=1600, reader_total_units=20000)
        with TemporaryDirectory() as directory, blocked_network():
            records = {}
            for arm in ARMS:
                provider = Provider()
                records[arm] = run_case(CASE, sources, arm, Path(directory) / arm,
                                        model="offline", limits=limits, provider=provider)
                self.assertNotIn("PRIVATE_ANNOTATION", json.dumps(provider.requests))
                self.assertEqual({r["model"] for r in provider.requests}, {"offline"})
                self.assertEqual({r["temperature"] for r in provider.requests}, {0})
                self.assertEqual(records[arm]["runtime"]["call_count"], len(provider.requests))
                for request in provider.requests:
                    if request["messages"][0]["content"].startswith("Extract evidence relevant"):
                        self.assertEqual(request["messages"][0], PageReader.messages("", 0, "")[0])
                        self.assertEqual(request["max_tokens"], limits.reader_output_tokens)
                        self.assertLessEqual(sum(len(m["content"].encode()) for m in request["messages"]) + 32,
                                             limits.input_units)
                for path in records[arm]["page_result_paths"]:
                    page = json.loads(Path(path).read_text(encoding="utf-8"))
                    self.assertEqual(page["source_kind"], "frozen_official_document_text")
            self.assertEqual(len(records["prefix"]["extracted_evidence"]), 0)
            self.assertTrue(any(e["quote"] == FACT for e in records["chunk"]["extracted_evidence"]))
            self.assertEqual(records["prefix"]["limits"], records["chunk_recall"]["limits"])

    def test_prefix_interruption_keeps_stop_reason_and_unread_suffix(self):
        text = "Introduction. " * 650 + FACT
        with TemporaryDirectory() as directory, blocked_network():
            context = RunContext(Path(directory) / "run")
            def cancelled(messages):
                context.cancel("fixture_cancelled")
                context.check()
            reader = PrefixReader(lambda s: len(s.encode()), cancelled,
                                  Path(directory) / "pages", ReadConfig(max_input_units=1600))
            with bind_run(context), self.assertRaises(RunStopped):
                reader.read(URL, "recovery code", text)
            path, = (Path(directory) / "pages").rglob("result.json")
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "interrupted")
            self.assertEqual(saved["stop_reason"], "fixture_cancelled")
            self.assertEqual(saved["coverage"]["unread_chunks"], [0, 1])
            self.assertEqual(saved["coverage"]["checked_chars"], 0)
            self.assertEqual(saved["chunks"][-1]["end"], len(text))

    def test_compaction_and_recall_use_are_observed_not_assumed(self):
        def choose_id(messages):
            data = messages[-1]["content"].split("<tool_response>\n")[1].split("\n</tool_response>")[0]
            evidence_id = json.loads(data)["evidence"][0]["evidence_id"]
            return tool("recall", {"evidence_id": evidence_id})
        outputs = [tool("visit", {"url": URL, "goal": "recovery code"})]
        other_urls = [URL + f"/neutral-{i}" for i in range(5)]
        outputs += [tool("visit", {"url": url, "goal": "recovery code"}) for url in other_urls]
        outputs += [tool("recall", {}), choose_id, finish("7391", FACT)]
        source = {"fixture": {"url": URL, "text": FACT, "retrieved_at": "2026-12-07T00:00:00Z"}}
        source.update({f"neutral-{i}": {"url": url, "text": "Neutral background without the code."}
                       for i, url in enumerate(other_urls)})
        with TemporaryDirectory() as directory, blocked_network():
            provider = Provider(outputs)
            result = run_case(dict(CASE, source_ids=list(source)), source, "chunk_recall", Path(directory) / "case",
                              model="offline", provider=provider)
            self.assertTrue(result["history_compacted"])
            self.assertEqual(result["recall_call_count"], 2)
            self.assertIn(FACT, provider.requests[-1]["messages"][-1]["content"])
            page = json.loads(Path(result["page_result_paths"][0]).read_text(encoding="utf-8"))
            self.assertEqual(page["fetched_at"], "2026-12-07T00:00:00Z")

    def test_disabled_recall_and_external_url_cannot_access_data(self):
        outputs = [tool("recall", {})]
        provider = Provider(outputs)
        with TemporaryDirectory() as directory, blocked_network():
            result = run_case(CASE, {"fixture": {"url": URL, "text": FACT}}, "chunk",
                              Path(directory) / "case", model="offline", provider=provider)
            self.assertEqual(result["recall_call_count"], 0)
            self.assertEqual(result["tool_events"], [])
            self.assertEqual(result["runtime"]["stop_reason"], "invalid_action")
            self.assertEqual(result["page_result_paths"], [])
            first = provider.requests[0]["messages"]
            self.assertNotIn("recall", first[0]["content"])
            self.assertNotIn("recall", first[1]["content"])
        with TemporaryDirectory() as directory, blocked_network():
            provider = Provider([tool("visit", {"url": "https://outside.invalid/", "goal": "x"}), finish()])
            result = run_case(CASE, {"fixture": {"url": URL, "text": FACT}}, "chunk",
                              Path(directory) / "case", model="offline", provider=provider)
            self.assertEqual(result["page_result_paths"], [])
            self.assertEqual(len(provider.requests), 1)
            self.assertIn("source outside this case", result["raw_result"]["messages"][-1]["content"])
            self.assertEqual(result["runtime"]["stop_reason"], "tool_protocol_error")

    def test_parse_failure_is_not_scored_as_abstention_and_output_is_not_overwritten(self):
        provider = Provider(["<verify>Fixture.</verify><answer>not-json</answer>"])
        with TemporaryDirectory() as directory, blocked_network():
            path = Path(directory) / "case"
            sources = {"fixture": {"url": URL, "text": FACT}}
            result = run_case(CASE, sources, "chunk", path, model="offline", provider=provider)
            self.assertEqual(result["answer_origin"], "executor")
            self.assertIsNone(result["parse_error"])
            self.assertEqual(result["runtime"]["stop_reason"], "final_answer_rejected")
            self.assertEqual(result["final_answer_validation"]["reason"], "final_answer_not_json")
            with self.assertRaises(FileExistsError):
                run_case(CASE, sources, "chunk", path, model="offline", provider=Provider())

    def test_chunk_and_recall_arm_same_behavior_when_no_recall_is_requested(self):
        with TemporaryDirectory() as directory, blocked_network():
            sources = {"fixture": {"url": URL, "text": FACT}}
            outputs = [tool("visit", {"url": URL, "goal": "recovery code"}), finish("7391", FACT)]
            records = [run_case(CASE, sources, arm, Path(directory) / arm,
                                model="offline", provider=Provider(outputs))
                       for arm in ("chunk", "chunk_recall")]
            self.assertEqual(records[0]["prediction"], records[1]["prediction"])
            self.assertTrue(all(r["recall_call_count"] == 0 for r in records))
            self.assertTrue(all(not r["history_compacted"] for r in records))


if __name__ == "__main__":
    unittest.main()
