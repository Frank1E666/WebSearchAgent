"""One explicit model action, followed by executor-owned tool state."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re


class ActionProtocolError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Action:
    kind: str
    tool_name: str | None = None
    arguments: dict | None = None
    answer: str | None = None


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ActionProtocolError("duplicate_tool_json_key")
        value[key] = item
    return value


def parse_action(raw: str) -> Action:
    """Accept one complete tool call or one verified final answer.

    No tag repair, substring extraction from prose, or model-written tool result
    is allowed. Final-answer JSON/provenance is checked by final_answer.py.
    """
    remaining = raw.strip()
    verified = False
    while remaining.startswith(("<think>", "<verify>")):
        prefix = re.match(r"<(think|verify)>(.*?)</\1>\s*", remaining, re.DOTALL)
        if prefix is None:
            raise ActionProtocolError("unclosed_reasoning_block")
        if prefix[1] == "verify":
            if verified:
                raise ActionProtocolError("duplicate_verify_block")
            verified = True
        remaining = remaining[prefix.end():]
    if remaining.startswith("<tool_call>"):
        body = remaining[len("<tool_call>"):].lstrip()
        try:
            value, end = json.JSONDecoder(object_pairs_hook=_unique_object).raw_decode(body)
        except json.JSONDecodeError as error:
            raise ActionProtocolError("invalid_tool_json") from error
        suffix = body[end:].strip()
        if suffix != "</tool_call>":
            raise ActionProtocolError("unclosed_tool_call" if not suffix else "extra_content_after_tool_call")
        if (not isinstance(value, dict) or set(value) != {"name", "arguments"}
                or not isinstance(value["name"], str) or not value["name"]
                or not isinstance(value["arguments"], dict)):
            raise ActionProtocolError("invalid_tool_schema")
        return Action("tool", tool_name=value["name"], arguments=value["arguments"])
    if remaining.startswith("<answer>"):
        if not verified:
            raise ActionProtocolError("missing_verify_block")
        body = remaining[len("<answer>"):]
        if not body.endswith("</answer>"):
            raise ActionProtocolError("unclosed_answer_or_trailing_content")
        answer = body[:-len("</answer>")]
        # JSON decoding is deliberately deferred to the final-answer validator;
        # tag sequences outside JSON string literals still cannot form 2 actions.
        without_strings = re.sub(r'"(?:[^"\\]|\\.)*"', '""', answer)
        if re.search(r"</?(?:tool_call|tool_response|answer)>", without_strings):
            raise ActionProtocolError("multiple_actions")
        return Action("final", answer=answer.strip())
    raise ActionProtocolError("missing_or_invalid_action")


class ExecutionState:
    """Only returned tool payloads can establish checked sources/evidence IDs."""
    def __init__(self, path: Path):
        self.path = Path(path)
        self.checked_urls = set()
        self.returned_evidence_ids = set()
        self.completed_tool_calls = 0
        self.sequence = 0
        self.reason = None
        self.detail = None

    def record(self, phase, **fields):
        self.sequence += 1
        event = {"sequence": self.sequence, "phase": phase, **fields}
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(event, ensure_ascii=False) + "\n")

    def reject(self, category, reason, *, round, raw):
        self.reason = category
        self.detail = reason
        self.record("rejected", round=round, category=category, reason=reason, raw=raw)

    def returned(self, tool_name, raw, *, round, tool_call_id=None):
        self.completed_tool_calls += 1
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
        checked, ids = set(), set()
        if tool_name == "visit" and isinstance(payload, dict):
            pages = payload.get("pages", [payload])
            for page in pages:
                if not isinstance(page, dict):
                    continue
                coverage = page.get("coverage", {})
                if (page.get("status") in {"partial", "complete"}
                        and coverage.get("processed_chunks") and isinstance(page.get("url"), str)):
                    checked.add(page["url"])
                    ids.update(e["evidence_id"] for e in page.get("evidence", []) if "evidence_id" in e)
        elif tool_name == "recall" and isinstance(payload, dict) and payload.get("status") == "ok":
            if isinstance(payload.get("evidence_id"), str):
                ids.add(payload["evidence_id"])
        self.checked_urls.update(checked)
        self.returned_evidence_ids.update(ids)
        self.record("returned", round=round, tool_name=tool_name,
                    **({"tool_call_id": tool_call_id} if tool_call_id is not None else {}),
                    result_sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                    result_status=payload.get("status") if isinstance(payload, dict) else "unstructured",
                    checked_urls=sorted(checked), returned_evidence_ids=sorted(ids))

    def summary(self):
        return {"valid": self.reason is None, "reason": self.reason, "detail": self.detail,
                "path": str(self.path.resolve()), "event_count": self.sequence,
                "completed_tool_calls": self.completed_tool_calls,
                "checked_urls": sorted(self.checked_urls),
                "returned_evidence_ids": sorted(self.returned_evidence_ids),
                "policy": "single_action_and_executor_return_v1"}
