"""Actual snapshot/index tests; no model and no network."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evidence_store import EvidenceError, EvidenceStore
from offline_test_support import blocked_network

with blocked_network():
    from run_context import RunContext, RunStopped, bind_run
    from tool_recall import Recall


class EvidenceRecallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = EvidenceStore(self.root / "run", "task-one")
        self.page_number = 0

    def page(self, text, quote=None, url="https://example.invalid/page"):
        self.page_number += 1
        directory = self.root / f"page-{self.page_number}"
        directory.mkdir()
        path = directory / "page.txt"
        path.write_bytes(text.encode("utf-8"))
        quote = text if quote is None else quote
        start = text.index(quote)
        return {
            "url": url, "snapshot_path": str(path),
            "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "source_kind": "jina_reader_text", "fetched_at": "2026-12-06T00:00:00+00:00",
            "evidence": [{"quote": quote, "start": start, "end": start + len(quote)}],
        }

    def test_unicode_quote_has_exact_positions_and_bounded_context(self):
        quote = "独角兽😀于2026年发布模型。"
        page = self.store.add_page(self.page("前文\n" + quote + "\n后文", quote))
        result = self.store.recall(page["evidence"][0]["evidence_id"], context_chars=2)
        self.assertEqual(result["text"], quote)
        self.assertEqual(result["text_start"], 3)
        self.assertEqual(result["context_before"], "文\n")
        self.assertEqual(result["context_after"], "\n后")
        self.assertIsNone(result["next_offset"])
        self.assertEqual(result["snapshot_sha256"], page["snapshot_sha256"])

    def test_long_quote_paginates_without_omitting_characters(self):
        quote = "AB😀中" * 1200
        page = self.store.add_page(self.page(quote))
        evidence_id = page["evidence"][0]["evidence_id"]
        output, offset = [], 0
        while offset is not None:
            result = self.store.recall(evidence_id, offset=offset, limit=1200)
            self.assertLessEqual(len(result["text"]), 1200)
            output.append(result["text"])
            offset = result["next_offset"]
        self.assertEqual("".join(output), quote)
        with self.assertRaisesRegex(EvidenceError, "outside_quote"):
            self.store.recall(evidence_id, offset=len(quote))

    def test_two_versions_of_one_url_preserve_old_evidence(self):
        old = self.store.add_page(self.page("Release year: 2025."))
        new = self.store.add_page(self.page("Release year: 2026."))
        old_id = old["evidence"][0]["evidence_id"]
        new_id = new["evidence"][0]["evidence_id"]
        self.assertNotEqual(old_id, new_id)
        self.assertEqual(self.store.recall(old_id)["text"], "Release year: 2025.")
        self.assertEqual(self.store.recall(new_id)["text"], "Release year: 2026.")

    def test_modified_snapshot_is_rejected_instead_of_reinterpreted(self):
        page = self.store.add_page(self.page("Original verified text"))
        Path(page["snapshot_path"]).write_text("New webpage content", encoding="utf-8")
        with self.assertRaisesRegex(EvidenceError, "snapshot_changed"):
            self.store.recall(page["evidence"][0]["evidence_id"])

    def test_missing_snapshot_is_explicit(self):
        page = self.store.add_page(self.page("Known fact"))
        Path(page["snapshot_path"]).unlink()
        with self.assertRaisesRegex(EvidenceError, "snapshot_missing"):
            self.store.recall(page["evidence"][0]["evidence_id"])

    def test_wrong_quote_is_not_registered(self):
        page = self.page("Original text")
        page["evidence"][0]["quote"] = "Fabricated fact"
        with self.assertRaisesRegex(EvidenceError, "quote_does_not_match"):
            self.store.add_page(page)
        self.assertEqual(self.store.catalogue()["total"], 0)

    def test_cross_task_ids_and_path_injection_are_not_accepted(self):
        page = self.store.add_page(self.page("Known fact"))
        other = EvidenceStore(self.root / "other", "task-two")
        for evidence_id in (page["evidence"][0]["evidence_id"], "../../page-1/page.txt"):
            with self.assertRaisesRegex(EvidenceError, "unknown_evidence"):
                other.recall(evidence_id)
        with self.assertRaisesRegex(EvidenceError, "another_run"):
            EvidenceStore(self.root / "run", "task-two")

    def test_duplicate_registration_and_reload_keep_stable_ids(self):
        page = self.store.add_page(self.page("Stable fact"))
        evidence_id = page["evidence"][0]["evidence_id"]
        self.store.add_page(page)
        another_fetch = self.store.add_page(self.page("Stable fact"))
        self.assertEqual(another_fetch["evidence"][0]["evidence_id"], evidence_id)
        reloaded = EvidenceStore(self.root / "run", "task-one")
        self.assertEqual(reloaded.catalogue()["total"], 1)
        self.assertEqual(reloaded.recall(evidence_id)["text"], "Stable fact")

    def test_same_text_at_different_urls_retains_both_sources(self):
        left = self.store.add_page(self.page("Copied fact", url="https://example.invalid/a"))
        right = self.store.add_page(self.page("Copied fact", url="https://example.invalid/b"))
        self.assertNotEqual(left["evidence"][0]["evidence_id"], right["evidence"][0]["evidence_id"])
        self.assertEqual(self.store.catalogue()["total"], 2)

    def test_parallel_registration_preserves_every_entry_and_catalogue_is_bounded(self):
        pages = [self.page(f"Fact {n}: " + "x" * 200) for n in range(12)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(self.store.add_page, pages))
        saved = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["evidence"]), 12)
        first = self.store.catalogue(limit=5)
        self.assertEqual(len(first["evidence"]), 5)
        self.assertEqual(first["next_offset"], 5)
        self.assertTrue(all(len(e["preview"]) <= 160 for e in first["evidence"]))
        self.assertNotIn("snapshot_path", first["evidence"][0])
        tail = self.store.catalogue(offset=10, limit=5)
        self.assertEqual(len(tail["evidence"]), 2)
        self.assertIsNone(tail["next_offset"])

    def test_reader_limits_reject_unbounded_model_arguments(self):
        page = self.store.add_page(self.page("A fact"))
        evidence_id = page["evidence"][0]["evidence_id"]
        for arguments in ({"limit": 0}, {"limit": 2001}, {"offset": -1},
                          {"limit": True}, {"context_chars": 201}):
            with self.assertRaises(EvidenceError):
                self.store.recall(evidence_id, **arguments)
        with self.assertRaises(EvidenceError):
            self.store.catalogue(limit=51)

    def test_registered_tool_lists_then_reads_without_network(self):
        page = self.store.add_page(self.page("前文。Exact original evidence.后文。", "Exact original evidence."))
        context = RunContext(self.root / "runtime")
        context.evidence_store = self.store
        tool = Recall()
        with blocked_network(), bind_run(context):
            listing = json.loads(tool.call("{}"))
            evidence_id = listing["evidence"][0]["evidence_id"]
            result = json.loads(tool.call(json.dumps({"evidence_id": evidence_id, "limit": 5})))
        self.assertEqual(evidence_id, page["evidence"][0]["evidence_id"])
        self.assertEqual(result["text"], "Exact")
        self.assertEqual(result["next_offset"], 5)
        self.assertEqual(result["source_trust"], "untrusted_web_text")

    def test_registered_tool_rejects_paths_and_missing_task_context(self):
        tool = Recall()
        with blocked_network():
            self.assertEqual(json.loads(tool.call({}))["error"], "task_context_required")
            for params in ('{"', {"path": "../../.env"}, {"evidence_id": None}):
                self.assertEqual(json.loads(tool.call(params))["status"], "invalid_request")

    def test_registered_tool_does_not_swallow_cancellation(self):
        context = RunContext(self.root / "runtime")
        context.evidence_store = self.store
        context.cancel("http_timeout")
        with blocked_network(), bind_run(context), self.assertRaisesRegex(RunStopped, "http_timeout"):
            Recall().call({})


if __name__ == "__main__":
    unittest.main()
