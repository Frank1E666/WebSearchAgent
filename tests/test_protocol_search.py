"""Small synthetic snapshots for offline evidence and ranking regressions."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from evidence_store import EvidenceError, EvidenceStore
from protocol_search.__main__ import citations
from protocol_search.benchmark import evaluate
from protocol_search.index import Index, expand, sections

RAW = ("\ufeffFront matter\n   1.  In the table of contents\n"
       "1.  Dynamic Table\n\n   Entry capacity.\n"
       "2.2.3.  Invalid References\n\n   Invalid lookup.\n"
       "3.  References\n\n   Bibliography.\n"
       "3.1.  Normative References\n\n   RFC 123.\n"
       "Appendix A.  Example\n\n   Demonstration.\n"
       "Acknowledgments\n\n   Thanks.\n").encode()
SHA = hashlib.sha256(RAW).hexdigest()


class ProtocolSearchTests(unittest.TestCase):
    def setUp(self):
        self.index = Index(sections("9204", RAW, SHA))

    def test_boundaries_include_technical_references_but_skip_bibliography(self):
        self.assertEqual([s.key for s in self.index.docs], ["9204#1", "9204#2.2.3", "9204#A"])
        invalid = self.index.docs[1]
        self.assertEqual(invalid.text, "2.2.3.  Invalid References\n\n   Invalid lookup.")
        self.assertEqual(invalid.start, RAW.decode().index("2.2.3."))
        self.assertNotIn("Thanks", self.index.docs[-1].text)
        self.assertTrue(self.index.docs[-1].url.endswith("#appendix-A"))

    def test_drift_before_indexing(self):
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            list(sections("9204", RAW + b"!", SHA))

    def test_export_is_bound_to_a_run_and_an_exact_utf8_slice(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "rfc9204.txt"
            source.write_bytes(RAW)
            result = citations(self.index, "Invalid References", root, root)
            run_id = result["run_id"]
            folder = root / run_id
            self.assertEqual(json.loads((folder / "result.json").read_text("utf-8")), result)
            item, = result["citations"]
            ev = item["evidence_id"]
            store = EvidenceStore(folder, run_id)
            materialized = store.materialize_citation(ev, evidence_ids={ev})
            for field in ("evidence_id", "url", "start", "end", "quote", "snapshot_sha256", "offset_unit"):
                self.assertEqual(item[field], materialized[field])
            self.assertEqual(item["snapshot_sha256"], SHA)
            self.assertEqual(item["quote"], RAW.decode()[item["start"]:item["end"]])
            source.write_bytes(RAW + b"!")
            with self.assertRaisesRegex(EvidenceError, "snapshot_changed"):
                store.materialize_citation(ev, evidence_ids={ev})

    def test_no_guessed_results_and_longest_phrase(self):
        self.assertEqual(self.index.search("zyxxyz 遥远星系"), [])
        pairs = [("动态表", "dynamic table"), ("表", "table")]
        self.assertEqual(expand("动态表", pairs), pairs[:1])

    def test_multi_section_case_needs_every_section(self):
        cases = [{"id": "two", "question": "dynamic", "gold": ["9204#1", "9204#A"]},
                 {"id": "one", "question": "动态表", "gold": ["9204#1"]}]
        report = evaluate(self.index, cases)
        rows = report["runs"]["protocol"]["rows"]
        self.assertEqual(rows[0]["missing_at_5"], ["9204#A"])
        self.assertEqual(report["paired_at_5"]["neither"], ["two"])
        self.assertEqual(report["paired_at_5"]["gains"], ["one"])

    def test_unindexed_labels_stop_the_benchmark(self):
        with self.assertRaisesRegex(ValueError, "Missing reference sections"):
            evaluate(self.index, [{"id": "typo", "question": "abc", "gold": ["9204#999"]}])
