"""Visit tool: one fetch, bounded reading, durable source-linked evidence."""
import json
import os
from pathlib import Path
import sys
import urllib.request
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from model_requests import complete
from run_context import current_run

import requests
from openai import OpenAI, APIError
from qwen_agent.tools.base import BaseTool, register_tool
from page_reader import PageReader, ReadConfig, ExtractionError

JINA_READER_URL_PREFIX = "https://r.jina.ai/"
JINA_API_KEY = os.getenv("JINA_API_KEY")


def reading_config():
    for old, new in (("VISIT_MAX_INPUT_TOKENS", "VISIT_MAX_INPUT_UNITS"),
                     ("VISIT_MAX_TOTAL_TOKENS", "VISIT_MAX_TOTAL_INPUT_UNITS")):
        if old in os.environ:
            raise ValueError(f"{old} was an input-size estimate, not provider tokens; use {new}")
    return ReadConfig(
        max_input_units=int(os.getenv("VISIT_MAX_INPUT_UNITS", "8192")),
        max_output_tokens=int(os.getenv("VISIT_MAX_OUTPUT_TOKENS", "1024")),
        max_output_bytes=int(os.getenv("VISIT_MAX_OUTPUT_BYTES", "16384")),
        max_calls=int(os.getenv("VISIT_MAX_CALLS", "8")),
        max_total_input_units=int(os.getenv("VISIT_MAX_TOTAL_INPUT_UNITS", "48000")),
        retries_per_chunk=int(os.getenv("VISIT_RETRIES_PER_CHUNK", "2")),
        overlap_chars=int(os.getenv("VISIT_OVERLAP_CHARS", "128")),
    )


def count_reading_units(text):
    # Offline, conservative text-size estimate. Not Qwen's tokenizer or bill.
    return len(text.encode("utf-8"))


def _jina_request_proxies(reader_url: str):
    """Recover the Windows system proxy for Jina without changing global routing."""
    if sys.platform != "win32":
        return None
    # Preserve explicit environment settings, including an explicitly empty proxy.
    if any(name.lower() in {"http_proxy", "https_proxy", "all_proxy"}
           for name in os.environ):
        return None
    if requests.utils.should_bypass_proxies(reader_url, no_proxy=None):
        return None
    # On Windows, NO_PROXY alone masks registry proxies in urllib.getproxies().
    # Read the existing system settings only for this Jina request, and also
    # respect the system's bypass list, which NO_PROXY can mask in the same way.
    host = urlsplit(reader_url).hostname
    if host and urllib.request.proxy_bypass_registry(host):
        return None
    return urllib.request.getproxies_registry() or None


@register_tool('visit', allow_overwrite=True)
class Visit(BaseTool):
    name = 'visit'
    description = ('Read webpages for a goal, returning exact source quotes and coverage. '
                   'Partial means some content has not been successfully checked.')
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": ["string", "array"], "items": {"type": "string"},
                    "minItems": 1, "description": "HTTP(S) webpage URL or URLs."},
            "goal": {"type": "string", "description": "Facts to find in these pages."},
        },
        "required": ["url", "goal"],
    }

    def call(self, params, **kwargs):
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except json.JSONDecodeError:
                return json.dumps({"status": "invalid_request", "error": "Expected JSON."})
        if not isinstance(params, dict) or not isinstance(params.get("goal"), str):
            return json.dumps({"status": "invalid_request", "error": "A goal string is required."})
        urls = params.get("url")
        urls = [urls] if isinstance(urls, str) else urls
        if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
            return json.dumps({"status": "invalid_request", "error": "A URL or nonempty URL list is required."})
        if any(urlsplit(u).scheme not in {"http", "https"} or not urlsplit(u).netloc for u in urls):
            return json.dumps({"status": "invalid_request", "error": "Expected HTTP(S) URLs."})
        if len(urls) == 1:
            return self.readpage(urls[0], params["goal"])
        # Explicitly propagate the same task context into each worker thread.
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = [executor.submit(copy_context().run, self.readpage, u, params["goal"]) for u in urls]
            results = [json.loads(f.result()) for f in futures]
        return json.dumps({"pages": results, "budget_scope": "task_and_page" if current_run() else "per_page"}, ensure_ascii=False)

    def call_server(self, msgs):
        """One SDK request. PageReader owns all retries and reserves every call."""
        model = os.getenv("DASHSCOPE_SUMMARY_MODEL", "qwen3-max")
        extra = {"enable_thinking": False} if model.startswith("qwen3.5-") else {}
        return complete(msgs, model, purpose="visit", client_factory=OpenAI,
                        max_output_tokens=reading_config().max_output_tokens,
                        temperature=0, extra=extra, return_completion=True)

    def _generate(self, messages):
        try:
            return self.call_server(messages)
        except APIError as exc:
            # Preserve the failure category without recording headers, keys or bodies.
            raise ExtractionError(type(exc).__name__) from exc

    def jina_readpage(self, url: str) -> str:
        """
        Read webpage content using Jina service.
        
        Args:
            url: The URL to read
            goal: The goal/purpose of reading the page
            
        Returns:
            str: The webpage content or error message
        """
        headers = {
            "Authorization": f"Bearer {JINA_API_KEY}",
        }
        max_retries = 3
        timeout = 20
        reader_url = f"{JINA_READER_URL_PREFIX}{url}"
        proxies = _jina_request_proxies(reader_url)
        
        for attempt in range(max_retries):
            context = current_run()
            if context:
                context.check()
            try:
                def fetch():
                    return requests.get(
                    reader_url,
                    headers=headers,
                    timeout=context.remaining_seconds(timeout) if context else timeout,
                    proxies=proxies,
                    )
                response = context.external_call("fetch", fetch) if context else fetch()
                if response.status_code == 200:
                    webpage_content = response.text
                    return webpage_content
                else:
                    print(f"[visit][jina] attempt {attempt + 1}/{max_retries}: "
                          f"HTTP {response.status_code}")
                    raise ValueError("jina readpage error")
            except (requests.RequestException, ValueError) as e:
                # Do not log raw exceptions/headers: they can contain credentials.
                print(f"[visit][jina] attempt {attempt + 1}/{max_retries} failed: "
                      f"{type(e).__name__}")
                if attempt == max_retries - 1:
                    return "[visit] Failed to read page."
                
        return "[visit] Failed to read page."


    def readpage(self, url: str, goal: str) -> str:
        content = self.jina_readpage(url)
        if content.startswith(("[visit] Failed", "[visit] Empty", "[document_parser]")):
            return json.dumps({"url": url, "goal": goal, "status": "fetch_failed",
                               "evidence": [], "note": "No successful reader response; no conclusion about page facts."})
        context = current_run()
        root = context.directory / "pages" if context else Path(os.getenv("VISIT_ARTIFACT_DIR", str(Path(__file__).parent / "artifacts" / "visits")))
        result = PageReader(count_reading_units, self._generate, root, reading_config()).read(url, goal, content)
        # Raw responses and full prompts stay in the artifact; never echo them back to the agent.
        visible = {k: v for k, v in result.items() if k not in {"requests", "chunks"}}
        visible["accounting"] = "input_budget_in_utf8_bytes_plus_chat_overhead;output_bytes_and_provider_tokens_separate"
        visible["source_scope"] = "Full Jina reader response, not original HTML or dynamically rendered DOM."
        visible["evidence_limit"] = "Exact quotes are source-checked; relevance and semantic completeness are not guaranteed."
        return json.dumps(visible, ensure_ascii=False)
