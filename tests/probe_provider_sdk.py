"""Exercise the installed SDK against an in-memory HTTP transport. No external requests."""
import argparse
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import openai

from model_errors import ProviderError
from research.agent import save_json
from research.audit import require
from research.runtime import provider
from research.sources import read_json
from research.trial import generate_plan, single_run


def probe(output):
    output.mkdir(parents=True, exist_ok=False)
    constructor = openai.OpenAI
    rows = []
    tests = [
        ("sdk_header", 400, {"x-request-id": "synthetic-header-12345678"},
         {"error": {"code": "Arrearage"}, "request_id": "synthetic-lower-priority"}, "billing", "synthetic-header-12345678"),
        ("sibling_id", 400, {}, {"error": {"code": "Arrearage", "message": "secret-body-marker"},
                                "request_id": "synthetic-sibling-12345678"}, "billing", "synthetic-sibling-12345678"),
        ("vendor_header", 429, {"X-DashScope-Request-Id": "synthetic-vendor-12345678"},
         {"code": "Throttling", "message": "secret-body-marker"}, "rate_limit", "synthetic-vendor-12345678"),
        ("plain_failure", 503, {}, None, "server", None),
        ("timeout", None, {}, None, "timeout", None),
        ("connection", None, {}, None, "connection", None),
    ]
    for name, status, headers, payload, category, expected_id in tests:
        calls = []

        def respond(request):
            calls.append(request.url.host)
            require(calls == ["offline.invalid"], "unexpected_admission")
            if name == "timeout":
                raise httpx.ReadTimeout("secret-timeout-marker", request=request)
            if name == "connection":
                raise httpx.ConnectError("secret-connection-marker", request=request)
            if payload is None:
                return httpx.Response(status, text="secret-html-marker")
            return httpx.Response(status, headers={**headers, "x-private": "secret-header-marker"}, json=payload)

        def local(**kwargs):
            require(kwargs["max_retries"] == 0, "sdk_retries")
            kwargs["base_url"] = "https://offline.invalid/v1"
            client = httpx.Client(transport=httpx.MockTransport(respond), trust_env=False)
            return constructor(**kwargs, http_client=client)

        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "secret-key-marker"}), patch.object(openai, "OpenAI", local):
            try:
                generate_plan(output / name, "Synthetic offline request", provider())
            except ProviderError as error:
                require("secret-" not in str(error), "unsafe_exception")
            else:
                raise AssertionError("Expected provider error")
        run = single_run(output / name)
        ledger = read_json(run / "run.json")
        call, = ledger["calls"]
        trace = read_json(Path(call["response_path"]))
        err = trace["error"]
        require(len(calls) == 1 and ledger["stop_category"] == err["category"] == category, "classification")
        require(call["status_code"] == err["status_code"] == status, "http_status")
        require(call["provider_request_id"] == err["request_id"] == expected_id, "request_id")
        require(call["provider_error_code"] == err["code"], "provider_code")
        require(ledger["usage_unknown_count"] == 1 and ledger["accounted_tokens"] == call["reserved_estimate"],
                "lost_reservation")
        require("secret-" not in json.dumps([ledger, trace]), "private_field_logged")
        rows.append({"case": name, "simulated_requests": len(calls), "error": err})
    result = {"kind": "synthetic_sdk_mock_transport", "openai": openai.__version__, "httpx": httpx.__version__,
              "upstream_calls": 0, "cases": rows}
    save_json(output / "sdk-probe.json", result)
    return result


if __name__ == "__main__":
    def no_network(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise AssertionError("Network access is forbidden in this probe")
    sys.addaudithook(no_network)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(probe(parser.parse_args().output), indent=2))
