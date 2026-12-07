"""Offline gate tests. All generated evidence is explicitly synthetic, never live."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from offline_test_support import blocked_network
from web_eval.stage_gate import audit_stage, validate_prerequisite


ROOT = Path(__file__).resolve().parents[1]


def write(path, value, *, lines=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(row) for row in value) if lines else json.dumps(value)
    path.write_text(text, encoding="utf-8")


class StageGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        network = blocked_network()
        network.__enter__()
        self.addCleanup(network.__exit__, None, None, None)
        self.stage = Path(self.temp.name) / "synthetic-stage"
        self.plan = {"synthetic_fixture": True, "stage": "first", "mode": "live", "case_ids": ["case1"],
                     "arms": ["prefix", "chunk", "chunk_recall"], "trials": 3, "model": "test-model",
                     "tool_protocol": "native", "limits_per_trial": {"task_calls": 2, "task_tokens_estimate": 100},
                     "completion_policy": {"enabled": True}, "dataset": {"fingerprint": "f" * 64},
                     "stage_acceptance": {"required_correct_arms": ["chunk"],
                                          "non_abstaining_answers_require_supported_citations": True},
                     "source_sha256": {"source.py": "a" * 64}}
        self.records = []
        for arm in self.plan["arms"]:
            run = self.stage / "runs" / f"case1__{arm}"
            prediction = {"answer": "INSUFFICIENT_EVIDENCE" if arm == "prefix" else "answer",
                          "abstain": arm == "prefix", "citations": []}
            usage = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
            response_path = run / "runtime" / arm / "model_responses" / "response.json"
            write(response_path, {"kind": "sdk_decoded_response_not_http_bytes", "status": "received",
                                  "requested_model": "test-model", "purpose": "main_final",
                                  "response": {"id": "test-response", "usage": usage,
                                               "choices": [{"finish_reason": "stop", "message": {
                                                   "content": json.dumps(prediction)}}]}})
            ledger_path = run / "runtime" / arm / "run.json"
            runtime = {"run_id": arm, "status": "finished", "stop_reason": None, "call_count": 1,
                       "accounted_tokens": 6, "usage_unknown_count": 0, "in_flight_count": 0,
                       "in_flight_reservation": 0, "result_path": str(ledger_path), "calls": [{
                           "request_id": f"{arm}:1", "model": "test-model", "purpose": "main_final",
                           "status": "finished", "outcome": "returned", "accounted_tokens": 6,
                           "reserved_estimate": 10, "provider_usage": usage, "response_path": str(response_path)}]}
            write(ledger_path, runtime)
            events = run / "runtime" / arm / "action_events.jsonl"
            write(events, [{"phase": "returned", "name": "visit"}], lines=True)
            inputs = run / "model_inputs.jsonl"
            write(inputs, [{"synthetic_fixture": True}], lines=True)
            record = {"case_id": "case1", "arm": arm, "model": "test-model", "tool_protocol": "native",
                      "limits": self.plan["limits_per_trial"], "provider_kind": "live", "prediction": prediction,
                      "quality_evaluation_performed": True, "answer_origin": "model", "execution_status": "finished",
                      "execution_audit": {"valid": True, "event_count": 1, "path": str(events)},
                      "final_answer_validation": {"passed": True}, "model_input_trace": str(inputs),
                      "page_result_paths": [], "runtime": runtime}
            self.records.append(record)
            write(run / "record.json", record)
        self.summary = {"mode": "live", "quality_evaluation_performed": True, "batch_stop_reason": None,
                        "completed_trials": 3, "real_model_calls": 3, "checks": {"complete": True}}
        self.save()

    def save(self):
        write(self.stage / "plan.json", self.plan)
        write(self.stage / "records.jsonl", self.records, lines=True)
        write(self.stage / "summary.json", self.summary)

    def review(self):
        value = {"schema_version": 1, "reviewer_kind": "independent_assistant",
                 "evidence_sha256": audit_stage(self.stage)["evidence_sha256"],
                 "overall_acceptable_for_next_stage": True, "required_correct_arms": ["chunk"],
                 "rows": [{"case_id": r["case_id"], "arm": r["arm"], "reviewer": "offline test reviewer",
                           "answer_correct": r["arm"] != "prefix", "citation_entails_answer": r["arm"] != "prefix",
                           "acceptable_for_next_stage": True, "notes": "Explicitly synthetic semantic review; baseline abstention accepted."}
                          for r in self.records]}
        path = self.stage / "review.json"
        write(path, value)
        return path, value

    def assertReason(self, fragment):
        result = audit_stage(self.stage)
        self.assertFalse(result["technical_passed"])
        self.assertTrue(any(fragment in reason for reason in result["reasons"]), result["reasons"])
        return result

    def test_structurally_complete_synthetic_fixture_cannot_authorize_live_stage(self):
        result = audit_stage(self.stage)
        self.assertTrue(result["structural_passed"], result["reasons"])
        self.assertFalse(result["technical_passed"])
        self.assertFalse(result["stage2_allowed"])
        self.assertEqual(result["review_status"], "missing")

    def test_complete_review_can_explicitly_accept_baseline_abstention(self):
        path, _ = self.review()
        result = audit_stage(self.stage, review_path=path)
        self.assertEqual(result["review_status"], "accepted", result["reasons"])
        self.assertFalse(result["stage2_allowed"], "synthetic fixtures must never permit paid execution")

    def test_hashes_are_relative_and_bind_raw_response_contents(self):
        path, _ = self.review()
        result = audit_stage(self.stage)
        self.assertTrue(all(not Path(name).is_absolute() for name in result["evidence_sha256"]))
        raw_path = Path(self.records[0]["runtime"]["calls"][0]["response_path"])
        self.assertEqual(result["evidence_sha256"][raw_path.relative_to(self.stage).as_posix()],
                         hashlib.sha256(raw_path.read_bytes()).hexdigest())
        raw = json.loads(raw_path.read_text())
        raw["new_metadata"] = "edited after review"
        write(raw_path, raw)
        self.assertEqual(audit_stage(self.stage, review_path=path)["review_status"], "rejected")

    def test_missing_duplicate_or_unplanned_trials_rejected(self):
        original = deepcopy(self.records)
        for records in (original[:-1], original + [original[0]], original[:-1] + [dict(original[-1], arm="other")]):
            self.records = records
            self.save()
            self.assertReason("every planned case/arm exactly once")

    def test_executor_placeholder_and_final_validation_rejected(self):
        self.records[0]["answer_origin"] = "executor"
        self.records[0]["final_answer_validation"]["passed"] = False
        self.save()
        result = self.assertReason("not completed by model")
        self.assertTrue(any("final_answer_validation" in reason for reason in result["reasons"]))

    def test_smoke_or_injected_provider_cannot_claim_live_quality(self):
        self.records[0]["provider_kind"] = "injected"
        self.save()
        self.assertReason("provider is not live")
        self.summary["mode"] = "smoke"
        self.save()
        self.assertReason("both report live")

    def test_batch_stop_rejected_even_with_complete_summary(self):
        write(self.stage / "batch_stop.json", {"reason": "review_needed"})
        self.assertReason("batch_stop.json exists")

    def test_unknown_usage_and_over_reservation_rejected(self):
        call = self.records[0]["runtime"]["calls"][0]
        call["provider_usage"] = None
        self.save()
        self.assertReason("unknown or inconsistent provider usage")
        call["provider_usage"] = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
        call["reserved_estimate"] = 5
        self.save()
        self.assertReason("usage exceeds reservation")

    def test_missing_sdk_file_and_outside_stage_paths_rejected(self):
        response = self.records[0]["runtime"]["calls"][0]
        Path(response["response_path"]).unlink()
        self.assertReason("read_error")
        response["response_path"] = str(self.stage.parent / "outside.json")
        write(Path(response["response_path"]), {})
        self.save()
        self.assertReason("outside stage")

    def test_final_prediction_must_match_raw_sdk_answer(self):
        self.records[1]["prediction"]["answer"] = "changed"
        self.save()
        self.assertReason("final SDK response does not match")

    def test_runtime_ledger_and_summary_counts_must_agree(self):
        self.summary["real_model_calls"] = 9
        self.records[0]["runtime"]["accounted_tokens"] = 0
        self.save()
        result = self.assertReason("runtime ledger differs")
        self.assertTrue(any("real_model_calls mismatch" in reason for reason in result["reasons"]))

    def test_review_requires_identity_explicit_booleans_and_all_rows(self):
        path, baseline = self.review()
        variants = [dict(baseline, reviewer_kind="assistant_claiming_human"),
                    dict(baseline, rows=baseline["rows"][:-1]), dict(baseline, overall_acceptable_for_next_stage=False)]
        bad = deepcopy(baseline)
        bad["rows"][1]["answer_correct"] = "true"
        variants.append(bad)
        for variant in variants:
            write(path, variant)
            self.assertEqual(audit_stage(self.stage, review_path=path)["review_status"], "rejected")

    def test_required_correct_arm_cannot_be_waived_by_overall_acceptance(self):
        path, review = self.review()
        review["rows"][1]["answer_correct"] = False
        write(path, review)
        result = audit_stage(self.stage, review_path=path)
        self.assertEqual(result["review_status"], "rejected")
        self.assertTrue(any("required correct arm" in reason for reason in result["reasons"]))

    def test_review_cannot_lower_planned_success_requirement(self):
        path, review = self.review()
        review["required_correct_arms"] = []
        write(path, review)
        result = audit_stage(self.stage, review_path=path)
        self.assertEqual(result["review_status"], "rejected")
        self.assertTrue(any("differs from plan.stage_acceptance" in reason for reason in result["reasons"]))

    def test_all_non_abstaining_arms_require_supported_citations(self):
        path, review = self.review()
        review["rows"][2]["citation_entails_answer"] = False
        write(path, review)
        result = audit_stage(self.stage, review_path=path)
        self.assertEqual(result["review_status"], "rejected")
        self.assertTrue(any("non-abstaining answer lacks supported citations" in reason for reason in result["reasons"]))

    def test_page_or_answer_text_is_not_a_provider_provenance_marker(self):
        from web_eval.stage_gate import _synthetic
        self.assertFalse(_synthetic({"answer": "synthetic-materials", "quote": "offline-learning"}))
        self.assertTrue(_synthetic({"synthetic_fixture": True}))

    def test_invalid_json_reports_specific_file_without_crashing(self):
        (self.stage / "summary.json").write_text("{bad", encoding="utf-8")
        result = self.assertReason("read_error")
        self.assertTrue(any(str(self.stage / "summary.json") in reason for reason in result["reasons"]))

    def test_prerequisite_contract_and_disjoint_cases(self):
        # Mock only the already-audited result to isolate contract comparison;
        # no fabricated live evidence is ever written or admitted by audit_stage.
        accepted = {"stage2_allowed": True, "reasons": [], "plan": self.plan}
        current = deepcopy(self.plan)
        current.update(stage="second", case_ids=["case2"])
        with patch("web_eval.stage_gate.audit_stage", return_value=accepted):
            self.assertIs(validate_prerequisite(self.stage, "review", current), accepted)
            for key in ("model", "tool_protocol", "limits_per_trial", "completion_policy", "source_sha256", "stage_acceptance", "dataset", "case_ids", "arms"):
                changed = deepcopy(current)
                changed[key] = ["case1"] if key == "case_ids" else "different"
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate_prerequisite(self.stage, "review", changed)
            accepted["plan"] = dict(self.plan, stage="standalone")
            with self.assertRaisesRegex(ValueError, "must be first"):
                validate_prerequisite(self.stage, "review", current)

    def test_synthetic_prerequisite_rejected_even_with_review(self):
        review, _ = self.review()
        with self.assertRaisesRegex(ValueError, "Prerequisite stage rejected"):
            validate_prerequisite(self.stage, review, dict(self.plan, case_ids=["case2"]))

    def test_historical_failed_runs_do_not_pass(self):
        for name in ("nativerun1207", "actrun1207"):
            stage = ROOT / "artifacts" / name / "s1"
            if not stage.is_dir():
                continue
            with self.subTest(name=name):
                result = audit_stage(stage)
                self.assertFalse(result["technical_passed"])
                self.assertFalse(result["stage2_allowed"])


if __name__ == "__main__":
    unittest.main()
