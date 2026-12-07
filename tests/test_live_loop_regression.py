"""Offline replay of the archived prefix loop; no provider or web requests.

The s1 archive predates checked_ranges. The fixture derives that metadata from
its processed chunks without editing the archive or adding unseen page text.
Scripted main requests measure executor control flow, not model accuracy/cost.
"""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from offline_test_support import blocked_network
from archive_paths import archived_artifact_path
with blocked_network():
    import react_agent
    from progress_tracker import VisitProgress
    from run_context import Completion, RunContext, current_run


ARCHIVE = ROOT / "artifacts/rwp1207/s1/runs/webdev_001__prefix"


def page(ranges=None, *, url="https://example.invalid/a", version="snapshot-a", evidence=()):
    return {"url": url, "snapshot_sha256": version, "status": "partial",
            "coverage": {"checked_ranges": [[0, 10]] if ranges is None else ranges},
            "evidence": list(evidence)}


class VisitProgressTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "progress.jsonl"
        self.progress = VisitProgress(self.path)

    def observe(self, payload):
        return self.progress.observe(json.dumps(payload))

    def test_goal_and_chunk_boundaries_do_not_create_progress(self):
        first = page([[0, 10], [10, 20]])
        first["goal"] = "Find A"
        self.assertFalse(self.observe(first))
        duplicate = page([[0, 20]])
        duplicate["goal"] = "Find B using another wording"
        self.assertFalse(self.observe(duplicate))
        duplicate["goal"] = "Find C; please try again"
        self.assertTrue(self.observe(duplicate))
        events = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([e["decision"] for e in events], ["progress", "no_progress", "no_progress"])
        self.assertEqual(events[-1]["stop_reason"], "no_progress")

    def test_new_ranges_new_evidence_or_new_versions_reset_streak(self):
        for changed in (
            page([[8, 20]]),
            page(evidence=[{"start": 2, "end": 6, "quote": "fact"}]),
            page(version="snapshot-b"),
        ):
            with self.subTest(changed=changed):
                self.progress = VisitProgress(self.path)
                self.assertFalse(self.observe(page()))
                self.assertFalse(self.observe(page()))
                self.assertFalse(self.observe(changed))
                self.assertEqual(self.progress.streak, 0)
                self.assertFalse(self.observe(changed))
                self.assertTrue(self.observe(changed))

    def test_coverage_accumulates_across_calls_instead_of_comparing_last_call(self):
        self.assertFalse(self.observe(page([[0, 10]])))
        self.assertFalse(self.observe(page([[10, 20]])))
        self.assertFalse(self.observe(page([[0, 10]])))
        self.assertTrue(self.observe(page([[10, 20]])))
        self.assertEqual(self.progress.seen[("https://example.invalid/a", "snapshot-a")]["ranges"], [[0, 20]])

    def test_multi_page_new_source_is_progress_then_all_repeats_stop(self):
        self.assertFalse(self.observe(page()))
        payload = {"pages": [page(), page(url="https://example.invalid/b")]}
        self.assertFalse(self.observe(payload))
        self.assertFalse(self.observe(payload))
        self.assertTrue(self.observe(payload))

    def test_failures_unread_and_legacy_unknown_coverage_are_not_successes(self):
        for unknown in (page([]), {**page(), "status": "failed"},
                        {"status": "error", "url": "https://example.invalid/a"},
                        {"status": "partial", "coverage": {"checked_chars": 10}}):
            with self.subTest(unknown=unknown):
                self.progress = VisitProgress(self.path)
                self.observe(page())
                self.observe(page())
                self.assertFalse(self.observe(unknown))
                self.assertEqual(self.progress.streak, 0)
        self.assertFalse(self.progress.observe("Error fetching page"))


class LivePrefixLoopRegression(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(blocked_network())
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.record = json.loads((ARCHIVE / "record.json").read_text(encoding="utf-8"))
        self.pages = []
        for recorded_path in self.record["page_result_paths"]:
            original = json.loads(archived_artifact_path(recorded_path).read_text(encoding="utf-8"))
            # Only expose measured ranges from processed archive chunks.
            visible = {key: deepcopy(original[key]) for key in (
                "url", "snapshot_sha256", "status", "coverage", "evidence", "goal")}
            visible["coverage"]["checked_ranges"] = [
                [chunk["start"], chunk["end"]] for chunk in original["chunks"]
                if chunk["status"] == "processed"]
            self.pages.append(visible)

    def replay(self, *, detect=True):
        context = RunContext(self.root, max_calls=24, max_tokens_estimate=1000000)
        events = iter(self.record["tool_events"])
        pages = iter(self.pages)
        agent = object.__new__(react_agent.MultiTurnReactAgent)
        agent.tool_protocol = "legacy"  # Archived XML protocol fixtures.
        agent.system_message = "Archived control-flow replay, not model inference."
        agent.decompose_question = lambda question: ""  # pilot fixed planning for all arms
        agent.count_tokens = lambda messages: 10

        def completion(purpose, callback):
            return current_run().external_call(
                purpose, lambda: Completion(callback(), {"total_tokens": 1}),
                model="offline-replay", input_estimate=1, output_reservation=1,
            ).content

        def main(messages, model):
            def text():
                event = next(events)
                return "<tool_call>" + json.dumps({
                    "name": event["name"], "arguments": event["arguments"]}) + "</tool_call>"
            return completion("main", text)

        def visit(arguments):
            return completion("visit", lambda: json.dumps(next(pages)))

        agent.call_server = main
        # Summary contents cannot change the scripted archived actions. This
        # callback retains the original every-third-tool admission boundary.
        agent.update_scratchpad = lambda *args: completion("scratchpad", lambda: "Archived flow replay summary")
        agent.function_map = {"visit": SimpleNamespace(call=visit),
                              "recall": SimpleNamespace(call=lambda arguments: "[]")}
        task = {"item": {"question": self.record["raw_result"]["question"], "answer": ""}, "rollout_id": 1}
        if detect:
            result = agent._run(task, "offline-replay", "", run_context=context)
        else:
            with patch.object(VisitProgress, "observe", return_value=False):
                result = agent._run(task, "offline-replay", "", run_context=context)
        return result, context

    def test_real_first_prefix_loop_stops_after_three_reads_before_scratchpad(self):
        original_hash = hashlib.sha256((ARCHIVE / "record.json").read_bytes()).hexdigest()
        self.assertEqual(self.record["runtime"]["call_count"], 24)
        self.assertEqual(len([p for p in self.pages if p["coverage"]["checked_ranges"] == [[0, 4919]]]), 10)
        baseline, _ = self.replay(detect=False)
        result, context = self.replay()
        self.assertEqual(baseline["runtime"]["call_count"], 24)
        self.assertEqual(baseline["termination"], "call_budget_exhausted")
        self.assertEqual(result["runtime"]["call_count"], 6)
        self.assertEqual([c["purpose"] for c in result["runtime"]["calls"]], ["main", "visit"] * 3)
        self.assertEqual(result["termination"], "no_progress")
        terminal = json.loads(result["prediction"])
        self.assertEqual(terminal["answer_origin"], "executor")
        self.assertEqual(terminal["answer"], "")
        self.assertEqual(terminal["stop_reason"], "no_progress")
        self.assertTrue(result["messages"][-1]["content"].startswith("<tool_response>"))
        saved = json.loads((context.directory / "messages.json").read_text(encoding="utf-8"))
        self.assertEqual(result["messages"], saved)
        events = [json.loads(line) for line in (context.directory / "visit_progress.jsonl").read_text().splitlines()]
        self.assertEqual(len(events), 3)
        self.assertEqual(events[-1]["pages"][0]["new_checked_characters"], 0)
        self.assertEqual(events[-1]["pages"][0]["new_evidence_spans"], 0)
        self.assertEqual(hashlib.sha256((ARCHIVE / "record.json").read_bytes()).hexdigest(), original_hash)


if __name__ == "__main__":
    unittest.main()
