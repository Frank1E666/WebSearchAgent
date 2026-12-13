"""Model-only accounting from local ledgers. Provider bills are never inferred."""
from collections import Counter
from decimal import Decimal
from pathlib import Path

from run_context import usage_total
from .policy import MODEL
from .sources import read_json

MAX_UNITS = 64_000
INPUT_RATE = Decimal("0.8")
OUTPUT_RATE = Decimal("2.7")


def cost_ceiling(count=1, *, units=MAX_UNITS):
    # Value every reserved unit at the higher configured rate.
    return units * max(INPUT_RATE, OUTPUT_RATE) * count / 1_000_000


def summarize(ledgers):
    """One row per admitted call, including a shared planner exactly once."""
    seen = set()
    stops = Counter()
    counts = Counter()
    prompt = completion = unknown = pending = 0
    for run in ledgers:
        if run["run_id"] in seen:
            raise ValueError("duplicate_run")
        seen.add(run["run_id"])
        calls = run["calls"]
        if (len(calls) != run["call_count"] or len({c["request_id"] for c in calls}) != len(calls)
                or sum(c["accounted_tokens"] or 0 for c in calls) != run["accounted_tokens"]):
            raise ValueError("inconsistent_run_ledger")
        if run["status"] in ("stopped", "failed"):
            stops[run.get("stop_category") or "unclassified"] += 1
        for call in calls:
            if call["model"] is None:
                counts["non_model"] += 1
                continue
            if call["model"] != MODEL:
                raise ValueError("unknown_cost")
            counts["model"] += 1
            counts["failed"] += call["outcome"] == "failed"
            if call["reserved_estimate"] != call["input_estimate"] + call["output_reservation"]:
                raise ValueError("invalid_reservation")
            if call["status"] == "in_flight":
                counts["pending"] += 1
                pending += call["reserved_estimate"]
                continue
            u = call["provider_usage"]
            if call["status"] == "usage_unknown":
                if u is not None or call["accounted_tokens"] != call["reserved_estimate"]:
                    raise ValueError("invalid_reservation")
                counts["unknown"] += 1
                unknown += call["reserved_estimate"]
                continue
            total = usage_total(u)
            if total is None or "prompt_tokens" not in u or total != call["accounted_tokens"]:
                raise ValueError("invalid_usage_receipt")
            counts["known"] += 1
            if call.get("response_model") not in (None, MODEL):
                counts["unpriced"] += 1
            prompt += u["prompt_tokens"]
            completion += u["completion_tokens"]
    known_cost = (prompt * INPUT_RATE + completion * OUTPUT_RATE) / 1_000_000
    reserve = cost_ceiling(units=unknown + pending)
    complete = not counts["unknown"] and not counts["pending"]
    return {
        "model": MODEL, "runs": len(seen), "stop_categories": dict(stops),
        "model_calls": counts["model"], "failed_model_calls": counts["failed"],
        "non_model_calls_excluded": counts["non_model"],
        "known_usage_calls": counts["known"], "usage_unknown_calls": counts["unknown"],
        "in_flight_calls": counts["pending"],
        "known_prompt_tokens": prompt, "known_completion_tokens": completion,
        "known_usage_tokens": prompt + completion, "unknown_reserved_units": unknown,
        "total_usage_tokens": prompt + completion if complete else None,
        "in_flight_reserved_units": pending, "occupied_units": prompt + completion + unknown + pending,
        "rates_cny_per_million": {"input": str(INPUT_RATE), "output": str(OUTPUT_RATE)},
        "unpriced_usage_calls": counts["unpriced"],
        "known_usage_estimate_cny": str(known_cost) if counts["known"] and not counts["unpriced"] else None,
        "reservation_value_cny": str(reserve),
        "estimated_cost_cny": str(known_cost) if complete and not counts["unpriced"] else None,
        "billed_cny": None,
    }


def usage_cost(ledger):
    """Only complete usage can enter a successful experiment receipt."""
    estimate = summarize([ledger])["estimated_cost_cny"]
    if estimate is None:
        raise ValueError("unknown_cost")
    return Decimal(estimate)


def audit_budget(directory):
    """Read one run or one pilot stage. Ignore cached totals and recorded absolute paths."""
    root = Path(directory)
    if (root / "run.json").is_file():
        return summarize([read_json(root / "run.json")])
    ledgers = sorted(root.glob("*/*/*/run.json"))
    if not ledgers:
        raise ValueError("no_run_ledgers")
    return summarize(read_json(path) for path in ledgers)
