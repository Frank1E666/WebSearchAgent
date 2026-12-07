"""Validate, plan or smoke-test frozen-page QA. Live model use is explicit opt-in.

No .env loading. Default mode is validation; smoke blocks network. Gold labels
are only read by validation/scoring, never passed to the solver or smoke model.
"""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import sys
from types import SimpleNamespace
from unittest.mock import patch
from openai import APIError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from model_requests import ModelResponseProtocolError
from web_eval.data import dataset_report, load_dataset, public_case
from web_eval.scoring import score_case


class SmokeProvider:
    """Exercise tools from public inputs; never attempt to answer the real task."""
    def __init__(self, case, sources, arm, tool_protocol="native"):
        self.url = sources[case["source_ids"][0]]["url"]
        self.question = case["question"]
        self.arm, self.turn = arm, 0
        self.tool_protocol = tool_protocol
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __call__(self, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def tool(self, name, arguments):
        if self.tool_protocol == "native":
            return {"id": f"smoke-call-{self.turn}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}
        return "<tool_call>" + json.dumps({"name": name, "arguments": arguments}) + "</tool_call>"

    def create(self, **kwargs):
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Extract evidence relevant"):
            text = json.loads(messages[1]["content"])["webpage_content"]
            content = json.dumps({"evidence": [{"quote": text[:120]}] if text else [],
                                  "summary": "Offline interface check; no factual answer inferred."})
        elif messages[0]["role"] == "user":
            content = "Offline unverified notes. Use stored evidence references if needed."
        else:
            self.turn += 1
            if self.turn == 1:
                content = self.tool("visit", {"url": self.url, "goal": self.question})
            elif self.arm == "chunk_recall" and self.turn == 2:
                content = self.tool("recall", {})
            elif self.arm == "chunk_recall" and self.turn == 3:
                wrapped = messages[-1]["content"]
                payload = json.loads(wrapped if self.tool_protocol == "native" else
                                     wrapped.split("<tool_response>\n", 1)[1].split("\n</tool_response>", 1)[0])
                entries = payload.get("evidence", [])
                content = self.tool("recall", {"evidence_id": entries[0]["evidence_id"], "limit": 120}) if entries else self.final()
            else:
                content = self.final()
        tool_calls = [content] if isinstance(content, dict) else None
        message = SimpleNamespace(role="assistant", content=None if tool_calls else content,
                                  tool_calls=tool_calls)
        return SimpleNamespace(id=f"offline-smoke-{self.turn}", model=kwargs["model"],
                               choices=[SimpleNamespace(index=0, finish_reason="tool_calls" if tool_calls else "stop", message=message)],
                               usage=SimpleNamespace(prompt_tokens=8, completion_tokens=2, total_tokens=10))

    def final(self):
        value = '{"answer":"INSUFFICIENT_EVIDENCE","abstain":true,"citations":[]}'
        return value if self.tool_protocol == "native" else '<verify>Offline interface check, not a knowledge evaluation.</verify><answer>' + value + '</answer>'


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("validate", "plan", "smoke", "live"), default="validate")
    parser.add_argument("--dataset", type=Path, default=ROOT / "data/web_reading_dev_v2")
    parser.add_argument("--output", type=Path, required=True, help="New directory; existing evidence is never overwritten")
    parser.add_argument("--case-id", action="append")
    parser.add_argument("--model")
    parser.add_argument("--tool-protocol", choices=("native", "legacy"), default="native",
                        help="Native function calls by default; legacy is explicit archived-protocol replay")
    parser.add_argument("--limits", type=Path, help="JSON containing EvalLimits fields; same file for all arms")
    parser.add_argument("--execute-live", action="store_true")
    parser.add_argument("--budget-cny", type=float)
    parser.add_argument("--input-price-per-million", type=float)
    parser.add_argument("--output-price-per-million", type=float)
    parser.add_argument("--price-source", help="Official pricing URL plus checked date; required for live")
    parser.add_argument("--stage", choices=("standalone", "first", "second"), default="standalone",
                        help="Second stage requires a fresh, evidence-bound review of the first")
    parser.add_argument("--prerequisite-stage", type=Path)
    parser.add_argument("--stage-review", type=Path)
    args = parser.parse_args()
    if args.stage == "second":
        if args.prerequisite_stage is None or args.stage_review is None:
            parser.error("Second stage requires --prerequisite-stage and --stage-review")
    elif args.prerequisite_stage is not None or args.stage_review is not None:
        parser.error("Prerequisite evidence is only used with --stage second")
    report = dataset_report(args.dataset)
    metadata, sources, cases = load_dataset(args.dataset)
    if args.case_id:
        requested = set(args.case_id)
        cases = [c for c in cases if c["case_id"] in requested]
        if {c["case_id"] for c in cases} != requested:
            parser.error("Unknown case ID")
    from web_eval.harness import ARMS, EvalLimits, run_case
    limits = EvalLimits(**json.loads(args.limits.read_text(encoding="utf-8"))) if args.limits else EvalLimits()
    prices = (args.input_price_per_million, args.output_price_per_million)
    if any(p is not None and p < 0 for p in prices):
        parser.error("Prices cannot be negative")
    priced = all(p is not None for p in prices)
    per_trial_estimate = limits.task_tokens_estimate * max(prices) / 1_000_000 if priced else None
    trials = [(case, arm) for case in cases for arm in ARMS]
    plan = {"created_at": datetime.now(timezone.utc).isoformat(), "dataset": report,
            "stage": args.stage,
            "stage_acceptance": {"required_correct_arms": ["chunk"],
                                 "non_abstaining_answers_require_supported_citations": True},
            "tool_protocol": args.tool_protocol,
            "citation_protocol": "evidence_ids_v1" if args.tool_protocol == "native" else "quotes_v1",
            "completion_policy": {"enabled": args.tool_protocol == "native",
                                  "source_reads": "task_snapshot_reuse_then_finalize",
                                  "final_call_reserved_within_task_limit": 1,
                                  "final_input_reserve": "dynamic_conservative_estimate_at_least_configured_minimum",
                                  "sufficiency": "model_checkpoint_not_semantic_oracle"},
            "mode": args.mode, "protocol": "supplied_frozen_pages_no_planner_no_live_search",
            "case_ids": [c["case_id"] for c in cases], "arms": list(ARMS), "trials": len(trials),
            "model": args.model, "limits_per_trial": asdict(limits),
            "maximum_external_attempts": len(trials) * limits.task_calls,
            "total_estimated_token_envelope": len(trials) * limits.task_tokens_estimate,
            "pricing": {"input_per_million": prices[0], "output_per_million": prices[1],
                        "source": args.price_source, "budget_cny": args.budget_cny},
            "pessimistic_estimate_cny": len(trials) * per_trial_estimate if priced else None,
            "budget_boundary": "Estimate, not a provider currency hard cap; in-flight calls may exceed estimates. "
                               "No cache discounts assumed; missing usage is not free.",
            "source_sha256": {str(p.relative_to(ROOT)).replace('\\', '/'): hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in list((ROOT / 'web_eval').glob('*.py')) + list(ROOT.glob('*.py')) + [Path(__file__).resolve()]}}
    prerequisite = None
    if args.stage == "second":
        from web_eval.stage_gate import validate_prerequisite
        try:
            prerequisite = validate_prerequisite(args.prerequisite_stage, args.stage_review, plan)
        except ValueError as error:
            parser.error(str(error))
        plan["prerequisite"] = {"stage_directory": str(args.prerequisite_stage.resolve()),
                                "review_path": str(args.stage_review.resolve()),
                                "review_sha256": hashlib.sha256(args.stage_review.read_bytes()).hexdigest(),
                                "evidence_sha256": prerequisite["evidence_sha256"]}
    if args.mode == "live":
        if not (args.execute_live and args.model and args.budget_cny and priced and args.price_source):
            parser.error("Live requires explicit --execute-live, --model, budget, both prices and dated --price-source after user approval")
        if not os.getenv("DASHSCOPE_API_KEY"):
            parser.error("Set DASHSCOPE_API_KEY in the environment; do not put it in arguments or dataset files")
        if plan["pessimistic_estimate_cny"] > args.budget_cny:
            parser.error("Plan exceeds the specified budget; reduce case subset or limits before starting")
    args.output.mkdir(parents=True, exist_ok=False)
    write_json(args.output / "plan.json", plan)
    if args.mode in {"validate", "plan"}:
        write_json(args.output / "validation.json", report)
        print(json.dumps({"output": str(args.output), "cases": len(cases), "trials": len(trials), "model_calls": 0}, ensure_ascii=True))
        return
    # Rotate case/arm order deterministically rather than always running prefix
    # first. Real-model repeats and statistical validation are a later protocol.
    random.Random(20261207).shuffle(trials)
    records, human_review, mapping = [], [], []
    spent_estimate = 0
    batch_stop = None
    failed_trial_calls = 0
    with ExitStack() as stack:
        if args.mode == "smoke":
            from offline_test_support import blocked_network
            stack.enter_context(blocked_network())
            stack.enter_context(patch.dict(os.environ, {"DASHSCOPE_API_KEY": "offline-no-key"}))
        for index, (case, arm) in enumerate(trials):
            if args.mode == "live" and spent_estimate + per_trial_estimate > args.budget_cny:
                batch_stop = {"reason": "remaining_budget_insufficient", "completed_trials": len(records)}
                break
            public = public_case(case)
            provider = SmokeProvider(public, sources, arm, args.tool_protocol) if args.mode == "smoke" else None
            run_dir = args.output / "runs" / f"{case['case_id']}__{arm}"
            try:
                record = run_case(public, sources, arm, run_dir, model=args.model or "offline-smoke",
                                  limits=limits, provider=provider, allow_live=args.mode == "live",
                                  tool_protocol=args.tool_protocol)
            except (APIError, ModelResponseProtocolError) as error:
                # RunContext already persists admitted calls, including unknown
                # usage. Store only exception class/status, never response body.
                ledgers = list((run_dir / "runtime").glob("*/run.json"))
                failed_tokens = 0
                for path in ledgers:
                    ledger = json.loads(path.read_text(encoding="utf-8"))
                    failed_trial_calls += ledger["call_count"]
                    failed_tokens += ledger["accounted_tokens"]
                if args.mode == "live":
                    spent_estimate += failed_tokens * max(prices) / 1_000_000
                batch_stop = {"reason": "provider_api_error" if isinstance(error, APIError) else "provider_response_protocol_error",
                              "error_type": type(error).__name__,
                              "status_code": getattr(error, "status_code", None),
                              "case_id": case["case_id"], "arm": arm,
                              "completed_trials": len(records), "failed_trial_calls": failed_trial_calls,
                              "failed_trial_accounted_tokens": failed_tokens,
                              "runtime_paths": [str(p.resolve()) for p in ledgers]}
                break
            # Smoke predictions are deliberately non-answering test doubles.
            # Never publish their exact-match rates as model quality evidence.
            record["scores"] = score_case(case, record["prediction"], sources,
                                         execution_status=record.get("execution_status")) if args.mode == "live" else None
            record["quality_evaluation_performed"] = args.mode == "live"
            records.append(record)
            with (args.output / "records.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")
            if args.mode == "live":
                spent_estimate += record["runtime"]["accounted_tokens"] * max(prices) / 1_000_000
                review_id = hashlib.sha256(f"20261207:{index}:{case['case_id']}:{arm}".encode()).hexdigest()[:12]
                human_review.append({"review_id": review_id, "question": case["question"],
                                     "prediction": record["prediction"], "reference_answer": case["reference_answer"],
                                     "source_ids": case["source_ids"], "gold_evidence": case["evidence"],
                                     "answer_correct": None, "citation_entails_answer": None,
                                     "reviewer": None, "notes": "Pending human review; lexical/source checks are not semantic grading."})
                mapping.append({"review_id": review_id, "case_id": case["case_id"], "arm": arm})
                model_calls = [c for c in record["runtime"]["calls"] if c.get("model") is not None]
                unknown = [c["request_id"] for c in model_calls if c["provider_usage"] is None]
                exceeded = [c["request_id"] for c in model_calls
                            if c["provider_usage"] is not None and c["accounted_tokens"] > c["reserved_estimate"]]
                if unknown or exceeded or record["runtime"].get("stop_reason") == "usage_accounting_requires_review":
                    batch_stop = {"reason": "usage_accounting_requires_review", "case_id": case["case_id"],
                                  "arm": arm, "completed_trials": len(records),
                                  "usage_unknown_requests": unknown, "reservation_exceeded_requests": exceeded,
                                  "runtime_stop_reason": record["runtime"].get("stop_reason")}
                    break
                # Controlled executor stops are valid unsuccessful outcomes.
                # Malformed model outputs or reader protocol failures require
                # review before paying for another trial.
                reader_failures = []
                for page_path in record.get("page_result_paths", []):
                    page = json.loads(Path(page_path).read_text(encoding="utf-8"))
                    if (page["coverage"]["failed_chunks"] or
                            any(request["status"] == "failed" for request in page["requests"]) or page["stop_reason"] in {
                        "response_over_byte_limit", "response_over_provider_token_limit", "reader_protocol_error"}):
                        reader_failures.append(page_path)
                response_limit = record["runtime"].get("stop_reason") in {
                    "response_over_byte_limit", "response_over_provider_token_limit", "reader_protocol_error",
                    "empty_model_response", "tool_protocol_error", "invalid_model_response_envelope"}
                execution_invalid = not record["execution_audit"]["valid"]
                if not record["scores"]["protocol_valid"] or reader_failures or response_limit or execution_invalid:
                    batch_stop = {"reason": "protocol_requires_review", "case_id": case["case_id"],
                                  "arm": arm, "completed_trials": len(records),
                                  "invalid_final_output": (not record["scores"]["protocol_valid"] or
                                                           record["runtime"].get("stop_reason") == "final_answer_rejected"),
                                  "execution_audit": record["execution_audit"],
                                  "reader_failure_paths": reader_failures,
                                  "runtime_stop_reason": record["runtime"].get("stop_reason")}
                    break
    if batch_stop is not None:
        write_json(args.output / "batch_stop.json", batch_stop)
    write_json(args.output / "human_review.json", human_review)
    write_json(args.output / "review_mapping.keep_separate.json", mapping)
    checks = {"all_planned_trials_completed": len(records) == len(trials),
              "all_outputs_protocol_parseable": all(isinstance(r["prediction"], dict) for r in records),
              "all_execution_protocols_valid": all(r["execution_audit"]["valid"] for r in records),
              "all_model_answers_provenance_validated": all(r["answer_origin"] == "executor" or
                                                            r["final_answer_validation"]["passed"] for r in records),
              "each_call_has_one_ledger_entry": all(r["runtime"]["call_count"] == len(r["runtime"]["calls"]) for r in records),
              "task_call_limits_respected": all(r["runtime"]["call_count"] <= limits.task_calls for r in records),
              "recall_only_available_in_recall_arm": all(r["arm"] == "chunk_recall" or r["recall_call_count"] == 0 for r in records)}
    summary = {"mode": args.mode, "completed_trials": len(records), "checks": checks,
               "batch_stop_reason": batch_stop["reason"] if batch_stop else None,
               "quality_evaluation_performed": args.mode == "live", "cost_estimate_cny": spent_estimate if args.mode == "live" else None,
               "model_quality_results": "pending_live_run" if args.mode == "smoke" else "lexical checks in records; semantic results pending human review",
               "history_compacted_trials": sum(r["history_compacted"] for r in records),
               "recall_used_trials": sum(r["recall_call_count"] > 0 for r in records),
               "real_model_calls": 0 if args.mode == "smoke" else failed_trial_calls + sum(r["runtime"]["call_count"] for r in records)}
    summary["executor_stopped_trials"] = sum(r.get("answer_origin") == "executor" for r in records)
    if args.mode == "live":
        by_id = {c["case_id"]: c for c in cases}
        summary["lexical_results"] = {}
        for arm in ARMS:
            rows = [r for r in records if r["arm"] == arm]
            eligible = [r for r in rows if by_id[r["case_id"]]["answer_type"] != "explanation"]
            summary["lexical_results"][arm] = {
                "completed": len(rows), "exact_match_eligible": len(eligible),
                "exact_matches": sum(r["scores"]["answer_exact_match"] is True for r in eligible),
                "invalid_outputs": sum(not r["scores"]["protocol_valid"] for r in rows),
                "executor_stopped": sum(r.get("answer_origin") == "executor" for r in rows),
                "note": "Invalid outputs count as misses, not excluded. Explanation correctness requires human review."}
    write_json(args.output / "summary.json", summary)
    stage_audit = None
    if args.mode == "live" and args.stage != "standalone":
        from web_eval.stage_gate import audit_stage
        stage_audit = audit_stage(args.output)
        write_json(args.output / "stage_audit.json", stage_audit)
    print(json.dumps({"output": str(args.output), **summary}, ensure_ascii=True))
    if batch_stop is not None:
        raise SystemExit("Batch stopped; inspect batch_stop.json before any further model calls")
    if args.mode == "smoke" and not all(checks.values()):
        raise SystemExit("Smoke check failed; inspect saved records")
    if stage_audit is not None and not stage_audit["technical_passed"]:
        raise SystemExit("Stage integrity check failed; inspect stage_audit.json before further calls")


if __name__ == "__main__":
    main()
