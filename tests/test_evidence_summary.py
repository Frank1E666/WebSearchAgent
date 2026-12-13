"""Checks for the archived comparisons shown in the README."""
from unittest import TestCase

from scripts.check_evidence import compare, verify


class EvidenceSummaryTests(TestCase):
    def setUp(self):
        self.search = {"dev": {"linked": {"full": 1}}}
        self.dev = {"dev": {"read": {"full": 1}}}
        self.held = {"holdout": {"matched": {"characters": 400, "full": 1},
                                 "sliding": {"characters": 520, "full": 0}}}

    def test_pair_direction(self):
        verify(self.search, self.dev, self.held)
        self.assertEqual(compare(self.held, "sliding", "matched"), (1, 0, 1, 1, 0))

    def test_same_questions(self):
        with self.assertRaisesRegex(ValueError, "IDs"):
            verify(self.search, {}, self.held)
        with self.assertRaisesRegex(ValueError, "overlap"):
            verify(self.search, self.dev, {"dev": self.held["holdout"]})

    def test_unequal_read_coverage(self):
        self.dev["dev"]["read"]["full"] = 0
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            verify(self.search, self.dev, self.held)

    def test_cannot_borrow_between_questions(self):
        self.held["other"] = {"matched": {"characters": 521}, "sliding": {"characters": 520}}
        with self.assertRaisesRegex(ValueError, "exceeded"):
            verify(self.search, self.dev, self.held)
