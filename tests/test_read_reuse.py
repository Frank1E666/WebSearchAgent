"""Task snapshot reuse: no repeated Reader cost and no invented coverage."""
from copy import deepcopy
import json
import unittest
from read_reuse import ReadReuse


def page(url, goal):
    return {"url": url, "goal": goal, "status": "partial", "snapshot_sha256": "fixture-snapshot",
            "coverage": {"processed_chunks": [0], "unread_chunks": [1], "checked_ranges": [[0, 20]]},
            "evidence": [{"evidence_id": "fixture-evidence", "quote": "Original evidence."}]}


class ReadReuseTests(unittest.TestCase):
    def test_changed_goal_reuses_original_evidence_without_claiming_new_read(self):
        reuse = ReadReuse()
        original = page("https://example.invalid/a", "original goal")
        calls = []
        def execute(args):
            calls.append(deepcopy(args))
            return json.dumps(original)
        first, cached = reuse.execute_visit({"url": original["url"], "goal": "original goal"}, execute)
        self.assertFalse(cached)
        self.assertEqual(first, json.dumps(original))
        result, cached = reuse.execute_visit({"url": original["url"], "goal": "a different goal"}, execute)
        payload = json.loads(result)
        self.assertTrue(cached)
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["goal"], "original goal")
        self.assertEqual(payload["evidence"], original["evidence"])
        self.assertEqual(payload["coverage"], original["coverage"])
        self.assertEqual(payload["read_reuse"]["requested_goal"], "a different goal")
        self.assertEqual(payload["read_reuse"]["new_reader_calls_for_reused_urls"], 0)

    def test_mixed_urls_only_dispatch_fresh_sources(self):
        reuse = ReadReuse()
        seen = []
        def execute(args):
            seen.append(deepcopy(args))
            return json.dumps(page(args["url"], args["goal"]))
        a, b = "https://example.invalid/a", "https://example.invalid/b"
        reuse.execute_visit({"url": a, "goal": "find facts"}, execute)
        raw, cached = reuse.execute_visit({"url": [a, b], "goal": "new facts"}, execute)
        self.assertFalse(cached)
        self.assertEqual(seen[-1]["url"], b)
        payload = json.loads(raw)
        self.assertEqual([p["url"] for p in payload["pages"]], [a, b])
        self.assertEqual(payload["read_reuse"]["reused_urls"], [a])

    def test_failed_and_unread_results_are_not_cached_and_tasks_are_isolated(self):
        for result in ({"status": "fetch_failed"},
                       {"url": "https://example.invalid/a", "status": "partial", "coverage": {"processed_chunks": []}}):
            reuse = ReadReuse(); calls = []
            def execute(args):
                calls.append(args)
                return json.dumps(result)
            args = {"url": "https://example.invalid/a", "goal": "find facts"}
            reuse.execute_visit(args, execute)
            _, cached = reuse.execute_visit(args, execute)
            self.assertFalse(cached)
            self.assertEqual(len(calls), 2)
        self.assertEqual(ReadReuse().pages, {})


if __name__ == "__main__":
    unittest.main()
