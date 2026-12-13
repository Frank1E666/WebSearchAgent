"""The reader's visible input, the grading label, and the unit of comparison are separate."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from research.answer_probe import ARMS, selections, materialize
from research.answer_score import check_seal, grade, paired, summarize
from research.date_reader import Card, answer, parse


class ReaderTest(unittest.TestCase):
    def test_disambiguate_and_follow_card_order(self):
        q = parse("Which film was released earlier, North or South?")
        cards = [Card("South (film)", "South is a 1967 French film."),
                 Card("North", "North is a 1959 Canadian film.")]
        self.assertEqual(answer(q, cards), {"pick": 0, "refs": [[1, 11, 15], [0, 11, 15]]})
        self.assertEqual(answer(parse("Which movie came out later, North or South?"), cards)["pick"], 1)

    def test_comparison_direction_and_event(self):
        cards = [Card("Bea", "Bea (23 January 1810 – August 1889)."),
                 Card("Kay", "Kay (May 1811 – 21 July 1888).")]
        for prefix, wanted in (("Who was born first", 0), ("Who died first", 1),
                               ("Who is younger", 1), ("Who is older", 0)):
            with self.subTest(prefix):
                self.assertEqual(answer(parse(prefix + ", Bea or Kay?"), cards)["pick"], wanted)

    def test_exclude_other_forms(self):
        for question in ("What year is it?", "Who died first, Aaa or Bbb or Ccc?",
                         "Who is older, Kim or Kim?", "Which film has the director born earlier, One or Two?"):
            self.assertIsNone(parse(question))

    def test_never_glue_unrelated_fragments(self):
        q = parse("Who is younger, Bea or Kay?")
        cards = [Card("Bea", "Bea born "), Card("Bea", "1998."), Card("Kay", "Kay born 2003.")]
        self.assertEqual(answer(q, cards), {"abstain": "missing_date"})
        self.assertEqual(answer(q, cards[2:]), {"abstain": "missing_title"})

    def test_same_year_abstains_and_ambiguous_title_abstains(self):
        q = parse("Who is younger, Bea or Kay?")
        cards = [Card("Bea (actor)", "Bea born 1992."), Card("Kay", "Kay (born 19 April 1992).")]
        self.assertEqual(answer(q, cards), {"abstain": "same_year"})
        cards.append(Card("Bea (author)", "Bea born 1981."))
        self.assertEqual(answer(q, cards), {"abstain": "ambiguous_title"})


class GradingTest(unittest.TestCase):
    def setUp(self):
        self.task = parse("Who is younger, Bea or Kay?")
        self.ctx = dict(title=["Bea", "Kay"], sentences=[["Intro. ", "Bea was born 1990."],
                                                        ["Kay was born 2003."]])
        self.spans = [[0, 7, 25], [1, 0, 18]]
        self.guess = answer(self.task, materialize(self.ctx, self.spans))

    def grade(self, targets, spans=None, gold="Kay"):
        return grade(self.task, self.ctx, spans or self.spans, self.guess, gold, targets)

    def test_absolute_coordinates_for_nonzero_start(self):
        result = self.grade(self.spans)
        self.assertEqual((result["full"], result["em"], result["strict"]), (1, 1, 1))

    def test_answer_alone_does_not_get_credit_for_support(self):
        result = self.grade([[0, 7, 10], self.spans[1]])
        self.assertEqual((result["full"], result["em"], result["strict"]), (1, 1, 0))
        self.assertEqual(self.grade([None] + self.spans)["strict"], 0)
        self.assertEqual(self.grade([])["strict"], 0)

    def test_all_evidence_visible_but_incomplete_citation(self):
        result = self.grade(self.spans + [[0, 0, 6]], self.spans + [[0, 0, 6]])
        self.assertEqual(result["full"], 1)
        self.assertEqual(result["reason"], "answer_only")

    def test_wrong_answer_and_abstention_keep_denominator(self):
        row = {p: self.grade(self.spans, gold="Bea") for p in ARMS}
        row["first_option_em"] = 1
        self.guess = {"abstain": "same_year"}
        r2 = {p: self.grade(self.spans) for p in ARMS}
        result = summarize([row, dict(r2, first_option_em=0)])
        self.assertEqual(result["n"], 2)
        self.assertEqual(result["matched"]["wrong"], 1)
        self.assertEqual(result["matched"]["abstained"], 1)
        self.assertEqual(result["matched"]["full_but_no_em"], 2)
        self.assertEqual(summarize([]), {"n": 0})

    def test_invalid_year_offsets_and_inconsistent_answer_rejected(self):
        for ref, reason in (([0, -1, 5], "outside_card"), ([0, 3, 7], "invalid_year"),
                            ([-1, 0, 4], "outside_card")):
            self.guess["refs"][0] = ref
            with self.assertRaisesRegex(ValueError, reason):
                self.grade(self.spans)
        self.guess = {"pick": 0, "refs": [[0, 13, 17], [1, 13, 17]]}
        with self.assertRaisesRegex(ValueError, "answer_not_derived"):
            self.grade(self.spans)

    def test_excerpt_must_fit_actual_baseline(self):
        spans = [[0, 0, 1030], [1, 0, 40]]
        arms = {"sliding": [[[10, 530]], [[0, 40]]], "lead": [[[0, 520]], [[0, 40]]],
                "matched": [[[0, 550]], [[0, 10]]]}
        self.assertEqual(selections(spans, arms)["sliding"][0], [0, 10, 530])
        arms["matched"][0][0][1] += 1
        with self.assertRaisesRegex(ValueError, "group_cap"):
            selections(spans, arms)

    def test_pair_counts_and_exact_sign_test(self):
        wins = [{"sliding": {"em": 0}, "matched": {"em": 1}}] * 6
        ties = [{"sliding": {"em": 1}, "matched": {"em": 1}}] * 4
        self.assertEqual(paired(wins+ties, "em"), dict(wins=6, losses=0, ties=4,
                         delta_pp=60., two_sided_p=.03125))
        self.assertEqual(paired(ties, "em")["two_sided_p"], 1)

    def test_changed_code_blocked_before_scoring(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out/"freeze.json").write_text(json.dumps({"code": {}}))
            with self.assertRaisesRegex(ValueError, "code_changed"):
                check_seal(out)
