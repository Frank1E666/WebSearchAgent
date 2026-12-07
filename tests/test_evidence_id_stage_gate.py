"""Offline materialization audits; synthetic evidence can never authorize live work."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from action_protocol import ExecutionState
from evidence_store import EvidenceStore
from final_answer import validate_final_answer
from offline_test_support import blocked_network
from web_eval.stage_gate import audit_stage, validate_prerequisite


def write(path, value, *, lines=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(json.dumps(v, ensure_ascii=False) for v in value) if lines else json.dumps(value, ensure_ascii=False)
    path.write_text(content, encoding="utf-8")


class EvidenceIdStageGateTests(unittest.TestCase):
    def setUp(self):
        self.network = blocked_network()
        self.network.__enter__()
        self.addCleanup(self.network.__exit__, None, None, None)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.stage = Path(self.temp.name) / "stage"
        self.run = self.stage / "runs" / "case1__chunk"
        self.runtime_dir = self.run / "runtime" / "task1"
        self.runtime_dir.mkdir(parents=True)
        self.url = "https://example.invalid/source"
        self.source_urls = {"source1": self.url}
        text = "The exact source says finally\nblock."
        self.snapshot = self.runtime_dir / "pages" / "snapshot.txt"
        self.snapshot.parent.mkdir()
        self.snapshot.write_bytes(text.encode())
        self.page = {"source_id": "source1", "url": self.url, "status": "complete",
                     "source_kind": "synthetic_offline_fixture", "snapshot_path": str(self.snapshot),
                     "snapshot_sha256": hashlib.sha256(self.snapshot.read_bytes()).hexdigest(),
                     "evidence": [{"start": 0, "end": len(text), "quote": text}],
                     "coverage": {"processed_chunks": [0], "failed_chunks": 0}}
        self.store = EvidenceStore(self.runtime_dir, "task1")
        self.store.add_page(self.page)
        self.evidence_id = self.page["evidence"][0]["evidence_id"]
        self.model_answer = {"answer": "The source has a block.", "abstain": False,
                             "citations": [{"evidence_id": self.evidence_id}]}
        self.plan = {"mode": "live", "stage": "first", "model": "test-model", "tool_protocol": "native",
                     "citation_protocol": "evidence_ids_v1", "case_ids": ["case1"], "arms": ["chunk"], "trials": 1,
                     "limits_per_trial": {"task_calls": 4, "task_tokens_estimate": 100},
                     "completion_policy": {"enabled": True}, "dataset": {"fingerprint": "f" * 64},
                     "stage_acceptance": {"required_correct_arms": ["chunk"],
                                          "non_abstaining_answers_require_supported_citations": True},
                     "source_sha256": {"source.py": "a" * 64}}
        self.inputs_path = self.run / "model_inputs.jsonl"
        self.events_path = self.runtime_dir / "action_events.jsonl"
        self.make_returned_trace()
        self.page_path = self.snapshot.parent / "result.json"
        write(self.page_path, self.page)
        usage = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
        self.response_path = self.runtime_dir / "model_responses" / "final.json"
        self.response = {"kind": "sdk_decoded_response_not_http_bytes", "status": "received",
                         "requested_model": "test-model", "purpose": "main_final",
                         "response": {"id": "synthetic-response", "usage": usage,
                                      "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(self.model_answer)}}]}}
        write(self.response_path, self.response)
        ledger_path = self.runtime_dir / "run.json"
        runtime = {"run_id": "task1", "status": "finished", "stop_reason": None, "call_count": 1,
                   "accounted_tokens": 6, "usage_unknown_count": 0, "in_flight_count": 0,
                   "in_flight_reservation": 0, "result_path": str(ledger_path), "calls": [{
                       "request_id": "task1:1", "model": "test-model", "purpose": "main_final",
                       "status": "finished", "outcome": "returned", "accounted_tokens": 6,
                       "reserved_estimate": 10, "provider_usage": usage, "response_path": str(self.response_path)}]}
        write(ledger_path, runtime)
        raw = self.response["response"]["choices"][0]["message"]["content"]
        validation = validate_final_answer(raw, self.store, checked_urls={self.url},
                                           returned_evidence_ids={self.evidence_id}, source_urls=self.source_urls,
                                           citation_protocol="evidence_ids_v1")
        materialized = validation["materialized_answer"]
        self.record = {"case_id": "case1", "arm": "chunk", "model": "test-model", "tool_protocol": "native",
                       "citation_protocol": "evidence_ids_v1", "limits": self.plan["limits_per_trial"],
                       "provider_kind": "live", "prediction": materialized, "parse_error": None,
                       "quality_evaluation_performed": True, "answer_origin": "model", "execution_status": "finished",
                       "execution_audit": self.execution, "final_answer_validation": validation,
                       "model_input_trace": str(self.inputs_path), "page_result_paths": [str(self.page_path)],
                       "runtime": runtime, "raw_result": {"model_answer_raw": raw,
                           "citation_protocol": "evidence_ids_v1", "prediction": json.dumps(materialized)}}
        self.summary = {"mode": "live", "quality_evaluation_performed": True, "batch_stop_reason": None,
                        "completed_trials": 1, "real_model_calls": 1, "checks": {"complete": True}}
        self.save()

    def make_returned_trace(self):
        raw = json.dumps(self.page, ensure_ascii=False)
        self.events_path.write_text("", encoding="utf-8")
        state = ExecutionState(self.events_path)
        state.returned("visit", raw, round=1, tool_call_id="visit1")
        self.execution = state.summary()
        self.inputs = [{"purpose": "main_final", "synthetic_fixture": True, "messages": [
            {"role": "system", "content": "Synthetic ID selection fixture"},
            {"role": "user", "content": "Available tools: visit\nSupplied sources: " + json.dumps([
                {"source_id": "source1", "url": self.url}]) + "\nQuestion: fixture"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "visit1", "type": "function",
                "function": {"name": "visit", "arguments": json.dumps({"url": self.url, "goal": "fixture"})}}]},
            {"role": "tool", "tool_call_id": "visit1", "content": raw}]}]
        write(self.inputs_path, self.inputs, lines=True)

    def save(self):
        write(self.stage / "plan.json", self.plan)
        write(self.stage / "records.jsonl", [self.record], lines=True)
        write(self.stage / "summary.json", self.summary)
        write(self.run / "record.json", self.record)

    def rejected(self, fragment):
        result = audit_stage(self.stage)
        self.assertFalse(result["structural_passed"], result["reasons"])
        self.assertTrue(any(fragment in reason for reason in result["reasons"]), result["reasons"])
        self.assertFalse(result["stage2_allowed"])

    def test_recomputed_conversion_accepts_structure_but_not_synthetic_live_claim(self):
        before = {p: p.read_bytes() for p in self.stage.rglob("*") if p.is_file()}
        result = audit_stage(self.stage)
        self.assertTrue(result["structural_passed"], result["reasons"])
        self.assertFalse(result["technical_passed"])
        self.assertFalse(result["stage2_allowed"])
        self.assertTrue(all(p.read_bytes() == content for p, content in before.items()))
        self.assertEqual(set(before), {p for p in self.stage.rglob("*") if p.is_file()})

    def test_materialized_quote_cannot_be_edited_even_in_both_saved_fields(self):
        self.record["prediction"]["citations"][0]["quote"] = "finally\n block."
        self.record["raw_result"]["prediction"] = json.dumps(self.record["prediction"])
        self.save()
        self.rejected("recomputed conversion")

    def test_sdk_selection_must_match_recorded_selection(self):
        body = deepcopy(self.model_answer)
        body["citations"][0]["evidence_id"] = "unknown-id"
        self.response["response"]["choices"][0]["message"]["content"] = json.dumps(body)
        write(self.response_path, self.response)
        self.rejected("SDK selection differs")

    def test_index_cannot_redirect_existing_id_to_another_source_span(self):
        saved = json.loads(self.store.path.read_text())
        saved["evidence"][self.evidence_id]["start"] = 1
        write(self.store.path, saved)
        self.rejected("ID does not bind")

    def test_index_snapshot_cannot_escape_stage(self):
        saved = json.loads(self.store.path.read_text())
        saved["evidence"][self.evidence_id]["snapshot_path"] = str(self.stage.parent / "outside.txt")
        write(self.store.path, saved)
        self.rejected("outside stage")

    def test_changed_snapshot_rejected(self):
        self.snapshot.write_text("changed snapshot", encoding="utf-8")
        self.rejected("snapshot")

    def test_unreturned_id_cannot_be_added_only_to_event_log(self):
        events = [json.loads(line) for line in self.events_path.read_text().splitlines()]
        events[0]["returned_evidence_ids"].append("invented-id")
        write(self.events_path, events, lines=True)
        self.rejected("eligibility differs")

    def test_tool_payload_hash_must_match_returned_event(self):
        self.inputs[0]["messages"][-1]["content"] += " "
        write(self.inputs_path, self.inputs, lines=True)
        self.rejected("model-visible tool payload")

    def test_returned_quote_must_still_match_snapshot_when_hashes_are_recomputed(self):
        self.page["evidence"][0]["quote"] = "a forged returned quote"
        self.make_returned_trace()
        self.record["execution_audit"] = self.execution
        self.save()
        self.rejected("returned evidence quote differs")

    def test_source_id_is_recomputed_from_original_supplied_manifest(self):
        self.record["prediction"]["citations"][0]["source_id"] = "another-source"
        self.save()
        self.rejected("recomputed conversion")

    def test_record_and_plan_require_same_protocol(self):
        self.record["citation_protocol"] = "quotes_v1"
        self.save()
        self.rejected("citation_protocol differs")

    def test_saved_raw_selection_cannot_be_rewritten(self):
        self.record["raw_result"]["model_answer_raw"] = "rewritten selection"
        self.save()
        self.rejected("saved raw/model/materialized")

    def test_protocol_cannot_change_between_stages(self):
        accepted = {"stage2_allowed": True, "reasons": [], "plan": self.plan}
        current = dict(self.plan, stage="second", case_ids=["case2"], citation_protocol="quotes_v1")
        with patch("web_eval.stage_gate.audit_stage", return_value=accepted):
            with self.assertRaisesRegex(ValueError, "citation_protocol differs"):
                validate_prerequisite(self.stage, "review.json", current)


if __name__ == "__main__":
    unittest.main()
