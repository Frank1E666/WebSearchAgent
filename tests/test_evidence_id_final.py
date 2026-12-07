"""IDs select task-returned spans; only the executor copies exact source text."""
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
from evidence_store import EvidenceStore
from final_answer import AnswerValidationError, validate_final_answer


URL = "https://example.invalid/source"
QUOTE = "中文 fact: finally\nblock.\n\tPreserve  spaces."


class EvidenceIdFinalTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(blocked_network())
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.store = EvidenceStore(self.root / "run", "id-current-task")
        self.text = "Not selected.\n" + QUOTE + "\nUnread tail."
        self.path = self.root / "snapshot.txt"
        self.path.write_bytes(self.text.encode("utf-8"))
        start = self.text.index(QUOTE)
        self.page = {"url": URL, "source_kind": "synthetic_test_snapshot",
                     "snapshot_path": str(self.path),
                     "snapshot_sha256": hashlib.sha256(self.path.read_bytes()).hexdigest(),
                     "evidence": [{"start": start, "end": start + len(QUOTE), "quote": QUOTE}]}
        self.store.add_page(self.page)
        self.evidence_id = self.page["evidence"][0]["evidence_id"]

    def answer(self, citations=None, *, answer="A supported claim.", abstain=False):
        return json.dumps({"answer": answer, "abstain": abstain,
                           "citations": [{"evidence_id": self.evidence_id}] if citations is None else citations},
                          ensure_ascii=False)

    def check(self, raw=None, **kwargs):
        arguments = {"checked_urls": {URL}, "returned_evidence_ids": {self.evidence_id},
                     "citation_protocol": "evidence_ids_v1"}
        arguments.update(kwargs)
        return validate_final_answer(self.answer() if raw is None else raw, self.store, **arguments)

    def reject(self, reason, raw=None, **kwargs):
        with self.assertRaises(AnswerValidationError) as caught:
            self.check(raw, **kwargs)
        self.assertEqual(caught.exception.reason, reason)

    def test_exact_unicode_whitespace_and_full_span_are_copied(self):
        raw = self.answer()
        audit = self.check(raw, source_urls={"trusted-source": URL})
        self.assertEqual(audit["model_answer"], json.loads(raw))
        result = audit["materialized_answer"]
        citation = result["citations"][0]
        self.assertEqual(citation["quote"], QUOTE)
        self.assertEqual(citation["quote"], self.text[citation["start"]:citation["end"]])
        self.assertEqual((citation["start"], citation["end"]),
                         (citation["evidence_start"], citation["evidence_end"]))
        self.assertEqual(citation["source_id"], "trusted-source")
        self.assertEqual(citation["snapshot_sha256"], self.page["snapshot_sha256"])
        self.assertEqual(citation["offset_unit"], "python_characters")
        self.assertEqual(audit["policy"], "task_returned_evidence_ids_v2")
        self.assertEqual(audit["citation_protocol"], "evidence_ids_v1")
        self.assertNotIn("quote", audit["model_answer"]["citations"][0])

    def test_live_search_does_not_invent_source_alias(self):
        citation = self.check()["materialized_answer"]["citations"][0]
        self.assertNotIn("source_id", citation)
        self.assertEqual(citation["url"], URL)

    def test_quote_and_source_fields_are_rejected_not_repaired(self):
        for citation in ({"evidence_id": self.evidence_id, "quote": QUOTE},
                         {"evidence_id": self.evidence_id, "source_id": "source"},
                         {"source_id": "source"},
                         {"evidence_id": self.evidence_id, "start": 0}, "not-object"):
            with self.subTest(citation=citation):
                self.reject("citation_schema", self.answer([citation]))

    def test_reference_must_be_nonempty_string(self):
        for reference in (None, {}, 7, "", "   "):
            with self.subTest(reference=reference):
                self.reject("citation_reference_empty", self.answer([{"evidence_id": reference}]))

    def test_duplicate_selection_rejected(self):
        self.reject("duplicate_evidence_id", self.answer([{"evidence_id": self.evidence_id}] * 2))

    def test_unknown_and_cross_run_ids_rejected(self):
        other = EvidenceStore(self.root / "other", "another-task")
        page = json.loads(json.dumps(self.page))
        other.add_page(page)
        other_id = page["evidence"][0]["evidence_id"]
        self.assertNotEqual(other_id, self.evidence_id)
        for reference in ("ev_unknown", other_id):
            with self.subTest(reference=reference):
                self.reject("unknown_evidence_in_this_run", self.answer([{"evidence_id": reference}]),
                            returned_evidence_ids={reference})

    def test_registered_but_not_returned_cannot_be_selected(self):
        self.reject("evidence_not_returned", returned_evidence_ids=set())

    def test_unchecked_source_rejected(self):
        self.reject("citation_source_not_checked", checked_urls={"https://example.invalid/other"})

    def test_missing_or_ambiguous_source_mapping_rejected(self):
        self.reject("citation_source_not_in_supplied_sources", source_urls={})
        self.reject("ambiguous_source_url", source_urls={"a": URL, "b": URL})

    def test_snapshot_tamper_rejected(self):
        self.path.write_bytes(self.text.replace("block.", " block.").encode("utf-8"))
        self.reject("snapshot_changed")

    def test_missing_snapshot_rejected(self):
        self.path.unlink()
        self.reject("snapshot_missing")

    def test_span_outside_snapshot_rejected(self):
        self.store._entries[self.evidence_id]["end"] = len(self.text) + 1
        self.reject("recorded_span_outside_snapshot")

    def test_saved_index_reload_materializes_same_span(self):
        first = self.store.materialize_citation(self.evidence_id, evidence_ids={self.evidence_id})
        reloaded = EvidenceStore(self.store.directory, self.store.run_id)
        self.assertEqual(first, reloaded.materialize_citation(self.evidence_id,
                                                            evidence_ids={self.evidence_id}))

    def test_answer_and_abstention_still_require_actual_read(self):
        for raw in (self.answer(), self.answer([], answer="INSUFFICIENT_EVIDENCE", abstain=True)):
            with self.subTest(raw=raw):
                self.reject("answer_without_source_read", raw, checked_urls=set())

    def test_grounded_abstention_preserves_empty_citations(self):
        raw = self.answer([], answer="INSUFFICIENT_EVIDENCE", abstain=True)
        audit = self.check(raw)
        self.assertEqual(audit["materialized_answer"], json.loads(raw))
        self.reject("abstention_answer_conflict", self.answer([], abstain=True))

    def test_source_provenance_does_not_claim_entailment(self):
        audit = self.check(self.answer(answer="An unsupported contradiction."))
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["semantic_validation"], "not_performed_exact_source_only")

    def test_unknown_protocol_and_empty_answer_rejected(self):
        self.reject("unknown_citation_protocol", citation_protocol="automatic")
        self.reject("final_answer_empty", self.answer(answer=""))
        self.reject("answer_without_citations", self.answer([]))

    def test_explicit_quote_protocol_keeps_exact_substring_requirement(self):
        raw = self.answer([{"evidence_id": self.evidence_id, "quote": "finally\nblock."}])
        audit = self.check(raw, citation_protocol="quotes_v1")
        self.assertEqual(audit["policy"], "task_returned_evidence_v1")
        self.assertNotIn("materialized_answer", audit)
        altered = self.answer([{"evidence_id": self.evidence_id, "quote": "finally\n block."}])
        self.reject("quote_not_in_returned_evidence", altered, citation_protocol="quotes_v1")


if __name__ == "__main__":
    unittest.main()
