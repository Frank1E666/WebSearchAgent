"""A stopped executor must never receive credit for a model's refusal."""
import unittest

from web_eval.scoring import score_case


CASE = {"answer_type": "unanswerable", "answerable": False,
        "answer_aliases": [], "source_ids": [], "evidence": []}
REFUSAL = {"answer": "", "abstain": True, "citations": []}


class ExecutorScoringTests(unittest.TestCase):
    def test_timeout_is_valid_result_but_not_correct_refusal(self):
        stopped = dict(REFUSAL, answer_origin="executor", status="stopped", stop_reason="deadline")
        score = score_case(CASE, stopped, {})
        self.assertTrue(score["protocol_valid"])
        self.assertFalse(score["execution_completed"])
        self.assertFalse(score["abstention_correct"])
        self.assertFalse(score["answer_exact_match"])

    def test_runtime_status_has_priority_over_answer_shape(self):
        for status in ("stopped", "failed"):
            score = score_case(CASE, REFUSAL, {}, execution_status=status)
            self.assertFalse(score["abstention_correct"])
            self.assertFalse(score["answer_exact_match"])

    def test_normal_model_refusal_remains_eligible(self):
        score = score_case(CASE, REFUSAL, {}, execution_status="completed")
        self.assertTrue(score["execution_completed"])
        self.assertTrue(score["abstention_correct"])
        self.assertTrue(score["answer_exact_match"])

    def test_invalid_output_is_still_invalid(self):
        score = score_case(CASE, None, {}, execution_status="stopped")
        self.assertFalse(score["protocol_valid"])
        self.assertIsNone(score["abstention_correct"])


if __name__ == "__main__":
    unittest.main()
