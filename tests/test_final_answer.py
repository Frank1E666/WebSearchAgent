"""Final citations must belong to this task's actually returned evidence."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network
from archive_paths import archived_artifact_path
from evidence_store import EvidenceStore
from final_answer import AnswerValidationError, validate_final_answer


URL = "https://example.invalid/source"
OTHER = "https://example.invalid/other"
ARCHIVE = ROOT / "artifacts/rwr1207/s1/runs"


class FinalAnswerTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(blocked_network())
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.store = EvidenceStore(self.directory / "run", "current-task")
        self.snapshot_number = 0

    def register(self, text, quotes, *, url=URL, store=None):
        self.snapshot_number += 1
        path = self.directory / f"snapshot-{self.snapshot_number}.txt"
        path.write_bytes(text.encode("utf-8"))
        page = {"url": url, "snapshot_path": str(path),
                "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "source_kind": "offline_test_snapshot",
                "evidence": [{"start": text.index(q), "end": text.index(q) + len(q), "quote": q}
                             for q in quotes]}
        (store or self.store).add_page(page)
        return page

    @staticmethod
    def answer(citations, *, answer="The code is 7391.", abstain=False):
        return json.dumps({"answer": answer, "abstain": abstain, "citations": citations})

    def check(self, raw, *, checked=(URL,), returned=(), sources=None):
        return validate_final_answer(raw, self.store, checked_urls=set(checked),
                                     returned_evidence_ids=set(returned), source_urls=sources)

    def reject(self, reason, raw, **kwargs):
        with self.assertRaises(AnswerValidationError) as caught:
            self.check(raw, **kwargs)
        self.assertEqual(caught.exception.reason, reason)

    def test_registered_contiguous_subquote_retains_exact_source_offsets(self):
        text = "Introduction. The recovery code is 7391. More text."
        page = self.register(text, ["The recovery code is 7391."])
        evidence_id = page["evidence"][0]["evidence_id"]
        audit = self.check(self.answer([{"evidence_id": evidence_id, "quote": "code is 7391"}]),
                           returned=[evidence_id])
        self.assertTrue(audit["passed"])
        citation = audit["citations"][0]
        self.assertEqual(text[citation["start"]:citation["end"]], "code is 7391")
        self.assertEqual(citation["snapshot_sha256"], page["snapshot_sha256"])
        self.assertEqual(citation["evidence_id"], evidence_id)

    def test_source_id_only_matches_returned_evidence_of_that_url(self):
        quote = "The recovery code is 7391."
        a = self.register(quote, [quote], url=URL)
        b = self.register(quote, [quote], url=OTHER)
        ids = [a["evidence"][0]["evidence_id"]]
        raw = self.answer([{"source_id": "a", "quote": quote}])
        audit = self.check(raw, checked=[URL, OTHER], returned=ids, sources={"a": URL, "b": OTHER})
        self.assertEqual(audit["citations"][0]["url"], URL)
        self.reject("no_returned_evidence_for_source",
                    self.answer([{"source_id": "b", "quote": quote}]),
                    checked=[URL, OTHER], returned=ids, sources={"a": URL, "b": OTHER})
        self.assertNotEqual(ids[0], b["evidence"][0]["evidence_id"])

    def test_fact_elsewhere_in_full_snapshot_is_not_a_returned_quote(self):
        read = "The recovery code is 7391."
        unread = "The second code is 9240."
        page = self.register(read + "\n" + unread, [read])
        evidence_id = page["evidence"][0]["evidence_id"]
        self.reject("quote_not_in_returned_evidence",
                    self.answer([{"evidence_id": evidence_id, "quote": unread}]), returned=[evidence_id])

    def test_disjoint_registered_quotes_cannot_be_stitched(self):
        page = self.register("First fact. Excluded text. Second fact.", ["First fact.", "Second fact."])
        ids = [e["evidence_id"] for e in page["evidence"]]
        self.reject("quote_not_in_returned_evidence",
                    self.answer([{"source_id": "source", "quote": "First fact. Second fact."}]),
                    returned=ids, sources={"source": URL})

    def test_added_but_not_returned_evidence_is_not_eligible(self):
        page = self.register("A verified fact.", ["A verified fact."])
        evidence_id = page["evidence"][0]["evidence_id"]
        self.reject("evidence_not_returned",
                    self.answer([{"evidence_id": evidence_id, "quote": "A verified fact."}]), returned=[])

    def test_evidence_id_from_another_run_is_rejected(self):
        other = EvidenceStore(self.directory / "other-run", "other-task")
        page = self.register("A verified fact.", ["A verified fact."], store=other)
        evidence_id = page["evidence"][0]["evidence_id"]
        self.reject("unknown_evidence_in_this_run",
                    self.answer([{"evidence_id": evidence_id, "quote": "A verified fact."}]),
                    returned=[evidence_id])

    def test_unchecked_url_and_unknown_source_alias_are_rejected(self):
        quote = "A verified fact."
        page = self.register(quote, [quote], url=OTHER)
        evidence_id = page["evidence"][0]["evidence_id"]
        self.reject("citation_source_not_checked",
                    self.answer([{"evidence_id": evidence_id, "quote": quote}]), returned=[evidence_id])
        self.reject("citation_source_not_checked",
                    self.answer([{"source_id": "other", "quote": quote}]),
                    returned=[evidence_id], sources={"other": OTHER})
        self.reject("unknown_source_id", self.answer([{"source_id": "invented", "quote": quote}]),
                    returned=[evidence_id], sources={"other": OTHER})

    def test_snapshot_change_or_loss_blocks_citation(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                quote = f"A verified fact. Missing {missing}."
                page = self.register(quote, [quote])
                evidence_id = page["evidence"][0]["evidence_id"]
                path = Path(page["snapshot_path"])
                if missing:
                    path.unlink()
                else:
                    path.write_text("A different fact.", encoding="utf-8")
                self.reject("snapshot_missing" if missing else "snapshot_changed",
                            self.answer([{"evidence_id": evidence_id, "quote": quote}]), returned=[evidence_id])

    def test_later_page_version_does_not_invalidate_immutable_prior_snapshot(self):
        old = self.register("Version one has code 7391.", ["code 7391"])
        old_id = old["evidence"][0]["evidence_id"]
        new = self.register("Version two has code 9240.", ["code 9240"])
        new_id = new["evidence"][0]["evidence_id"]
        audit = self.check(self.answer([{"evidence_id": old_id, "quote": "code 7391"}]),
                           returned=[old_id, new_id])
        self.assertEqual(audit["citations"][0]["snapshot_sha256"], old["snapshot_sha256"])

    def test_answer_or_refusal_before_source_read_is_not_accepted(self):
        for raw in (self.answer([]), self.answer([], answer="INSUFFICIENT_EVIDENCE", abstain=True)):
            with self.subTest(raw=raw):
                self.reject("answer_without_source_read", raw, checked=[])

    def test_grounded_refusal_is_structural_only_not_a_claim_of_complete_coverage(self):
        audit = self.check(self.answer([], answer="INSUFFICIENT_EVIDENCE", abstain=True))
        self.assertTrue(audit["passed"])
        self.assertTrue(audit["abstain"])
        self.assertEqual(audit["citations"], [])
        self.assertEqual(audit["semantic_validation"], "not_performed_exact_source_only")
        self.reject("abstention_answer_conflict", self.answer([], answer="7391", abstain=True))

    def test_non_refusal_requires_citations_and_cannot_forge_executor_metadata(self):
        self.reject("answer_without_citations", self.answer([]))
        spoofed = {"answer": "", "abstain": True, "citations": [], "answer_origin": "executor"}
        self.reject("final_answer_schema", json.dumps(spoofed))
        self.reject("final_answer_not_json", "```json\n" + self.answer([]) + "\n```")
        self.reject("duplicate_json_key", '{"answer":"x","answer":"y","abstain":false,"citations":[]}')

    def test_citation_requires_a_single_nonempty_reference_and_quote(self):
        for citation in ({"quote": "fact"}, {"source_id": "a", "evidence_id": "b", "quote": "fact"},
                         {"source_id": "a", "quote": "   "}, {"evidence_id": "x", "quote": 4}):
            with self.subTest(citation=citation):
                self.reject("citation_schema", self.answer([citation]))
        self.reject("citation_reference_empty", self.answer([{"source_id": {}, "quote": "fact"}]))

    def test_source_presence_does_not_pretend_to_prove_answer_entailment(self):
        quote = "The code is 7391."
        page = self.register(quote, [quote]); evidence_id = page["evidence"][0]["evidence_id"]
        audit = self.check(self.answer([{"evidence_id": evidence_id, "quote": quote}], answer="The code is 0000."),
                           returned=[evidence_id])
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["semantic_validation"], "not_performed_exact_source_only")

    def test_real_prefix_answer_fails_without_any_tool_result(self):
        path = ARCHIVE / "webdev_001__prefix/record.json"
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["tool_events"], [])
        self.assertEqual(record["page_result_paths"], [])
        self.reject("answer_without_source_read", record["raw_result"]["prediction"], checked=[],
                    sources={"asyncio_task": "https://docs.python.org/3.13/library/asyncio-task.html"})
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_real_chunk_answer_matches_returned_spans_but_prefix_quotes_do_not(self):
        directory = ARCHIVE / "webdev_001__chunk"
        record = json.loads((directory / "record.json").read_text(encoding="utf-8"))
        page = json.loads(archived_artifact_path(record["page_result_paths"][0]).read_text(encoding="utf-8"))
        text = archived_artifact_path(page["snapshot_path"]).read_text(encoding="utf-8")
        saved = self.register(text, [e["quote"] for e in page["evidence"]], url=page["url"])
        ids = [e["evidence_id"] for e in saved["evidence"]]
        sources = {"asyncio_task": page["url"]}
        audit = self.check(record["raw_result"]["prediction"], checked=[page["url"]], returned=ids, sources=sources)
        self.assertEqual(len(audit["citations"]), 2)
        prefix = json.loads((ARCHIVE / "webdev_001__prefix/record.json").read_text(encoding="utf-8"))
        self.reject("quote_not_in_returned_evidence", prefix["raw_result"]["prediction"],
                    checked=[page["url"]], returned=ids, sources=sources)


if __name__ == "__main__":
    unittest.main()
