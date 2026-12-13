"""Offline frame-02 replay: inject the audited code, never invent an upstream ID."""
import argparse
from contextlib import nullcontext
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research.agent import save_json
from research.audit import require
from research.policy import ProtocolError
from research.sources import DEFAULT_CACHE, digest, read_json
from research.trial import run_stage, single_run

FIXTURE = Path(__file__).parent / "fixtures/research1213/frame-02-arrearage.json"


def replay(output, cache=DEFAULT_CACHE):
    fixture = read_json(FIXTURE)
    record, old, audit = (fixture[k] for k in ("record", "ledger", "provider_audit"))
    require(record["requested_model"] == audit["model"] and
            old["stop_reason"] == f"model_BadRequestError_{audit['status_code']}", "audit_mismatch")
    calls = []

    class BadRequestError(Exception):
        status_code = audit["status_code"]
        body = {"code": audit["error_code"]}  # Reconstructed fields, not a captured SDK body.

    def reject(**kwargs):
        calls.append(kwargs)
        timeout = kwargs.pop("timeout")
        encoded = json.dumps(kwargs, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        require(0 < timeout <= 30 and digest(encoded) == fixture["planning_sha256"], "different_planning_request")
        raise BadRequestError("private-body-marker")

    def fake_client(**options):
        require(options["max_retries"] == 0, "unexpected_retries")
        return nullcontext(NS(chat=NS(completions=NS(create=reject))))

    fake = NS(APIError=BadRequestError, OpenAI=fake_client)
    with patch.dict(sys.modules, {"openai": fake}), patch.dict(os.environ, {"DASHSCOPE_API_KEY": "offline-marker"}):
        try:
            run_stage(output, 1, Decimal(".35"), cache)
        except ProtocolError as exc:
            reason = str(exc)
        else:
            raise AssertionError("The planner must stop both arms")
    stage = output / "stage1"
    case = stage / "frame-02"
    run = single_run(case / "planner")
    ledger = read_json(run / "run.json")
    response, = (run / "model_responses").glob("*.json")
    failure = read_json(response)
    require(len(calls) == ledger["call_count"] == 1 and ledger["status"] == "stopped" and
            ledger["stop_reason"] == reason and failure["status"] == "failed", "wrong_stop")
    require(not any(p.exists() for p in (case / "plan", case / "adaptive", stage / "receipt.json",
                                         case / "planning.json", output / "stage2")), "unexpected_continuation")
    require(ledger["accounted_tokens"] == old["accounted_tokens"] and
            ledger["usage_unknown_count"] == 1 and ledger["calls"][0]["provider_usage"] is None,
            "changed_reservation")
    result = {
        "kind": "offline_reconstructed_sdk_error", "upstream_calls": 0, "simulated_calls": len(calls),
        "matching_request_except_timeout": True, "request_sha256": fixture["provenance"]["source_sha256"]["request"],
        "historical_local_error": record["error"], "historical_audit": audit,
        "replay_error": failure["error"], "stop_reason": reason, "arms_started": 0,
        "stage2_started": False, "reserved_units": ledger["accounted_tokens"],
    }
    save_json(output / "offline-replay.json", result)
    return result


if __name__ == "__main__":
    def no_network(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise AssertionError("Unexpected network access")
    sys.addaudithook(no_network)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    options = parser.parse_args()
    print(json.dumps(replay(options.output, options.cache), indent=2))
