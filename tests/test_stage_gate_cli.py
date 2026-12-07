"""Second-stage entry rejects missing or stale prerequisites before any run."""
import hashlib
import json
import unittest
from unittest.mock import patch

import test_realweb_cli as cli_tests


class StageGateCliTests(unittest.TestCase):
    setUp = cli_tests.RealWebCliTests.setUp
    invoke = cli_tests.RealWebCliTests.invoke

    def test_second_stage_requires_both_paths_before_output_or_provider(self):
        for index, extra in enumerate(([], ["--prerequisite-stage", "missing"],
                                       ["--stage-review", "missing"])):
            target = self.directory / f"missing-{index}"
            with self.assertRaises(SystemExit):
                self.invoke(target, "--mode", "plan", "--stage", "second", *extra)
            self.assertFalse(target.exists())
        self.run_case.assert_not_called()


    def test_rejected_stage_cannot_enter_live_or_plan(self):
        for mode in ("plan", "live"):
            target = self.directory / mode
            with patch("web_eval.stage_gate.validate_prerequisite", side_effect=ValueError("review_evidence_changed")) as gate, \
                    self.assertRaises(SystemExit):
                self.invoke(target, "--mode", mode, "--stage", "second", "--prerequisite-stage", "old", "--stage-review", "review.json")
            gate.assert_called_once()
            self.assertFalse(target.exists())
        self.run_case.assert_not_called()


    def test_validated_plan_binds_review_without_running_a_model(self):
        review = self.directory / "review.json"
        review.write_text('{"test_only": true}', encoding="utf-8")
        target = self.directory / "approved-plan"
        with patch("web_eval.stage_gate.validate_prerequisite", return_value={"evidence_sha256": {"records.jsonl": "fixture"}}):
            self.invoke(target, "--mode", "plan", "--stage", "second", "--prerequisite-stage", "old", "--stage-review", str(review))
        plan = json.loads((target / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["prerequisite"]["review_sha256"], hashlib.sha256(review.read_bytes()).hexdigest())
        self.assertEqual(plan["stage"], "second")
        self.run_case.assert_not_called()


    def test_prerequisites_cannot_be_silently_ignored_in_other_modes(self):
        target = self.directory / "not-second"
        with self.assertRaises(SystemExit):
            self.invoke(target, "--mode", "plan", "--prerequisite-stage", "old", "--stage-review", "review")
        self.assertFalse(target.exists())
        self.run_case.assert_not_called()
