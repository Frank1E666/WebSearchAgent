"""One task's admission budget, deadline and durable external-call ledger.

Text-size reservations are estimates, not a provider billing hard cap. A timed
out request may still be billed; unknown usage keeps its entire reservation.
Cancellation prevents new admissions, but does not undo an admitted request.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from model_errors import ModelResponseProtocolError, ProviderError


def usage_total(usage):
    """Accept legacy total-only receipts. Never let inconsistent counts release a reservation."""
    if not usage:
        return None
    total = usage.get("total_tokens")
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        parts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
        if any(type(n) is not int or n < 0 for n in parts):
            return None
        if total is None:
            total = sum(parts)
        elif total != sum(parts):
            return None
    return total if type(total) is int and total > 0 else None


@dataclass(frozen=True)
class Completion:
    content: str
    usage: dict | None = None
    message: dict | None = None
    metadata: dict | None = None


class RunStopped(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class ExplorationBudgetExhausted(Exception):
    """Exploration cannot spend the final-answer reserve; the task is still live."""
    reason = "finalization_reserved"

    def __init__(self, dimension):
        self.dimension = dimension
        super().__init__(self.reason)


_CURRENT_RUN = ContextVar("websearch_run", default=None)
_CAPTURED_CALLS = ContextVar("websearch_captured_calls", default=None)


def current_run():
    return _CURRENT_RUN.get()


@contextmanager
def capture_external_calls():
    """Observe this extraction's admitted calls, including their settled outcome.

    The collector is local to the context, not a before/after global-ledger diff.
    A call denied before admission never enters this list.
    """
    calls = []
    token = _CAPTURED_CALLS.set(calls)
    try:
        yield calls
    finally:
        _CAPTURED_CALLS.reset(token)


@contextmanager
def bind_run(context):
    token = _CURRENT_RUN.set(context)
    try:
        yield context
    finally:
        _CURRENT_RUN.reset(token)


class RunContext:
    def __init__(self, root=None, *, max_tokens_estimate=None, max_calls=None,
                 timeout_seconds=None, clock=time.monotonic):
        self.max_tokens_estimate = (
            int(os.getenv("RUN_MAX_TOKENS_ESTIMATE", "300000"))
            if max_tokens_estimate is None else max_tokens_estimate)
        self.max_calls = (int(os.getenv("RUN_MAX_CALLS", "80"))
                          if max_calls is None else max_calls)
        self.timeout_seconds = (float(os.getenv("RUN_TIMEOUT_SECONDS", "570"))
                                if timeout_seconds is None else timeout_seconds)
        if min(self.max_tokens_estimate, self.max_calls, self.timeout_seconds) <= 0:
            raise ValueError("Run limits must be positive")
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + self.timeout_seconds
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.run_id = uuid4().hex
        root = Path(root if root is not None else os.getenv(
            "RUN_ARTIFACT_DIR", str(Path(__file__).parent / "artifacts" / "runs")))
        self.directory = root / self.run_id
        self.directory.mkdir(parents=True)
        self._lock = threading.RLock()
        self._cancelled = threading.Event()
        self._reason = None
        self._stop_category = None
        self._status = "running"
        self._calls = []
        self._charged = 0
        self._reserved = 0
        self._last_denial = None
        self._final_reserve = None
        self._phase = "exploration"
        self._final_reason = None
        self.exploration_exhausted = False
        self._persist_locked()

    def reserve_finalization(self, tokens, seconds, calls=1):
        if tokens < 0 or seconds < 0 or calls != 1:
            raise ValueError("Finalization reserves nonnegative tokens/time and exactly one call")
        with self._lock:
            self._check_locked()
            self._final_reserve = {"tokens": tokens, "seconds": seconds, "calls": calls}
            self._persist_locked()

    def begin_finalization(self, reason):
        with self._lock:
            self._check_locked()  # Cancellation/protocol failure never grants another call.
            self._phase = "finalization"
            self._final_reason = reason
            self._persist_locked()

    @property
    def finalizing(self):
        return self._phase == "finalization"

    def _check_locked(self):
        if self._reason is None and self.clock() >= self.deadline:
            self._reason = "deadline_exceeded"
            self._stop_category = "deadline"
            self._status = "stopped"
            self._cancelled.set()
            self._persist_locked()
        if self._reason is not None:
            raise RunStopped(self._reason)
        if self._status != "running":
            raise RunStopped("run_finished")

    def check(self):
        """Check cancellation/deadline; budgets apply only to new admissions.

        An already admitted response can be consumed and saved even when it
        exhausts the call limit. Do not discard paid results at that boundary.
        """
        with self._lock:
            self._check_locked()

    def remaining_seconds(self, cap=120):
        with self._lock:
            self._check_locked()
            remaining = self.deadline - self.clock()
            if self._final_reserve and self._phase == "exploration":
                remaining -= self._final_reserve["seconds"]
            # An admitted call may have spent a little time serializing its request.
            return max(0.001, min(cap, remaining))

    def cancel(self, reason="cancelled", *, category=None):
        with self._lock:
            if self._reason is None:
                self._reason = reason
                self._stop_category = category or "cancelled"
            self._status = "stopped"
            self._cancelled.set()
            self._persist_locked()

    def sleep(self, seconds):
        """Backoff that wakes on cancellation and never sleeps past deadline."""
        delay = self.remaining_seconds(cap=seconds)
        self._cancelled.wait(delay)
        self.check()

    def external_call(self, purpose, operation, *, model=None,
                      input_estimate=0, output_reservation=0, response_path=None):
        reservation = input_estimate + output_reservation
        if input_estimate < 0 or output_reservation < 0:
            raise ValueError("Call reservations cannot be negative")
        with self._lock:
            self._check_locked()
            if self._final_reserve and self._phase == "exploration":
                dimension = None
                if len(self._calls) + 1 > self.max_calls - self._final_reserve["calls"]:
                    dimension = "calls"
                elif self._charged + self._reserved + reservation > self.max_tokens_estimate - self._final_reserve["tokens"]:
                    dimension = "tokens"
                elif self.clock() >= self.deadline - self._final_reserve["seconds"]:
                    dimension = "time"
                if dimension:
                    self.exploration_exhausted = True
                    self._last_denial = {"purpose": purpose, "reason": "finalization_reserved",
                                         "dimension": dimension, "elapsed_seconds": self.clock() - self.started}
                    self._persist_locked()
                    raise ExplorationBudgetExhausted(dimension)
            denied = None
            if self._phase == "finalization" and (purpose != "main_final" or
                    any(c["purpose"] == "main_final" for c in self._calls)):
                denied = "finalization_call_not_allowed"
            elif len(self._calls) >= self.max_calls:
                denied = "call_budget_exhausted"
            elif (self._charged + self._reserved >= self.max_tokens_estimate or
                  self._charged + self._reserved + reservation > self.max_tokens_estimate):
                denied = "finalization_budget_insufficient" if self._phase == "finalization" else "token_budget_exhausted"
            if denied:
                self._reason = denied
                self._stop_category = "budget"
                self._status = "stopped"
                self._cancelled.set()
                self._last_denial = {"purpose": purpose, "reason": denied,
                                     "elapsed_seconds": self.clock() - self.started}
                self._persist_locked()
                raise RunStopped(denied)
            record = {
                "request_id": f"{self.run_id}:{len(self._calls) + 1}",
                "purpose": purpose, "model": model,
                "status": "in_flight", "outcome": None,
                "started_seconds": self.clock() - self.started,
                "input_estimate": input_estimate,
                "output_reservation": output_reservation,
                "reserved_estimate": reservation,
                "accounted_tokens": None, "provider_usage": None,
                "error_type": None,
                "response_path": response_path,
                "phase": self._phase,
            }
            self._calls.append(record)
            captured = _CAPTURED_CALLS.get()
            if captured is not None:
                captured.append(record)
            self._reserved += reservation
            # Admission is the concurrency boundary. Calls admitted before
            # cancellation may already be on the wire; keep them in the ledger.
            self._persist_locked()
        try:
            result = operation()
        except BaseException as error:
            # Preserve interrupted-call evidence, then propagate unchanged.
            self._settle(record, None, error)
            raise
        self._settle(record, result, None)
        return result

    def _settle(self, record, result, error):
        response = error if isinstance(error, ModelResponseProtocolError) else result
        usage = metadata = None
        if isinstance(response, (Completion, ModelResponseProtocolError)):
            usage, metadata = response.usage, response.metadata
        total = usage_total(usage)
        error_type = type(error).__name__ if error is not None else None
        unknown = record["model"] is not None and total is None
        charged = record["reserved_estimate"] if total is None else total
        with self._lock:
            self._reserved -= record["reserved_estimate"]
            self._charged += charged
            if isinstance(error, ProviderError):
                info = error.details
                error_type = info["type"]
                record.update(provider_request_id=info["request_id"], provider_error_code=info["code"],
                              status_code=info["status_code"], error_category=info["category"],
                              retryable=info["retryable"])
            elif metadata:
                record["provider_request_id"] = metadata.get("request_id")
                record["response_model"] = metadata.get("response_model")
                if isinstance(error, ModelResponseProtocolError):
                    record["error_category"] = error.category
            record.update(
                status="usage_unknown" if unknown else "failed" if error_type else "finished",
                outcome="failed" if error_type else "returned",
                ended_seconds=self.clock() - self.started,
                accounted_tokens=charged, provider_usage=usage if total is not None else None, error_type=error_type,
            )
            self._persist_locked()

    def finish(self, status="finished"):
        with self._lock:
            # A late worker must not overwrite an HTTP cancellation/deadline.
            if self._reason is None:
                self._status = status
            self._persist_locked()

    def _summary_locked(self):
        return {
            "schema_version": 1, "run_id": self.run_id,
            "created_at": self.created_at, "status": self._status,
            "stop_reason": self._reason, "stop_category": self._stop_category,
            "elapsed_seconds": self.clock() - self.started,
            "limits": {"max_calls": self.max_calls,
                       "max_tokens_estimate": self.max_tokens_estimate,
                       "timeout_seconds": self.timeout_seconds},
            "call_count": len(self._calls),
            "accounted_tokens": self._charged,
            "known_usage_tokens": sum(c["accounted_tokens"] for c in self._calls if c["provider_usage"]),
            "unknown_reserved_units": sum(c["reserved_estimate"] for c in self._calls if c["status"] == "usage_unknown"),
            "in_flight_reservation": self._reserved,
            "remaining_estimate": max(0, self.max_tokens_estimate - self._charged - self._reserved),
            "in_flight_count": sum(c["status"] == "in_flight" for c in self._calls),
            "usage_unknown_count": sum(c["status"] == "usage_unknown" for c in self._calls),
            "last_denial": dict(self._last_denial) if self._last_denial else None,
            "completion_phase": self._phase,
            "finalization_reserve": dict(self._final_reserve) if self._final_reserve else None,
            "finalization_reason": self._final_reason,
            "calls": [dict(c, provider_usage=dict(c["provider_usage"]) if c["provider_usage"] is not None else None)
                      for c in self._calls],
            "accounting": "estimated_input_plus_output_cap_reserved;provider_tokens_when_available;unknown_usage_keeps_reservation",
            "billing_limit": "not_a_currency_cap;search_and_fetch_fees_not_estimated",
            "result_path": str((self.directory / "run.json").resolve()),
        }

    def summary(self):
        with self._lock:
            return self._summary_locked()

    def _persist_locked(self):
        temporary = self.directory / "run.tmp"
        temporary.write_text(json.dumps(self._summary_locked(), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.directory / "run.json")
