"""Deterministic checks, no network, models or external datasets."""
from itertools import product
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from research.audit import verify, verify_extraction
from research.excerpts import Pair, POLICIES, _joint, _menu, intervals
from research.feedback import summary
from research.retrieval import Index
from research.runtime import execute, run_once
from research.sources import Document
from research.workbench import Workbench


def library(*texts):
    index = Index([Document(str(i), f"Title {i}", f"https://example.org/{i}", t)
                   for i, t in enumerate(texts)])
    return index, Pair(index, [("Atlas Beacon", c) for c in index.chunks])


def enumerate_plans(units, parts, limit):
    # Brute force, deliberately no pruning or reuse of selection code.
    for flags in product((0, 1), repeat=len(units)):
        starts = [i for i, flag in enumerate(flags) if flag and (not i or not flags[i-1])]
        ends = [i for i, flag in enumerate(flags) if flag and (i+1 == len(units) or not flags[i+1])]
        if not 1 <= len(starts) <= parts:
            continue
        size = sum(units[j][1]-units[i][0] for i, j in zip(starts, ends))
        if size <= limit:
            value = sum(u[2] for f, u in zip(flags, units) if f) - .35*(len(starts)-1)
            yield size, value


class SelectionTests(TestCase):
    def test_frontier_matches_exhaustive_pair_optimization(self):
        rng = Random(71)
        for parts in (1, 2, 3):
            for _ in range(60):
                options, expected = [], []
                for side in range(2):
                    units, a = [], 0
                    for i in range(rng.randint(2, 7)):
                        b = a + rng.randint(1, 9)
                        units.append((a, b, rng.randrange(1, 40)/10))
                        a = b + rng.randrange(1, 4)
                    options.append(_menu(units, 22, parts))
                    expected.append(list(enumerate_plans(units, parts, 22)))
                best = max(x+y for n, x in expected[0] for m, y in expected[1] if n+m <= 22)
                spans = _joint(*options, 22)
                actual = sum(next(s for _, s, plan in choices if plan == chosen)
                             for choices, chosen in zip(options, spans))
                self.assertAlmostEqual(actual, best)

    def test_chinese_abbreviations_newlines_and_original_offsets(self):
        text = '  注意。不要删除！\r\nDr. Jones said "OK."  Next v1.5 is final.'
        self.assertEqual([text[a:b] for a, b in intervals(text)],
                         ['注意。', '不要删除！', 'Dr. Jones said "OK."', 'Next v1.5 is final.'])

    def test_noncontiguous_evidence_is_not_glued_together(self):
        first, last = "Atlas is here.", "Beacon is active."
        _, pair = library(first + " " + "irrelevant "*15 + ". " + last)
        result, = pair.select("multi", 48)
        self.assertEqual([pair.reads[0][1].text[a:b] for a, b in result], [first, last])
        self.assertEqual(len(pair.select("dynamic", 48)[0]), 1)

    def test_no_space_between_sentences_preserves_offsets(self):
        text = "Dr.Jones made v1.5 available.The next date?It is Friday."
        self.assertEqual([text[a:b] for a, b in intervals(text)],
                         ["Dr.Jones made v1.5 available.", "The next date?", "It is Friday."])
        self.assertEqual(list(intervals(text, spaced_only=True)), [(0, len(text))])
        _, pair = library("Atlas in 2000." + "Filler "*40 + "elsewhere.Beacon in 2001.")
        self.assertEqual(len(pair.select("multi", 52)[0]), 2)
        self.assertEqual(len(pair.select("old_multi", 52)[0]), 1)

    def test_long_window_pair_can_keep_original_local_context(self):
        _, pair = library("Atlas. " + "Parameter and its explanation. "*48, "Beacon.")
        self.assertEqual(pair.select("local"), pair.select("sliding"))

    def test_short_source_transfers_to_long_source(self):
        _, pair = library("Atlas.", "Beacon " + "x"*60 + ".")
        for method in ("multi", "dynamic", "lead_share", "transfer"):
            self.assertEqual(pair.select(method, 40), (((0, 6),), ((0, 68),)))
        for method in ("boundary", "matched", "equal_multi"):
            self.assertLessEqual(sum(b-a for p in pair.select(method, 40) for a, b in p), 46)

    def test_oversize_sentence_is_still_bounded(self):
        _, pair = library("Atlas " + "读"*700, "Beacon " + "B"*1200)
        for method in POLICIES:
            selection = pair.select(method)
            self.assertTrue(all(selection))
            self.assertLessEqual(sum(b-a for p in selection for a, b in p), 1040, method)

    def test_random_budgets_never_duplicate_or_invent_text(self):
        rng = Random(170)
        for _ in range(36):
            texts = [" ".join("例" * rng.randint(1, 8) + "。" for _ in range(i)) for i in (7, 11)]
            _, pair = library(*texts)
            cap = rng.randint(2, 42)
            for method in POLICIES:
                picks = pair.select(method, cap)
                n = sum(b-a for spans in picks for a, b in spans)
                self.assertLessEqual(n, sum(min(cap, len(t)) for t in texts) if method == "matched" else 2*cap)
                for spans, text in zip(picks, texts, strict=True):
                    previous = -1
                    self.assertGreater(len(spans), 0)
                    for a, b in spans:
                        self.assertTrue(previous < a < b <= len(text))
                        previous = b


class ExecutionTests(TestCase):
    def test_preserves_read_sequence_and_verifiable_separate_ids(self):
        index = Index([Document(str(i), f"Topic {i}", f"https://example.org/{i}",
                                f"Atlas {i}. " + ("Background "*95) + ". Beacon is active.")
                       for i in range(3)])
        with TemporaryDirectory() as root:
            for strategy in ("linked", "adaptive", "plan"):
                def run(policy):
                    folder, checked = run_once("Atlas Beacon?", index=index, strategy=strategy, reads=3,
                                               output=Path(root), excerpts=policy)
                    self.assertEqual(checked.ledger["call_count"], 0)
                    self.assertEqual(verify(folder).report, checked.report)
                    return checked.report
                old, new = run("sliding"), run("multi")
                def windows(r):
                    return [(e["doc"], e["start"], e["end"]) for e in r["events"] if e["action"] == "read"]
                self.assertEqual(windows(old), windows(new))
                self.assertEqual(len(new["evidence"]), 6)
                self.assertEqual(len(set(e["evidence_id"] for e in new["evidence"])), 6)
                self.assertEqual(new["status"], "evidence_only")

    def test_tampered_charges_fail_reverification(self):
        idx, _ = library("Atlas.", "Atlas is documented.")
        with TemporaryDirectory() as root:
            d, view = run_once("Atlas", index=idx, strategy="linked", reads=2, output=root, excerpts="matched")
            report = view.report
            event = next(e for e in report["events"] if e["action"] == "extract")
            event["characters"] += 1
            (d/"report.json").write_text(json.dumps(report), encoding="utf-8")
            (d/"events.jsonl").write_text("".join(json.dumps(e)+"\n" for e in report["events"]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "excerpt_charge_changed"):
                verify(d)

    def test_budget_violation_caught_even_with_consistent_total(self):
        events = [{"excerpts": "multi", "model_enabled": False, "action": "start"},
                  {"action": "read", "seq": 2, "start": 0, "end": 800},
                  {"action": "extract", "seq": 3, "read_seq": 2, "allowance": 520,
                   "characters": 521, "evidence_ids": ["a"]}]
        with self.assertRaisesRegex(ValueError, "excerpt_budget_exceeded"):
            verify_extraction(events, {"a": {"start": 0, "end": 521}})

    def test_custom_policy_cannot_start_paid_path(self):
        with patch("research.runtime.provider") as provider:
            for mode in ("model", "web"):
                with self.assertRaisesRegex(ValueError, "offline"):
                    execute("Atlas", mode=mode, excerpts="multi")
            provider.assert_not_called()

    def test_no_candidate_has_no_extraction(self):
        idx, _ = library("Atlas.")
        with TemporaryDirectory() as tmp:
            _, view = run_once("Unknown", index=idx, strategy="plan", reads=2, output=tmp, excerpts="multi")
            self.assertEqual(view.report["status"], "no_evidence")


class WorkbenchTests(TestCase):
    payload = {"question": "Atlas Beacon?", "library": "supplied", "strategy": "linked", "reads": 2,
               "texts": [{"title": "Atlas", "url": "https://example.org/1",
                          "text": "Atlas. " + "background "*100 + ". Beacon is active."},
                         {"title": "Beacon", "url": "https://example.org/2", "text": "Beacon."}]}

    def test_fixed_window_blind_comparison_reveals_only_after_vote(self):
        with TemporaryDirectory() as root, patch("research.workbench.choice", return_value=True):
            wb = Workbench(root, root)
            pair = wb.research(dict(self.payload, excerpts="compare_cards"))
            self.assertEqual(set(pair), {"type", "id", "arms", "question"})
            self.assertEqual([len(cards) for cards in pair["arms"]], [3, 2])
            self.assertFalse(wb.reports)
            vote = {"id": pair["id"], "pick": "A", "comment": "local test"}
            reveal = wb.review(vote)
            self.assertEqual(reveal["order"], [POLICIES["multi"], POLICIES["sliding"]])
            self.assertEqual(len(wb.reports), 2)
            counts = summary(root)
            self.assertEqual(counts["multi vs sliding | supplied | K=2 | strategy=linked"]["choice_multi"], 1)
            self.assertNotIn("local test", str(counts))
            with self.assertRaises(ValueError):
                wb.review(vote)

    def test_workbench_rejects_a_mixed_comparison_and_exports_matched_cap(self):
        with TemporaryDirectory() as root:
            wb = Workbench(root, root)
            for override in ({"strategy": "compare", "excerpts": "multi"}, {"excerpts": "unavailable"}):
                with self.assertRaises(ValueError):
                    wb.research(dict(self.payload, **override))
            result = wb.research(dict(self.payload, excerpts="matched"))
            self.assertIn(" / 527 字符", result["html"])
            self.assertIn(" / 527 字符", (wb.reports[result["id"]]/"report.md").read_text(encoding="utf-8"))
            self.assertIn("原滑窗", wb.research(self.payload)["html"])
