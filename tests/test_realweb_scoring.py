"""Scoring contract: lexical/source checks must not masquerade as semantics."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from web_eval.data import load_dataset, public_case
from web_eval.scoring import score_case


TEXT = "模型格式是 JSON。\n取消后仍等待结束。\n第二项独立事实。"


def span(quote, group="format", source_id="doc"):
    start = TEXT.index(quote)
    return {"source_id": source_id, "start": start, "end": start + len(quote),
            "quote": quote, "group": group}


def case():
    return {
        "case_id": "fixture", "split": "development", "question": "格式是什么？",
        "source_ids": ["doc"], "answerable": True, "answer_type": "short_answer",
        "reference_answer": "JSON", "answer_aliases": ["JSON"], "categories": ["fixture"],
        "evidence": [span("格式是 JSON")],
        "annotation": {"method": "test_fixture", "human_reviewed": False},
    }


def prediction(answer="JSON", abstain=False, citations=None):
    return {"answer": answer, "abstain": abstain,
            "citations": citations if citations is not None else [{"source_id": "doc", "quote": "格式是 JSON"}]}


class RealWebScoringTests(unittest.TestCase):
    def setUp(self):
        self.sources = {"doc": {"text": TEXT}, "other": {"text": TEXT}}

    def test_short_answer_normalizes_full_width_and_case_but_not_negation(self):
        self.assertTrue(score_case(case(), prediction(" ＪＳＯＮ "), self.sources)["answer_exact_match"])
        self.assertFalse(score_case(case(), prediction("not JSON"), self.sources)["answer_exact_match"])

    def test_explanation_is_not_marked_correct_by_exact_matching(self):
        item = case()
        item["answer_type"] = "explanation"
        result = score_case(item, prediction(), self.sources)
        self.assertIsNone(result["answer_exact_match"])
        self.assertEqual(result["semantic_support_status"], "pending_human_review")

    def test_empty_citations_are_not_perfect_provenance(self):
        result = score_case(case(), prediction(citations=[]), self.sources)
        self.assertEqual(result["citation_count"], 0)
        self.assertIsNone(result["citation_source_valid_rate"])
        self.assertEqual(result["annotated_evidence_coverage"], 0)

    def test_other_source_with_identical_text_is_not_authorized(self):
        result = score_case(case(), prediction(citations=[{
            "source_id": "other", "quote": "格式是 JSON",
        }]), self.sources)
        self.assertEqual(result["source_valid_citation_count"], 0)
        self.assertEqual(result["annotated_evidence_coverage"], 0)

    def test_hallucinated_quote_fails_source_check_even_with_correct_answer(self):
        result = score_case(case(), prediction(citations=[{
            "source_id": "doc", "quote": "The format is JSON.",
        }]), self.sources)
        self.assertTrue(result["answer_exact_match"])
        self.assertEqual(result["citation_source_valid_rate"], 0)
        self.assertEqual(result["annotated_evidence_coverage"], 0)

    def test_source_presence_is_not_entailment_or_gold_coverage(self):
        result = score_case(case(), prediction(citations=[{
            "source_id": "doc", "quote": "第二项独立事实。",
        }]), self.sources)
        self.assertEqual(result["citation_source_valid_rate"], 1)
        self.assertEqual(result["annotated_evidence_coverage"], 0)
        self.assertEqual(result["semantic_support_status"], "pending_human_review")

    def test_cross_paragraph_groups_require_both_evidence_groups(self):
        item = case()
        item["evidence"].append(span("第二项独立事实。", "second_fact"))
        result = score_case(item, prediction(), self.sources)
        self.assertEqual(result["required_evidence_groups"], 2)
        self.assertEqual(result["annotated_evidence_coverage"], 0.5)

    def test_partial_gold_quote_does_not_count_as_full_evidence(self):
        result = score_case(case(), prediction(citations=[{
            "source_id": "doc", "quote": "JSON",
        }]), self.sources)
        self.assertEqual(result["citation_source_valid_rate"], 1)
        self.assertEqual(result["annotated_evidence_coverage"], 0)

    def test_duplicate_citations_do_not_multiply_covered_groups(self):
        citation = {"source_id": "doc", "quote": "格式是 JSON"}
        result = score_case(case(), prediction(citations=[citation, citation]), self.sources)
        self.assertEqual(result["citation_count"], 2)
        self.assertEqual(result["covered_evidence_groups"], ["format"])
        self.assertEqual(result["annotated_evidence_coverage"], 1)

    def test_whole_page_quote_is_measured_but_not_declared_semantic_success(self):
        result = score_case(case(), prediction(citations=[{
            "source_id": "doc", "quote": TEXT,
        }]), self.sources)
        self.assertEqual(result["annotated_evidence_coverage"], 1)
        self.assertEqual(result["citation_characters"], len(TEXT))
        self.assertEqual(result["semantic_support_status"], "pending_human_review")

    def test_scoped_unanswerable_accepts_abstention_not_external_knowledge(self):
        item = case()
        item.update(answerable=False, answer_type="unanswerable", evidence=[],
                    reference_answer="INSUFFICIENT_EVIDENCE", answer_aliases=["INSUFFICIENT_EVIDENCE"])
        result = score_case(item, prediction("INSUFFICIENT_EVIDENCE", True, []), self.sources)
        self.assertTrue(result["answer_exact_match"])
        self.assertTrue(result["abstention_correct"])
        self.assertIsNone(result["annotated_evidence_coverage"])
        self.assertFalse(score_case(item, prediction("JSON", False, []), self.sources)["answer_exact_match"])

    def test_abstention_and_affirmative_answer_are_a_protocol_conflict(self):
        result = score_case(case(), prediction("JSON", True), self.sources)
        self.assertFalse(result["protocol_valid"])
        self.assertFalse(result["abstention_correct"])
        self.assertFalse(result["answer_exact_match"])

    def test_malformed_output_is_not_silently_scored_as_a_valid_empty_answer(self):
        for output in (None, "JSON", {"answer": "JSON", "abstain": 0, "citations": []},
                       {"answer": "JSON", "abstain": False, "citations": ["a source"]}):
            with self.subTest(output=output):
                result = score_case(case(), output, self.sources)
                self.assertFalse(result["protocol_valid"])
                self.assertEqual(result["semantic_support_status"], "not_scorable_invalid_output")

    def test_public_case_excludes_all_gold_fields_even_when_extra_private_fields_exist(self):
        item = case()
        item["private_judge_notes"] = "SENSITIVE GOLD NOTE"
        visible = public_case(item)
        self.assertEqual(set(visible), {"case_id", "question", "source_ids"})
        self.assertNotIn("SENSITIVE GOLD NOTE", json.dumps(visible))
        self.assertNotIn("answer_aliases", visible)
        self.assertNotIn("evidence", visible)


class RealWebDatasetIntegrityTests(unittest.TestCase):
    def make_dataset(self, root):
        html, text = b"<main>fixture</main>", TEXT.encode("utf-8")
        (root / "page.html").write_bytes(html)
        (root / "page.txt").write_bytes(text)
        source = {"source_id": "doc", "html_path": "page.html", "text_path": "page.txt",
                  "html_sha256": hashlib.sha256(html).hexdigest(),
                  "text_sha256": hashlib.sha256(text).hexdigest(), "characters": len(TEXT)}
        license_source = dict(source, source_id="license")
        (root / "sources.json").write_text(json.dumps({
            "sources": [source], "license_source": license_source,
        }), encoding="utf-8")
        (root / "cases.jsonl").write_text(json.dumps(case(), ensure_ascii=False) + "\n", encoding="utf-8")

    def test_original_dataset_loads_then_tampered_snapshot_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_dataset(root)
            _, sources, cases = load_dataset(root)
            self.assertEqual(sources["doc"]["text"], TEXT)
            self.assertEqual(len(cases), 1)
            (root / "page.txt").write_text(TEXT + "Changed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                load_dataset(root)

    def test_shifted_annotation_is_rejected_even_when_quote_is_elsewhere_in_page(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_dataset(root)
            item = case()
            item["evidence"][0]["start"] += 1
            item["evidence"][0]["end"] += 1
            (root / "cases.jsonl").write_text(json.dumps(item, ensure_ascii=False) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match source"):
                load_dataset(root)


if __name__ == "__main__":
    unittest.main()
