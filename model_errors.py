"""Safe model diagnostics. Never persist exception text, headers or an error body."""
import re


class ProtocolError(ValueError):
    """Stop the research run. The reason is an application-controlled identifier."""

    category = "protocol"


class UsageError(ProtocolError):
    category = "usage"


class ModelResponseProtocolError(RuntimeError):
    """The SDK returned a response but no usable message. It may still have usage."""

    category = "protocol"

    def __init__(self, reason, *, usage=None, metadata=None):
        super().__init__(reason)
        self.usage = usage
        self.metadata = metadata


def identifier(value):
    if (isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", value)
            and not value.lower().startswith(("sk-", "bearer", "akia", "ghp_"))):
        return value
    return None


def _fields(obj):
    return obj if isinstance(obj, dict) else {}


def _response_body(response):
    # The SDK sometimes unwraps "error", dropping a sibling request_id.
    # Inspect only bytes already buffered by the SDK, never read a stream here.
    if not getattr(response, "is_stream_consumed", False):
        return {}
    # Only the real HTTP adapter needs this optional dependency.
    from httpx import ResponseNotRead
    try:
        return _fields(response.json())
    except (ValueError, ResponseNotRead):
        return {}


def _first_identifier(parts, keys):
    for part in parts:
        for key in keys:
            raw = part.get(key)
            value = identifier(str(raw) if key == "code" and type(raw) is int else raw)
            if value:
                return value
    return None


def _category(kind, status, code):
    key = (code or "").lower()
    if key == "arrearage" or status == 402:
        return "billing"
    if key in ("insufficient_quota", "quotaexceeded"):
        return "quota"
    if key in ("context_length_exceeded", "inputtoolong"):
        return "context_length"
    if kind == "APITimeoutError" or status in (408, 504):
        return "timeout"
    if kind == "APIConnectionError":
        return "connection"
    if status == 429 or key.startswith(("throttling", "ratelimit")):
        return "rate_limit"
    if status == 401 or key in ("invalidapikey", "invalid_api_key"):
        return "authentication"
    if status == 403:
        return "permission"
    if status is not None and 500 <= status < 600:
        return "server"
    if status in (400, 422):
        return "bad_request"
    return "provider_unknown"


class ProviderError(ProtocolError):
    """A redacted SDK failure. A transient classification never authorizes a retry."""

    def __init__(self, error):
        kind = type(error).__name__
        response = getattr(error, "response", None)
        status = getattr(error, "status_code", getattr(response, "status_code", None))
        if type(status) is not int or not 100 <= status <= 599:
            status = None
        keys = ("x-request-id", "x-dashscope-request-id", "x-acs-request-id")
        headers = {k.lower(): v for k, v in getattr(response, "headers", {}).items() if k.lower() in keys}
        body = _fields(getattr(error, "body", None))
        fields = ({"code": getattr(error, "code", None)}, _fields(body.get("error")), body)
        id_keys = ("request_id", "requestId", "RequestId")
        code = _first_identifier(fields, ("code",))
        request_id = (identifier(getattr(error, "request_id", None)) or _first_identifier([headers], keys)
                      or _first_identifier(fields, id_keys))
        if not code or not request_id:
            raw = _response_body(response)
            fields = (raw, _fields(raw.get("error")))
            code = code or _first_identifier(fields, ("code",))
            request_id = request_id or _first_identifier(fields, id_keys)
        self.category = _category(kind, status, code)
        self.details = {"type": kind, "status_code": status, "code": code, "request_id": request_id,
                        "category": self.category,
                        "retryable": self.category in ("timeout", "connection", "rate_limit", "server")}
        super().__init__(f"model_{kind}_{status or 'transport'}_{self.category}" + (f"_{code}" if code else ""))
