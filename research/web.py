"""Optional CLI-only web tools. Serper searches, keyless Jina Reader fetches approved hosts."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlsplit, urldefrag

from run_context import current_run
from .policy import ProtocolError
from .sources import Document, public_url


@contextmanager
def request_stream(*args, **kwargs):
    from requests import request
    from requests.exceptions import RequestException
    try:
        with request(*args, **kwargs) as response:
            yield response
    except RequestException as error:
        raise ProtocolError(f"web_{type(error).__name__}") from None


class Web:
    def __init__(self, api_key, domains, *, search_cap, fetch_cap, transport=None):
        if not api_key or not domains or not all(re.fullmatch(r"[a-z0-9.-]+\.[a-z]+", d) for d in domains):
            raise ValueError("Configure Serper and exact public source hosts")
        if not 1 <= search_cap <= 4 or not 1 <= fetch_cap <= 4:
            raise ValueError("Expected 1..4 searches / fetches")
        self.transport = transport or request_stream
        self.key = api_key
        self.domains = set(domains)
        self.search_cap, self.fetch_cap = search_cap, fetch_cap
        self.queries = {}
        self.seen = set()
        self.fetches = 0
        self.history = []

    def _call(self, purpose, method, endpoint, **kwargs):
        ctx = current_run()

        def request():
            with self.transport(method, endpoint, allow_redirects=False, stream=True,
                                timeout=ctx.remaining_seconds(20), **kwargs) as response:
                if response.status_code != 200:
                    raise ProtocolError(f"{purpose}_http_{response.status_code}")
                body = bytearray()
                for data in response.iter_content(32768):
                    ctx.check()
                    if len(body) + len(data) > 512 * 1024:
                        raise ProtocolError("response_too_large")
                    body.extend(data)
                return body.decode("utf-8")

        data = ctx.external_call(purpose, request)
        ctx.check()
        return data

    def discover(self, query):
        normalized = " ".join(query.casefold().split())
        if normalized not in self.queries:
            if len(self.queries) >= self.search_cap:
                return []
            # No raw provider responses, cookies, or credentials in the event log.
            scope = " OR ".join("site:" + host for host in sorted(self.domains))
            raw = self._call("search", "POST", "https://google.serper.dev/search",
                             headers={"X-API-KEY": self.key}, json={"q": f"{query} ({scope})", "num": 10})
            try:
                result = json.loads(raw)
            except json.JSONDecodeError as error:
                raise ProtocolError("search_json") from error
            if not isinstance(result, dict) or not isinstance(result.get("organic"), list):
                raise ProtocolError("search_protocol")
            if type(result.get("credits")) is not int or result["credits"] != 1:
                raise ProtocolError("search_credit_mismatch")
            hits = []
            for item in result["organic"]:
                if not isinstance(item, dict) or not isinstance(item.get("link"), str):
                    raise ProtocolError("search_entry")
                url = urldefrag(item["link"]).url
                if public_url(url) and urlsplit(url).hostname in self.domains:
                    hits.append((url, str(item.get("title") or url)[:160]))
            self.queries[normalized] = hits
            self.history.append({"tool": "search", "query": query, "credit": 1,
                                 "accepted": [url for url, title in hits]})
        return self.queries[normalized]

    def has_unread_hit(self, query):
        hits = self.queries.get(" ".join(query.casefold().split()), ())
        return self.fetches < self.fetch_cap and any(url not in self.seen for url, title in hits)

    def expand(self, query, index):
        if self.fetches >= self.fetch_cap:
            return "fetch_limit"
        for url, title in self.discover(query):
            if url in self.seen:
                continue
            self.seen.add(url)
            self.fetches += 1
            text = self._call("fetch", "GET", "https://r.jina.ai/" + url,
                              headers={"Accept": "text/plain"})
            if not text.strip():
                raise ProtocolError("empty_reader_body")
            doc = Document(f"web-{self.fetches}", title, url, text,
                           datetime.now(timezone.utc).isoformat(), "jina_reader_text")
            self.history.append({"tool": "fetch", "url": url, "sha256": doc.sha})
            return doc.key if index.add(doc) else "duplicate_content"
        return "no_new_url"
