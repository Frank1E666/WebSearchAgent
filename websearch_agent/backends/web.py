"""联网后端：Serper 搜索，网页先直接抓取并在本机提取正文，失败时改用 Jina Reader。

- 只允许访问公网地址，每次跳转都重新检查，防止被网页引导去访问内网。
- 临时错误自动重试。同一站点连续失败 3 次后，本次运行内不再直接抓取，改走备用来源。
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from collections import Counter
from urllib.parse import urljoin, urlparse

import httpx

from ..evidence import Document
from . import BackendError, Hit

AGENT = "Mozilla/5.0 (compatible; WebSearchAgent/5.0)"
MAX_BYTES = 5_000_000
FAKE_IP = ipaddress.ip_network("198.18.0.0/15")  # 部分代理软件会把所有域名解析到这个网段


async def check_public(url: str) -> None:
    """只放行解析到公网的 http 和 https 地址。"""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise BackendError("blocked", "只支持 http 和 https 网址")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise BackendError("not_found", f"域名解析失败：{error}") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        fake = ip.version == 4 and ip in FAKE_IP and os.environ.get("WSA_ALLOW_FAKE_IP") == "1"
        if not ip.is_global and not fake:
            raise BackendError("blocked", f"{p.hostname} 指向非公网地址")


def kind_of(status: int) -> str:
    if status in (404, 410):
        return "not_found"
    if status == 429:
        return "rate_limit"
    return "server" if status >= 500 else "blocked"


class WebBackend:
    hint = (
        "Write queries for a web search engine: a few specific words, rare names first. Use the language in which the "
        "answer is most likely written, and try English as well for international topics."
    )

    def __init__(
        self,
        serper_key: str | None = None,
        jina_key: str | None = None,
        timeout: float = 20,
        transport: httpx.AsyncBaseTransport | None = None,
        check=check_public,
    ):
        self.key = serper_key or os.environ.get("SERPER_API_KEY") or os.environ.get("GOOGLE_SEARCH_KEY", "")
        self.jina = jina_key or os.environ.get("JINA_API_KEY", "")
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10),
            transport=transport,
            headers={"User-Agent": AGENT},
            limits=httpx.Limits(max_connections=12),
        )
        self.check, self.failed, self.titles = check, Counter(), {}
        self.limit = asyncio.Semaphore(4)  # Serper 免费档每秒最多 5 次请求

    async def close(self) -> None:
        await self.http.aclose()

    async def _retry(self, job, attempts: int = 3):
        for i in range(attempts):
            try:
                return await job()
            except httpx.TimeoutException:
                error = BackendError("timeout")
            except httpx.HTTPError as e:
                error = BackendError("server", repr(e))
            except BackendError as e:
                error = e
            if error.kind not in ("timeout", "rate_limit", "server") or i == attempts - 1:
                raise error
            await asyncio.sleep(0.8 * 2**i)

    async def search(self, query: str, limit: int) -> list[Hit]:
        async def job():
            r = await self.http.post(
                "https://google.serper.dev/search", headers={"X-API-KEY": self.key}, json={"q": query, "num": 10}
            )  # 超过 10 条要多扣额度
            if r.status_code != 200:
                raise BackendError("blocked" if r.status_code in (400, 401, 403) else kind_of(r.status_code), r.text)
            return r.json()

        async with self.limit:
            rows = (await self._retry(job)).get("organic") or []
        hits = []
        for x in rows[:limit]:
            if x.get("link"):
                self.titles[x["link"]] = x.get("title") or x["link"]
                date = f"[{x['date']}] " if x.get("date") else ""
                hits.append(Hit(x["link"], self.titles[x["link"]], x["link"], date + (x.get("snippet") or "")))
        return hits

    async def fetch(self, doc: str) -> Document:
        host, problem = urlparse(doc).netloc, None
        if self.failed[host] < 3:
            try:
                text, title = await self._retry(lambda: self._direct(doc), attempts=2)
                self.failed[host] = 0
                return Document(doc, doc, title or self.titles.get(doc, doc), text)
            except BackendError as error:
                if error.detail.startswith(("只支持", "域名解析")) or "非公网" in error.detail:
                    raise
                self.failed[host] += 1
                problem = error
        try:
            text = await self._retry(lambda: self._jina(doc), attempts=2)
        except BackendError as error:
            raise problem or error from None
        return Document(doc, doc, self.titles.get(doc, doc), text)

    async def _direct(self, url: str) -> tuple[str, str]:
        for _ in range(5):
            await self.check(url)
            async with self.http.stream("GET", url, follow_redirects=False) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["location"])
                    continue
                if r.status_code != 200:
                    raise BackendError(kind_of(r.status_code), f"HTTP {r.status_code}")
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind and not (
                    kind.startswith("text/") or kind in ("application/xhtml+xml", "application/json", "application/xml")
                ):
                    raise BackendError("blocked", f"不支持的内容类型 {kind}")
                body = bytearray()
                async for part in r.aiter_bytes():
                    body += part
                    if len(body) > MAX_BYTES:
                        break
                html = bytes(body).decode(r.encoding or "utf-8", "replace")
            text, title = await asyncio.to_thread(extract, html, url) if "html" in kind or not kind else (html, "")
            if len(text) < 200:
                raise BackendError("blocked", "正文过短，可能需要浏览器渲染")
            return text, title
        raise BackendError("blocked", "跳转次数过多")

    async def _jina(self, url: str) -> str:
        await self.check(url)
        headers = {"Authorization": f"Bearer {self.jina}"} if self.jina else {}
        r = await self.http.get(f"https://r.jina.ai/{url}", headers=headers, timeout=45)
        if r.status_code != 200:
            raise BackendError(kind_of(r.status_code), f"HTTP {r.status_code}")
        text = r.text.split("Markdown Content:", 1)[-1].strip()
        if len(text) < 100:
            raise BackendError("blocked", "备用来源也没有返回正文")
        return text


def extract(html: str, url: str) -> tuple[str, str]:
    """提取正文，保留表格。"""
    import trafilatura

    text = trafilatura.extract(html, url=url, include_tables=True, include_comments=False, favor_recall=True) or ""
    meta = trafilatura.extract_metadata(html)
    return text, (meta.title if meta and meta.title else "")
