"""Two-stage model pilot. Generate one plan per question, then isolate both readers."""
import argparse
from decimal import Decimal
from pathlib import Path
import sys
from run_context import RunContext, RunStopped, bind_run
from model_requests import ModelResponseProtocolError

from .agent import save_json
from .audit import require, response_path, saved_exchange, verify
from .budget import audit_budget
from .policy import MODEL, ProtocolError, parse_plan
from .retrieval import Index
from .runtime import (MAX_UNITS, PLAN_SECONDS, PLAN_UNITS, confirm_limit, cost_ceiling,
                      provider, run_once, usage_cost)
from .sources import DATA, DEFAULT_CACHE, digest, load_library, read_json

STAGES = {1: ("frame-02",), 2: ("frame-10", "unknown-003")}
ARMS = ("plan", "adaptive")
READS = 4
QUESTIONS = sum(map(len, STAGES.values()))
PAIR_UNITS = PLAN_UNITS + len(ARMS) * (MAX_UNITS - PLAN_UNITS)


def frozen_plan():
    code = Path(__file__).parent
    return {"model": MODEL, "planner_limit": PLAN_UNITS, "arm_limit": MAX_UNITS - PLAN_UNITS,
            "max_reads": READS, "arms": list(ARMS), "web": False,
            "stages": [list(q) for q in STAGES.values()], "ceiling_cny": str(cost_ceiling(QUESTIONS, units=PAIR_UNITS)),
            "sources": {p.name: digest(p.read_bytes()) for p in
                        [DATA / "questions.json", DATA / "frameworks.json", code / "agent.py", code / "audit.py",
                         DATA.parent / "web_reading_dev_v2/sources.json", code / "sources.py", code.parent / "page_reader.py",
                         code.parent / "evidence_store.py",
                         code / "policy.py", code / "retrieval.py", code / "runtime.py", code / "trial.py",
                         code.parent / "run_context.py", code.parent / "model_requests.py",
                         code.parent / "model_errors.py", code / "budget.py"]}}


def single_run(folder):
    runs = list(folder.iterdir())
    require(len(runs) == 1, "missing_or_duplicate_run")
    return runs[0]


def generate_plan(folder, question, model):
    ctx = RunContext(folder, max_calls=1, max_tokens_estimate=PLAN_UNITS, timeout_seconds=PLAN_SECONDS)
    status = "failed"
    try:
        with bind_run(ctx):
            model.plan(question, READS)
        status = "finished"
    except (ProtocolError, ModelResponseProtocolError, RunStopped) as error:
        ctx.cancel(str(error), category=getattr(error, "category", None))
        raise
    finally:
        ctx.finish(status)


def read_plan(folder, question):
    """Both arms get only the validated goal/query pairs, never each other's observations."""
    run = single_run(folder)
    ledger = read_json(run / "run.json")
    require(ledger["status"] == "finished" and len(ledger["calls"]) == 1 and
            ledger["calls"][0]["purpose"] == "research_plan" and ledger["accounted_tokens"] <= PLAN_UNITS,
            "invalid_planning_receipt")
    payload, plan = saved_exchange(run, ledger["calls"][0])
    require(payload == {"question": question, "max_tasks": READS, "read_budget": READS}, "wrong_planning_input")
    parse_plan(plan, READS)
    return plan, {"run_id": ledger["run_id"], "tokens": ledger["accounted_tokens"],
                  "cny_estimate": str(usage_cost(ledger)), "calls": 1,
                  "sha256": digest(response_path(run, ledger["calls"][0]).read_bytes())}


def receipt(folder, qid, arm, question, plan):
    run = single_run(folder)
    v = verify(run)
    ledger, report = v.ledger, v.report
    require(report["question"] == question and report["strategy"] == arm and report["events"][0]["model_enabled"]
            and report["events"][0]["source_mode"] == "library" and report["events"][0]["max_reads"] == READS,
            "wrong_trial_arm")
    start = report["events"][1]
    require(start["action"] == "plan" and start["shared"] and
            [(t["goal"], t["query"]) for t in start["tasks"]] == parse_plan(plan, READS), "different_initial_plan")
    require(ledger["call_count"] == len(ledger["calls"]) <= READS + 1 and not ledger["usage_unknown_count"]
            and all(c["model"] == MODEL and c["status"] == "finished" and c["provider_usage"]
                    and c["purpose"] in ("research_review", "main_final") for c in ledger["calls"])
            and ledger["accounted_tokens"] <= MAX_UNITS - PLAN_UNITS, "invalid_billing_receipt")
    require(not report["findings"] or any(c["purpose"] == "main_final" for c in ledger["calls"]), "missing_writer")
    return {"qid": qid, "strategy": arm, "run_id": report["run_id"], "status": report["status"],
            "calls": ledger["call_count"], "reads": report["reads"], "tokens": ledger["accounted_tokens"],
            "cny_estimate": str(usage_cost(ledger)), "findings": len(report["findings"]),
            "omitted_notes": sum(bool(e.get("note_warning")) for e in report["events"]),
            "blocked_rewrites": sum(e["action"] == "rewrite_blocked" for e in report["events"]),
            "sha256": digest((run / "report.json").read_bytes())}


def run_stage(output, stage, approved_cny, cache=DEFAULT_CACHE):
    confirm_limit(approved_cny, len(STAGES[1]) if stage == 1 else QUESTIONS, units=PAIR_UNITS)
    output = Path(output)
    questions = {q["id"]: q for q in read_json(DATA/"questions.json")}
    libraries = {lib: Index(load_library(lib, cache)) for lib in ("python", "frameworks")}
    if stage == 1:
        output.mkdir(parents=True, exist_ok=False)
        save_json(output / "plan.json", frozen_plan())
    elif stage == 2:
        require(read_json(output / "plan.json") == frozen_plan(), "trial_configuration_changed")
        initial = read_json(output / "stage1"/"receipt.json")
        qid = STAGES[1][0]
        case = output / "stage1" / qid
        question = questions[qid]["question"]
        plan, planning = read_plan(case / "planner", question)
        require(read_json(case / "planning.json") == planning, "first_stage_plan_changed")
        require(initial == [receipt(case/arm, qid, arm, question, plan) for arm in ARMS],
                "first_stage_receipt_changed")
        require(all(row["findings"] and row["status"] == "draft" for row in initial), "first_stage_incomplete")
    else:
        raise ValueError("Expected stage 1 or 2")
    stage_dir = output / f"stage{stage}"
    stage_dir.mkdir(exist_ok=False)
    model = provider()
    try:
        rows = _run_cases(stage_dir, stage, questions, libraries, model)
    finally:
        # Stopped trials need a budget record too. Only completed stages have receipt.json.
        if any(stage_dir.glob("*/*/*/run.json")):
            save_json(stage_dir / "budget.json", audit_budget(stage_dir))
    save_json(stage_dir / "receipt.json", rows)
    return rows


def _run_cases(stage_dir, stage, questions, libraries, model):
    rows = []
    for qid in STAGES[stage]:
        q = questions[qid]
        case = stage_dir / qid
        generate_plan(case / "planner", q["question"], model)
        plan, planning = read_plan(case / "planner", q["question"])
        save_json(case / "planning.json", planning)
        print(qid, "shared planning", planning, flush=True)
        for arm in ARMS:
            folder = case / arm
            run_once(q["question"], index=libraries[q["corpus"]], strategy=arm, reads=READS,
                     output=folder, model=model, shared_plan=plan)
            row = receipt(folder, qid, arm, q["question"], plan)
            rows.append(row)
            print(row, flush=True)
            if stage == 1:
                require(row["findings"] > 0, "first_stage_no_cited_findings")
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--execute-stage", type=int, choices=(1, 2))
    p.add_argument("--approved-cny", type=Decimal)
    p.add_argument("--output", type=Path)
    p.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = p.parse_args()
    if not args.execute_stage:
        calls = 1 + len(ARMS) * (READS + 1)
        print(f"Dry plan only. One planner per question, {calls} calls per pair, {QUESTIONS*calls} total. "
              f"Stage 1 ceiling {cost_ceiling(units=PAIR_UNITS)} CNY. "
              f"Combined ceiling {cost_ceiling(QUESTIONS, units=PAIR_UNITS)} CNY. "
              "0 searches. No credentials loaded.")
        sys.exit(0)
    if not args.output:
        p.error("--output required for a new trial")
    sys.tracebacklimit = 0
    try:
        run_stage(args.output, args.execute_stage, args.approved_cny, args.cache)
    except (OSError, ValueError, RunStopped, ModelResponseProtocolError) as e:
        print("Trial stopped:", type(e).__name__, str(e), file=sys.stderr)
        sys.exit(1)
