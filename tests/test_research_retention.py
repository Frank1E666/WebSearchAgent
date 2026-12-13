"""Tests for the independent offline checks and the archived-coordinate scorer."""
from copy import deepcopy
from unittest import TestCase

from research.retention_score import evaluate, validate
from scripts.verify_retention import check_budget, paired
from scripts.recount_retention import loss_bins, recount


class RetentionIntegrity(TestCase):
    def test_two_partial_quotes_never_replace_a_whole_fact(self):
        text = {"a": "abc def ghi", "b": "abc def ghi"}
        facts = [("a", 0, 11)]
        self.assertEqual(recount(text, facts, [("a", 0, 6), ("a", 6, 11)])["hits"], 0)
        self.assertEqual(recount(text, facts, [("b", 0, 11)])["hits"], 0)
        self.assertEqual(recount(text, facts, [("a", 0, 11)])["hits"], 1)

    def test_each_pair_gets_its_own_allowance(self):
        with self.assertRaisesRegex(ValueError, "group_cap"):
            validate([[i, 0, 900] for i in range(4)],
                     [[[0, 900]], [[0, 141]], [[0, 10]], [[0, 1]]], "multi")
        with self.assertRaisesRegex(ValueError, "group_cap"):
            validate([[0, 0, 10], [1, 0, 801]], [[[0, 8]], [[0, 523]]], "matched")

    def test_independent_checker_catches_a_charge_and_a_wrong_interval(self):
        row = {"id": "1", "windows": [(0, 0, 10), (1, 5, 15)],
               "arms": {"sliding": [[[0, 10]], [[0, 10]]], "matched": [[[0, 8]], [[0, 4], [6, 9]]]}}
        score = evaluate(row, {0: "a"*10, 1: "b"*15}, [(1, 5, 15), (0, 1, 3)])
        self.assertEqual(score["matched"]["hits"], 1)
        check_budget(row, score)
        bad = deepcopy(row)
        bad["arms"]["matched"][1][1] = [3, 6]
        with self.assertRaisesRegex(ValueError, "out of bounds"):
            check_budget(bad, score)
        score["matched"]["characters"] += 1
        with self.assertRaisesRegex(ValueError, "charge"):
            check_budget(row, score)

    def test_missing_labels_and_empty_controls_do_not_pass(self):
        for facts in ([None], []):
            self.assertEqual(recount({0: "abc"}, facts, [(0, 0, 3)])["full"], 0)

    def test_losses_are_measured_against_windows_not_absolute_positions(self):
        windows = [(0, 2000, 2900), (1, 100, 800)]
        cards = [(0, 2000, 2520), (1, 100, 620)]
        for end, kind in [(2800, "separate"), (2550, "share"), (2510, "reposition")]:
            labels = [(0, 2000, end), (1, 400, 700)]
            self.assertEqual(next(loss_bins(windows, labels, cards)), kind)

    def test_equal_totals_may_hide_two_regressions(self):
        rows = [{"multi": {"full": v}, "sliding": {"full": 1-v}} for v in (1, 0, 0, 1)]
        result = paired(rows, "multi", "sliding")
        self.assertEqual((result["difference_pp"], result["wins"], result["losses"]), (0, 2, 2))
