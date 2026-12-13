import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from research.feedback import summary
from research.hotpot import make_index, predict
from research.hotpot_diagnostics import inspect_links, support
from research.hotpot_score import reference, measure, paired
from research.retrieval import Index, title_pattern
from research.runtime import run_once
from research.sources import Document, digest, read_json, ROOT
from research.workbench import Workbench

SAMPLE = {"title": ["Orchid Road", "Example film", "Other film", "June Smith"],
          "sentences": [["Orchid Road contains a cinema."], ["Example film was written by June Smith."],
                        ["Unrelated film. The film was released yesterday."], ["She taught Latin."]]}
QUESTION = "Who wrote Example film?"


class Navigation(TestCase):
    def test_document_names_need_a_real_word_match(self):
        self.assertFalse(title_pattern("Bea").search("Beacon"))
        self.assertIsNotNone(title_pattern("Dinosaur (film)").search("Dinosaur?"))
        self.assertIsNone(title_pattern("of"))
        self.assertIsNotNone(title_pattern("福州").search("福建福州人"))

    def test_expand_only_from_a_previously_read_window(self):
        index = make_index(SAMPLE)
        linked = predict(index, QUESTION, "linked")
        self.assertEqual([r[0] for r in linked["windows"][:2]], [1, 3])
        self.assertEqual(inspect_links(SAMPLE, linked), 1)
        self.assertEqual(predict(index, QUESTION, "titles")["links"], [])
        edge = linked["links"][0]
        edge[1] = 0
        with self.assertRaisesRegex(ValueError, "unread_reference"):
            inspect_links(SAMPLE, linked)

    def test_unseen_tail_cannot_create_a_link(self):
        doc = Document("a", "A subject", "https://case.org/a", "Example film. " + "plain "*900 + "June Smith")
        idx = Index([doc, Document("b", "June Smith", "https://case.org/b", "History.")])
        first, _ = idx.next_read("Example film", "linked", set(), [])
        self.assertNotIn("June Smith", first.text)
        _, edge = idx.next_read("Example film", "linked", {first.key}, [first])
        self.assertIsNone(edge)

    def test_workbench_and_fast_path_share_the_selector(self):
        with TemporaryDirectory() as output:
            index = make_index(SAMPLE)
            _, view = run_once(QUESTION, index=index, strategy="linked", reads=2, output=output)
            reads = [e["doc"] for e in view.report["events"] if e["action"] == "read"]
            self.assertEqual(reads, ["d1", "d3"])
            self.assertEqual([e["name"] for e in view.report["events"] if e["action"] == "follow_source"],
                             ["June Smith"])
            self.assertEqual(view.ledger["call_count"], 0)

    def test_named_first_uses_explicit_objects_before_new_links(self):
        idx = make_index(SAMPLE)
        initial = next(c for c in idx.chunks if c.doc.title == "Example film")
        second, edge = idx.next_read("Example film and Orchid Road", "named_first", {initial.key}, [initial])
        self.assertEqual(second.doc.title, "Orchid Road")
        self.assertIsNone(edge)

    def test_label_edge_cases_are_misses(self):
        supplied = {"title": ["A", "B"], "sentences": [[" ab ", " xyz "], ["cd"]]}
        labels = {"title": ["A", "B", "A", "C"], "sent_id": [1, 0, 3, 0]}
        docs, spans = reference(supplied, labels)
        self.assertEqual(spans, [(0, 5, 8), (1, 0, 2), None, None])
        self.assertEqual(support({"context": supplied, "supporting_facts": labels}), spans)
        value = measure(supplied, [[0, 5, 8], [1, 0, 2]], docs, spans)
        self.assertEqual((value["sentences"], value["full"], value["all_sources"]), (2, 0, 0))

    def test_paired_differences_are_per_question(self):
        rows = [{"a": {"full": a}, "b": {"full": b}} for a,b in [(1,1),(1,0),(0,1),(0,0)]]
        outcome = paired(rows, "a", "b")
        self.assertEqual((outcome["wins"], outcome["ties"], outcome["losses"], outcome["difference_pp"]),
                         (1, 2, 1, 0))

    def test_external_artifacts_remain_consistent(self):
        folder = ROOT/"docs"/"research-v1"/"results"
        for name in ("hotpot", "cards"):
            stats = read_json(folder/name/"metrics.json")
            for key in ("predictions", "scored"):
                self.assertEqual(digest((folder/name/(key+".jsonl.gz")).read_bytes()), stats[key+"_sha256"])
            data = stats["2"]["all"]
            counts = data["linked_vs_titles"]
            self.assertEqual(data["n"], 7405)
            self.assertEqual(counts["wins"]+counts["ties"]+counts["losses"], data["n"])
            self.assertEqual(counts["wins"]-counts["losses"], data["linked"]["full"]-data["titles"]["full"])


class WorkbenchTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.wb = Workbench(self.out, self.out/"no-cache")
        self.args = {"question": QUESTION, "strategy": "compare_link", "library":"supplied", "reads":2,
                     "texts":[{"title":title, "text":"".join(parts),"url":f"https://example.org/{i}"}
                              for i, (title,parts) in enumerate(zip(SAMPLE["title"], SAMPLE["sentences"]))]}

    def test_offline_only_accepts_explicit_payload(self):
        self.assertEqual(list(self.wb.catalogue()), ["python"])
        for options in [{"mode":"web"}, {"strategy":"unknown"}, {"library":"../somewhere"},
                        {"texts":[]}, {"reads": True}, {"reads":1000}, {"question":" "},
                        {"texts":self.args["texts"]*2}, {"texts":[self.args["texts"][0]]*2}]:
            with self.assertRaises(ValueError):
                self.wb.research(self.args | options)

    def test_blind_feedback_revealed_once_and_comments_not_summarized(self):
        with patch("research.workbench.choice", return_value=True):
            pair = self.wb.research(self.args)
        self.assertNotIn("order", pair)
        self.assertEqual(len(pair["arms"]), 2)
        self.assertEqual(self.wb.reports, {})
        self.assertEqual(next(iter(summary(self.out).values()))["incomplete"], 1)
        vote = {"id": pair["id"], "pick": "A", "comment": "test-comment"}
        result = self.wb.review(vote)
        self.assertEqual(result["order"][0], "沿来源追查")
        with self.assertRaises(ValueError):
            self.wb.review(vote)
        stats = summary(self.out)
        self.assertNotIn("test-comment", json.dumps(stats))
        self.assertEqual(next(iter(stats.values()))["choice_linked"], 1)

    def test_identical_pair_is_not_a_win(self):
        pair = self.wb.research(self.args | {"strategy":"compare"})
        self.assertEqual(pair["arms"][0], pair["arms"][1])
        self.assertTrue(self.wb.review({"id":pair["id"],"pick":"A","comment":""})["identical"])
        counts = next(iter(summary(self.out).values()))
        self.assertEqual((counts["identical"], counts["distinct"]), (1,0))
