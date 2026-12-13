"""Regression checks for the interrupted frame-02 run. Scripted suffixes are separate tests."""
import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from replay_research_failure import FIXTURE, replay
from research.agent import Researcher, build_tasks, save_json
from research.audit import verify
from research.policy import (FINDING_CHARS, MAX_FINDINGS, NOTE_CHARS, QUERY_CHARS, READ, WRITE,
                             ProtocolError, ResearchModel, parse_findings, parse_note, parse_plan)
from research.report import export
from research.retrieval import Chunk, Index
from research.sources import Document, digest, read_json
from research.trial import run_stage
from run_context import RunContext
from test_research_execution import SDK, PLAN, finding, note


class RecordedOutputTests(TestCase):
    def test_recorded_prefix_reaches_both_labels_without_fabricating_a_report(self):
        with TemporaryDirectory() as tmp:
            receipt = replay(Path(tmp) / "plan")
            self.assertEqual(receipt["stop"], "end_of_recording")
            self.assertEqual(receipt["recorded_outputs"], 3)
            self.assertEqual(receipt["stored_label_hits"], 2)
            self.assertEqual(receipt["original_coordinate_spans"],
                             [["langgraph", 1742, 2227], ["pydantic", 8922, 9433]])
            self.assertEqual(receipt["local_status"], ["more", "more", "pending", "pending"])
            self.assertEqual(receipt["note_flags"], ["note_too_long"])
            self.assertFalse(list(Path(tmp).rglob("report.json")))

    def test_fixed_outputs_as_adaptive_fault_injection(self):
        with TemporaryDirectory() as tmp:
            receipt = replay(Path(tmp) / "injection", strategy="adaptive")
            self.assertEqual(receipt["blocked_rewrites"], ["sibling_topic", "sibling_topic"])
            self.assertEqual(receipt["paired_scores"], 0)
            self.assertEqual(receipt["stored_label_hits"], 2)

    def test_real_reply_and_one_character_boundary(self):
        self.assertEqual(digest(FIXTURE.read_bytes()), "e4851f05adb65c307dcfcbd4b068f0c1dc05c02c05fad58ca2ea98d1ccf68b4d")
        raw = json.loads(read_json(FIXTURE)["calls"][2]["content"])
        self.assertEqual((len(raw["note"]), raw["select"], raw["status"]), (359, [5], "more"))
        for n in [339, 340, 341, 359]:
            with self.subTest(n=n):
                item = raw | {"note": raw["note"][:n]}
                parsed = parse_note(item, 5)
                self.assertEqual((parsed.select, parsed.status, parsed.next_query), ((5,), "more", raw["next_query"]))
                self.assertEqual(parsed.note, item["note"].strip() if n <= NOTE_CHARS else "")
                self.assertEqual(parsed.omitted_chars, 0 if n <= NOTE_CHARS else n)
        self.assertIn(str(NOTE_CHARS), READ)
        self.assertIn(str(QUERY_CHARS), READ)

    def test_chinese_characters_use_the_same_boundary(self):
        data = note("enough")
        for n in (340, 341):
            decision = parse_note(data | {"note": "原"*n}, 1)
            self.assertEqual(decision.omitted_chars, n if n > 340 else 0)

    def test_writer_limits_are_visible_and_its_claims_are_never_truncated(self):
        self.assertIn(str(FINDING_CHARS), WRITE)
        self.assertIn(str(MAX_FINDINGS), WRITE)
        row = {"text": "字" * FINDING_CHARS, "evidence_ids": ["ev_test"]}
        self.assertEqual(parse_findings({"findings": [row]}, {"ev_test"}), [row])
        for bad in [[row | {"text": row["text"] + "外"}], [row] * (MAX_FINDINGS + 1)]:
            with self.assertRaises(ProtocolError):
                parse_findings({"findings": bad}, {"ev_test"})

    def test_control_errors_cannot_be_downgraded_to_note_warnings(self):
        valid = note("more", "Atlas details") | {"note": "a" * 359}
        for bad, reason in [({"status": "done"}, "invalid_status"), ({"status": "enough"}, "unsupported_completion"),
                            ({"next_query": " "}, "invalid_followup"), ({"next_query": "b"*161}, "invalid_followup"),
                            ({"note": []}, "invalid_note"), ({"note": " "}, "invalid_note"),
                            ({"select": [], "status": "conflict"}, "conflict_without_evidence"),
                            ({"select": [], "status": "enough", "next_query": ""}, "unsupported_completion"),
                            ({"other": 1}, "unexpected_fields")]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ProtocolError, reason):
                parse_note(valid | bad, 2)
        for ids in [[0], [3], [-1], [1.0], [True], [1, 1], ["1"], [1, 2, 3]]:
            with self.subTest(ids=ids), self.assertRaisesRegex(ProtocolError, "invalid_segment_selection"):
                parse_note(valid | {"select": ids}, 2)

    def test_duplicate_query_or_too_many_goals(self):
        with self.assertRaisesRegex(ProtocolError, "duplicate_task"):
            parse_plan({"tasks": [*PLAN["tasks"], {"goal": "A different goal", "query": "  aTLas  "}]})
        with self.assertRaisesRegex(ProtocolError, "task_count"):
            parse_plan(PAIR, max_tasks=1)


PAIR = {"tasks": [{"goal": "What is Atlas?", "query": "Atlas"},
                  {"goal": "How does Orion work?", "query": "Orion"}]}
QUESTION = "What is Atlas? How does Orion work?"


class ObservationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def go(self, *steps, strategy="adaptive", question=QUESTION, reads=4):
        index = Index([Document(str(i), text, f"https://example.org/{i}", text)
                       for i, text in enumerate(["Atlas is a star.", "Orion is visible.", "Atlas looks blue.",
                                                "Orion has a belt.", "Beacon emits light."])])
        self.client = SDK(*steps)
        self.ctx = RunContext(self.root)
        self.path = self.ctx.directory
        agent = Researcher(index, strategy=strategy, reads=reads, model=ResearchModel(self.client))
        agent.run(question, self.ctx)
        return export(self.path).report

    def events(self):
        return [json.loads(line) for line in (self.path / "events.jsonl").read_bytes().splitlines()]

    def test_notes_are_never_authority_and_dont_leak_to_next_requests(self):
        long = "NEVER_FORWARD" * 30
        result = self.go(PLAN, note("more", "Beacon") | {"note": long}, note("enough"), finding)
        writer = self.client.requests[-1]
        second_read = self.client.requests[2]
        self.assertEqual(self.client.requests[0]["max_tasks"], 4)
        self.assertEqual(set(second_read), {"goal", "query", "previous_evidence", "source", "segments"})
        self.assertEqual(second_read["previous_evidence"], [result["evidence"][0]["quote"]])
        self.assertEqual(len(writer["evidence"]), 2)
        self.assertNotIn(long, json.dumps(self.client.requests))
        self.assertNotIn(long, json.dumps(result))
        self.assertTrue(any(long in p.read_text(encoding="utf-8") for p in self.path.glob("model_responses/*.json")))
        for ext in ["md", "html"]:
            self.assertIn("备注超限", (self.path/f"report.{ext}").read_text(encoding="utf-8"))

    def test_bad_control_is_quarantined_and_previous_evidence_survives(self):
        with self.assertRaisesRegex(ProtocolError, "invalid_status"):
            self.go(PAIR, note("enough"), note("wrong") | {"note": "x"*359}, finding)
        events = self.events()
        self.assertEqual([e["action"] for e in events[-2:]], ["rejected_observation", "stop"])
        rejected = events[-2]
        self.assertNotIn("evidence_ids", rejected)
        item, = rejected["candidates"]
        path = self.path / "snapshots" / (rejected["sha256"]+".txt")
        self.assertEqual(path.read_text()[item["start"]:item["end"]], "Orion is visible.")
        entry, = read_json(self.path/"evidence.json")["evidence"].values()
        self.assertEqual(entry["preview"], "Atlas is a star.")
        self.assertEqual(self.ctx.summary()["call_count"], 3)
        self.assertFalse((self.path/"report.json").exists())

    def test_invalid_segment_cannot_create_a_candidate_or_an_id(self):
        with self.assertRaisesRegex(ProtocolError, "invalid_segment_selection"):
            self.go(PLAN, note("enough", select=[999]))
        self.assertFalse((self.path/"evidence.json").exists())
        self.assertFalse(any("candidates" in e for e in self.events()))
        self.assertEqual(self.ctx.summary()["call_count"], 2)

    def test_duplicate_json_keys_must_stop_before_registration(self):
        with self.assertRaisesRegex(ProtocolError, "duplicate_json_field"):
            self.go(PLAN, '{"status":"more","status":"enough","select":[1],"note":"ok","next_query":""}')
        self.assertFalse((self.path/"evidence.json").exists())

    def test_completed_goal_is_never_scheduled_again_in_either_arm(self):
        for strategy in ("plan", "adaptive"):
            with self.subTest(strategy=strategy):
                r = self.go(PAIR, note("enough"), note("more", "Orion belt"), note("enough"), finding,
                            strategy=strategy)
                self.assertEqual([e["task"] for e in r["events"] if e["action"] == "read"], ["T1", "T2", "T2"])
                self.assertEqual(r["stop"], "all_goals_answered")
                self.assertEqual(r["reads"], 3)
                self.assertEqual(self.client.requests[3]["previous_evidence"], ["Orion is visible."])
                self.assertNotIn("Atlas", json.dumps(self.client.requests[3]))

    def test_foreign_rewrite_keeps_own_query_and_never_reopens_completed_goal(self):
        r = self.go(PAIR, note("enough"), note("more", "Atlas details"), note("enough"), finding)
        self.assertEqual(self.client.requests[3]["query"], "Orion")
        block, = [e for e in r["events"] if e["action"]=="rewrite_blocked"]
        self.assertEqual((block["reason"], block["task"]), ("sibling_topic", "T2"))
        self.assertEqual(r["tasks"][0]["attempts"], 1)
        self.assertIn("跨子任务", (self.path/"report.html").read_text(encoding="utf-8"))

    def test_repeated_query_cycle_and_unseen_entity(self):
        task, = build_tasks("What is Atlas?", [("Atlas", "Atlas")])
        self.assertIsNone(task.rewrite("Beacon journal"))
        self.assertEqual(task.rewrite("  ATLAS "), "repeated_query")
        self.assertEqual(task.query, "Beacon journal")
        self.assertEqual(task.rewrite("Beacon     JOURNAL"), "repeated_query")

    def test_conflict_is_unresolved_even_after_confident_followup(self):
        r = self.go(PLAN, note("conflict", "Beacon"), note("enough"), finding)
        self.assertEqual(r["tasks"][0]["status"], "conflict_pending")
        self.assertEqual(r["gaps"], ["T1"])
        self.assertEqual(r["status"], "partial")

    def test_original_and_registered_control_fields_must_match(self):
        self.go(PLAN, note("enough"), finding)
        review = read_json(self.path/"run.json")["calls"][1]
        p = Path(review["response_path"])
        raw = read_json(p)
        raw["response"]["choices"][0]["message"]["content"] = json.dumps(note("more", "Beacon"))
        save_json(p, raw)
        with self.assertRaisesRegex(ValueError, "review_response_changed"):
            verify(self.path)

    def test_one_task_cannot_claim_another_tasks_evidence(self):
        r = self.go(PAIR, note("enough"), note("enough"), finding)
        r["tasks"][0]["evidence_ids"].extend(r["tasks"][1]["evidence_ids"])
        save_json(self.path / "report.json", r)
        with self.assertRaisesRegex(ValueError, "task_evidence_mismatch"):
            verify(self.path)

    def test_same_span_in_overlapping_windows_has_one_card_and_two_owners(self):
        shared = "Atlas and Orion are related. "
        text = "a" * 520 + shared + "b" * 520
        doc = Document("shared", "Article", "https://example.org/shared", text)
        windows = [Chunk(doc, 0, 520 + len(shared), {}), Chunk(doc, 520, 520 + len(shared), {})]
        with patch.object(Index, "next_read", side_effect=[(chunk, None) for chunk in windows]):
            sdk = SDK(PAIR, note("enough", select=[2]), note("enough"), finding)
            ctx = RunContext(self.root)
            agent = Researcher(Index([doc]), model=ResearchModel(sdk))
            agent.run(QUESTION, ctx)
        result = verify(ctx.directory).report
        entry, = sdk.requests[-1]["evidence"]
        self.assertEqual((entry["quote"], entry["tasks"]), (shared, ["T1", "T2"]))
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(result["gaps"], [])

    def test_receipt_matches_two_component_usage_and_rejects_changed_total(self):
        self.go(PLAN, note("enough"), finding)
        p = Path(read_json(self.path/"run.json")["calls"][1]["response_path"])
        raw = read_json(p)
        total = raw["response"]["usage"].pop("total_tokens")
        save_json(p, raw)
        verify(self.path)
        raw["response"]["usage"]["total_tokens"] = total + 1
        save_json(p, raw)
        with self.assertRaisesRegex(ValueError, "model_usage_changed"):
            verify(self.path)

    def test_reviewer_must_have_seen_the_current_task_only(self):
        self.go(PAIR, note("enough"), note("enough"), finding)
        review = read_json(self.path/"run.json")["calls"][2]
        p = Path(review["response_path"])
        raw = read_json(p)
        message = raw["request"]["messages"][1]
        message["content"] = json.dumps(json.loads(message["content"]) | {"question": QUESTION})
        save_json(p, raw)
        with self.assertRaisesRegex(ValueError, "review_request_changed"):
            verify(self.path)

    def test_bad_index_span_denies_reexport(self):
        self.go(PLAN, note("enough"), finding)
        index = read_json(self.path/"evidence.json")
        next(iter(index["evidence"].values()))["end"] -= 1
        save_json(self.path/"evidence.json", index)
        with self.assertRaisesRegex(ValueError, "store_span_changed"):
            verify(self.path)

    def test_no_progress_is_local_and_does_not_kill_another_task(self):
        r = self.go(PAIR, note("more", "Atlas star", []), note("more", "Orion belt"),
                    note("more", "Atlas light", []), note("enough"), finding, strategy="plan")
        self.assertEqual([t["status"] for t in r["tasks"]], ["stalled", "enough"])
        self.assertEqual(r["gaps"], ["T1"])
        self.assertEqual([x["tasks"] for x in self.client.requests[-1]["evidence"]], [["T2"], ["T2"]])


class TrialTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "pilot"
        self.case = self.root / "stage1/frame-02"
        library = [Document(str(i), "Article", f"https://example.org/{i}", f"Atlas observation {i}.")
                   for i in range(4)]
        loaders = patch("research.trial.load_library", return_value=library)
        self.addCleanup(loaders.stop)
        loaders.start()
        quiet = patch("builtins.print")
        self.addCleanup(quiet.stop)
        quiet.start()

    def test_one_plan_two_isolated_readers_and_cumulative_budget(self):
        reads = [note("more", f"Atlas term{i}") for i in range(3)] + [note("enough"), finding]
        sdk = SDK(PLAN, *reads, *reads)
        with patch("research.trial.provider", return_value=ResearchModel(sdk)) as provider:
            with self.assertRaises(ValueError):
                run_stage(self.root, 1, Decimal("0.33479"))
            provider.assert_not_called()
            self.assertFalse(self.root.exists())
            rows = run_stage(self.root, 1, Decimal("0.3348"))
            self.assertEqual(len(sdk.requests), 11)
            self.assertEqual([r["calls"] for r in rows], [5, 5])
            self.assertEqual(sdk.requests[1], sdk.requests[6])
            self.assertEqual(sdk.requests[6]["previous_evidence"], [])
            self.assertEqual(len({r["run_id"] for r in rows}), 2)
            left, right = [{e["evidence_id"] for e in sdk.requests[i]["evidence"]} for i in (5, 10)]
            self.assertEqual((len(left), len(right), left & right), (4, 4, set()))
            planner = read_json(self.case/"planning.json")
            self.assertEqual(planner["calls"], 1)
            self.assertEqual(sum(r["tokens"] for r in [planner, *rows]), 11*120)
            for arm in ("plan", "adaptive"):
                run = read_json(next((self.case / arm).rglob("run.json")))
                self.assertEqual(run["limits"], {"max_calls": 5, "max_tokens_estimate": 60000, "timeout_seconds": 150})
            with self.assertRaises(ValueError):
                run_stage(self.root, 2, Decimal("1.00439"))
            self.assertEqual(provider.call_count, 1)
            self.assertFalse((self.root / "stage2").exists())

    def test_tampered_shared_plan_stops_before_the_next_stage(self):
        sdk = SDK(PLAN, note("enough"), finding, note("enough"), finding)
        with patch("research.trial.provider", return_value=ResearchModel(sdk)) as provider:
            run_stage(self.root, 1, Decimal(".35"))
            p = next((self.case / "planner").glob("*/model_responses/*.json"))
            raw = read_json(p)
            raw["response"]["choices"][0]["message"]["content"] = json.dumps(
                {"tasks":[{"goal":"Something else", "query":"Changed"}]})
            save_json(p, raw)
            with self.assertRaisesRegex(ValueError, "first_stage_plan_changed"):
                run_stage(self.root, 2, Decimal("1.0044"))
            self.assertEqual(provider.call_count, 1)

    def test_partial_first_pair_never_unlocks_second_stage(self):
        sdk = SDK(PLAN, *[note("more", "Atlas")]*4, finding, note("enough"), finding)
        with patch("research.trial.provider", return_value=ResearchModel(sdk)) as provider:
            rows = run_stage(self.root, 1, Decimal(".35"))
            self.assertEqual([r["status"] for r in rows], ["partial", "draft"])
            with self.assertRaisesRegex(ValueError, "first_stage_incomplete"):
                run_stage(self.root, 2, Decimal("1.05"))
            self.assertEqual(provider.call_count, 1)

    def test_invalid_plan_stops_without_any_reader_and_keeps_receipt(self):
        sdk = SDK({"tasks": []})
        with patch("research.trial.provider", return_value=ResearchModel(sdk)):
            with self.assertRaisesRegex(ProtocolError, "task_count"):
                run_stage(self.root, 1, Decimal(".35"))
        self.assertEqual(len(sdk.requests), 1)
        self.assertFalse((self.case/"plan").exists())
        run = read_json(next((self.case/"planner").rglob("run.json")))
        self.assertEqual((run["status"], run["stop_reason"]), ("stopped", "task_count"))
