"""Native function-call contracts; text is never repaired into a tool call."""
from copy import deepcopy
from dataclasses import dataclass
import json
from urllib.parse import urlsplit

from action_protocol import ActionProtocolError, _unique_object


SCHEMAS = {
    "search": {
        "description": "Search public webpages with one or more complementary queries.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1}},
            "required": ["query"], "additionalProperties": False},
    },
    "visit": {
        "description": "Read HTTP(S) webpages for a goal; return exact evidence and coverage, including unread portions.",
        "parameters": {"type": "object", "properties": {
            "url": {"anyOf": [{"type": "string", "minLength": 1},
                               {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1}]},
            "goal": {"type": "string", "minLength": 1}},
            "required": ["url", "goal"], "additionalProperties": False},
    },
    "recall": {
        "description": "Read stored evidence without refetching. Omit evidence_id to list IDs (limit: at most 50 items). With evidence_id, read its quote (limit: at most 2000 characters). Set include_context=true for a fixed, bounded context on both sides. Follow next_offset for more.",
        "parameters": {"type": "object", "properties": {
            "evidence_id": {"type": "string", "minLength": 1},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 2000,
                      "description": "At most 50 items for catalogue, or 2000 characters for evidence."},
            "include_context": {"type": "boolean", "default": False,
                                "description": "With evidence_id only: include up to 200 original characters on each side; the executor fixes this bound."}},
            "required": [], "additionalProperties": False,
            "anyOf": [
                {"description": "Catalogue: only offset and limit; no include_context.",
                 "properties": {"offset": {}, "limit": {"maximum": 50}},
                 "additionalProperties": False},
                {"description": "Evidence quote: evidence_id required; include_context is optional.",
                 "required": ["evidence_id"]},
            ]},
    },
}


def tool_definitions(available_names):
    return [{"type": "function", "function": {"name": name, **deepcopy(SCHEMAS[name])}}
            for name in available_names]


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _validate_arguments(name, args):
    schema = SCHEMAS[name]["parameters"]
    if (not isinstance(args, dict) or set(args) - set(schema["properties"])
            or not set(schema["required"]) <= set(args)):
        raise ActionProtocolError("invalid_tool_arguments")
    if name == "search":
        valid = isinstance(args["query"], list) and args["query"] and all(_nonempty(q) for q in args["query"])
    elif name == "visit":
        urls = [args["url"]] if isinstance(args["url"], str) else args["url"]
        valid = (isinstance(urls, list) and urls and all(_nonempty(u) for u in urls)
                 and _nonempty(args["goal"]))
        if valid:
            try:
                valid = all(urlsplit(u).scheme in {"http", "https"} and urlsplit(u).netloc for u in urls)
            except ValueError:
                valid = False
    else:
        valid = ("evidence_id" not in args or _nonempty(args["evidence_id"]))
        valid = valid and ("include_context" not in args or
                           "evidence_id" in args and type(args["include_context"]) is bool)
        ranges = {"offset": (0, None), "limit": (1, 2000 if "evidence_id" in args else 50)}
        for key, (low, high) in ranges.items():
            if key in args:
                valid = valid and type(args[key]) is int and args[key] >= low and (high is None or args[key] <= high)
    if not valid:
        raise ActionProtocolError("invalid_tool_arguments")


@dataclass(frozen=True)
class NativeAction:
    kind: str
    tool_name: str | None = None
    arguments: dict | None = None
    answer: str | None = None
    call_id: str | None = None


def assistant_message(reply):
    """Keep protocol fields, not transport metadata, in the next model input."""
    if not isinstance(reply.message, dict):
        raise ActionProtocolError("missing_native_message")
    message = reply.message
    if message.get("role") != "assistant" or message.get("content") is not None and not isinstance(message["content"], str):
        raise ActionProtocolError("invalid_native_message")
    result = {"role": "assistant", "content": message.get("content")}
    for key in ("tool_calls", "reasoning_content", "refusal"):
        if message.get(key) is not None:
            result[key] = deepcopy(message[key])
    return result


def parse_native_action(reply, available_names, used_call_ids):
    message = assistant_message(reply)
    calls = message.get("tool_calls")
    calls = [] if calls is None else calls
    finish = (reply.metadata or {}).get("finish_reason")
    if not isinstance(calls, list):
        raise ActionProtocolError("invalid_native_tool_calls")
    if message.get("refusal"):
        raise ActionProtocolError("provider_refusal")
    if calls:
        if finish != "tool_calls":
            raise ActionProtocolError("tool_calls_finish_reason_mismatch")
        if len(calls) != 1:
            raise ActionProtocolError("multiple_native_tool_calls")
        call = calls[0]
        if not isinstance(call, dict) or call.get("type") != "function" or not _nonempty(call.get("id")):
            raise ActionProtocolError("invalid_native_tool_call")
        if call["id"] in used_call_ids:
            raise ActionProtocolError("repeated_tool_call_id")
        function = call.get("function")
        if (not isinstance(function, dict) or not isinstance(function.get("name"), str)
                or function["name"] not in available_names):
            raise ActionProtocolError("tool_not_available")
        if not isinstance(function.get("arguments"), str):
            raise ActionProtocolError("invalid_tool_arguments_json")
        try:
            arguments = json.loads(function["arguments"], object_pairs_hook=_unique_object)
        except json.JSONDecodeError as error:
            raise ActionProtocolError("invalid_tool_arguments_json") from error
        _validate_arguments(function["name"], arguments)
        return NativeAction("tool", tool_name=function["name"], arguments=arguments, call_id=call["id"])
    if finish != "stop":
        raise ActionProtocolError("invalid_native_finish_reason")
    content = message.get("content")
    if not _nonempty(content):
        raise ActionProtocolError("empty_native_final")
    if content.lstrip().startswith("<"):
        raise ActionProtocolError("text_protocol_not_allowed_in_native_mode")
    return NativeAction("final", answer=content.strip())


def trim_native_history(messages, keep_pairs=3):
    """Keep whole assistant/tool pairs; never leave an orphaned tool result."""
    tail = messages[2:]
    pairs = []
    index = 0
    while index < len(tail):
        request = tail[index]
        if request.get("role") != "assistant" or len(request.get("tool_calls", [])) != 1:
            raise ActionProtocolError("invalid_native_history")
        if index + 1 >= len(tail):
            raise ActionProtocolError("missing_tool_result")
        result = tail[index + 1]
        if result.get("role") != "tool" or result.get("tool_call_id") != request["tool_calls"][0]["id"]:
            raise ActionProtocolError("mismatched_tool_result")
        pairs.append([request, result])
        index += 2
    return messages[:2] + [message for pair in pairs[-keep_pairs:] for message in pair]
