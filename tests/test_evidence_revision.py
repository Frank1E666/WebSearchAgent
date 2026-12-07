"""Annotation regressions against frozen documents and original live answers.

No model or network requests: v2 changes labels, not model performance.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from web_eval.data import dataset_report, load_dataset, public_case
from web_eval.scoring import score_case


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class EvidenceRevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v1 = ROOT / "data/web_reading_dev_v1"
        cls.v2 = ROOT / "data/web_reading_dev_v2"
        _, cls.sources, old = load_dataset(cls.v1)
        cls.metadata, _, revised = load_dataset(cls.v2)
        cls.old = {c["case_id"]: c for c in old}
        cls.revised = {c["case_id"]: c for c in revised}
        archive = ROOT / "artifacts/rwp1207/s1/records.jsonl"
        cls.records = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]

    def test_v1_labels_and_live_failure_evidence_remain_unchanged(self):
        expected = {
            self.v1 / "cases.jsonl": "1a4ce64a8f3f5bf38f3292c822a535b28b0a9ab7b6954eec83907dbff2104f29",
            self.v1 / "sources.json": "ca939203a72c132212ad257c0df044a095dddffb86d3064b105cea0902cf37d8",
        }
        review = json.loads((self.v2 / "review.json").read_text(encoding="utf-8"))
        archived = review["archived_prediction_source"]
        expected[ROOT / archived["path"]] = archived["sha256"]
        for path, expected_hash in expected.items():
            with self.subTest(path=path.name):
                self.assertEqual(sha256(path), expected_hash)

    def test_v2_preserves_public_tasks_sources_and_required_group_count(self):
        report = dataset_report(self.v2)
        self.assertEqual(report["dataset_id"], "web_reading_dev_v2")
        self.assertEqual(report["cases"], 20)
        self.assertEqual(report["required_evidence_spans"], 25)
        self.assertEqual(report["cross_group_cases"], 9)
        self.assertEqual(self.metadata["revision"]["parent_fingerprint"],
                         dataset_report(self.v1)["fingerprint"])
        for case_id, old in self.old.items():
            new = self.revised[case_id]
            with self.subTest(case_id=case_id):
                self.assertEqual(public_case(old), public_case(new))
                self.assertEqual(old["reference_answer"], new["reference_answer"])
                self.assertEqual(old["answer_aliases"], new["answer_aliases"])
                self.assertEqual([e["group"] for e in old["evidence"]],
                                 [e["group"] for e in new["evidence"]])
                self.assertIs(new["annotation"]["human_reviewed"], False)
        snapshots = list((self.v2 / "snapshots").iterdir())
        self.assertEqual(len(snapshots), 18)
        for snapshot in snapshots:
            self.assertEqual(snapshot.read_bytes(),
                             (self.v1 / "snapshots" / snapshot.name).read_bytes())

    def test_archived_short_quotes_cover_revised_requirements_not_old_extra_branches(self):
        for arm in ("chunk", "chunk_recall"):
            record = next(r for r in self.records if r["arm"] == arm)
            prediction = record["prediction"]
            old = score_case(self.old["webdev_001"], prediction, self.sources)
            new = score_case(self.revised["webdev_001"], prediction, self.sources)
            with self.subTest(arm=arm):
                self.assertEqual(record["scores"]["annotated_evidence_coverage"], 0)
                self.assertEqual(old["annotated_evidence_coverage"], 0)
                self.assertEqual(new["annotated_evidence_coverage"], 1)
                self.assertEqual(new["citation_source_valid_rate"], 1)
                self.assertIsNone(new["answer_exact_match"])
                self.assertEqual(new["semantic_support_status"], "pending_human_review")

    def test_omitting_cancellation_wait_fact_does_not_fully_cover_answer(self):
        prediction = deepcopy(next(r["prediction"] for r in self.records if r["arm"] == "chunk"))
        prediction["citations"] = prediction["citations"][:1]
        result = score_case(self.revised["webdev_001"], prediction, self.sources)
        self.assertEqual(result["annotated_evidence_coverage"], 0.5)
        self.assertEqual(result["covered_evidence_groups"], ["timeout_action"])

    def test_fabricated_quote_is_not_rescued_by_expected_answer_text(self):
        prediction = deepcopy(next(r["prediction"] for r in self.records if r["arm"] == "chunk"))
        prediction["citations"] = [{"source_id": "asyncio_task",
                                     "quote": "wait_for always ends exactly at timeout without cancellation."}]
        result = score_case(self.revised["webdev_001"], prediction, self.sources)
        self.assertEqual(result["citation_source_valid_rate"], 0)
        self.assertEqual(result["annotated_evidence_coverage"], 0)

    def test_dropping_strict_false_condition_keeps_source_presence_but_loses_coverage(self):
        case = self.revised["webdev_008"]
        quote = case["evidence"][0]["quote"]
        # The text after the comma is real, but does not establish the condition.
        prediction = {"answer": case["reference_answer"], "abstain": False,
                      "citations": [{"source_id": "pathlib", "quote": quote.split(", ", 1)[1]}]}
        score = score_case(case, prediction, self.sources)
        self.assertEqual(score["citation_source_valid_rate"], 1)
        self.assertEqual(score["annotated_evidence_coverage"], 0)

    def test_loads_answer_still_requires_load_to_loads_support_chain(self):
        case = self.revised["webdev_015"]
        self.assertEqual(case["evidence"], self.old["webdev_015"]["evidence"])
        prediction = {"answer": "object_pairs_hook", "abstain": False,
                      "citations": [{"source_id": "json", "quote": case["evidence"][0]["quote"]}]}
        result = score_case(case, prediction, self.sources)
        self.assertTrue(result["answer_exact_match"])
        self.assertEqual(result["annotated_evidence_coverage"], 0.5)

    def test_required_constraints_in_parameter_and_getitem_examples_remain_intact(self):
        for case_id in ("webdev_002", "webdev_012", "webdev_013", "webdev_019"):
            with self.subTest(case_id=case_id):
                self.assertEqual(self.revised[case_id]["evidence"], self.old[case_id]["evidence"])

    def test_review_labels_rescoring_as_annotation_change_not_quality_improvement(self):
        review = json.loads((self.v2 / "review.json").read_text(encoding="utf-8"))
        self.assertIs(review["no_model_calls"], True)
        self.assertIs(review["new_model_quality_result"], False)
        self.assertEqual(review["reviewer"], "assistant_not_human")
        self.assertEqual(len(review["cases"]), 20)
        self.assertEqual(sum(bool(c["changes"]) for c in review["cases"]), 4)
        self.assertEqual(sum(len(c["changes"]) for c in review["cases"]), 5)
        self.assertEqual(review["revised_dataset"]["fingerprint"], dataset_report(self.v2)["fingerprint"])


if __name__ == "__main__":
    unittest.main()
