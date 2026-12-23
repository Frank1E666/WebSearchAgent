"""联网后端：重试、备用来源、内网防护、站点熔断和缓存回放。全部用本地替身，不访问网络。"""

import httpx
import pytest
from conftest import DOCS, FakeBackend

from websearch_agent.backends import BackendError
from websearch_agent.backends.cached import CachedBackend
from websearch_agent.backends.web import WebBackend, check_public

PAGE = (
    "<html><head><title>Elin Ward</title></head><body><article>"
    + "".join(f"<p>Elin Ward was born in Bergen in 1961 and made films about canals, part {i}.</p>" for i in range(12))
    + "</article></body></html>"
)


async def allow(url):
    return None


def web(handler, check=allow):
    return WebBackend("key", transport=httpx.MockTransport(handler), check=check)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    async def nothing(_):
        return None

    monkeypatch.setattr("websearch_agent.backends.web.asyncio.sleep", nothing)


async def test_search_retries_transient_errors_and_maps_results():
    seen = []

    def handler(r):
        seen.append(r)
        if len(seen) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "organic": [
                    {"title": "T", "link": "https://a.org/x", "snippet": "S", "date": "2020"},
                    {"title": "no link"},
                ]
            },
        )

    hits = await web(handler).search("q", 5)
    assert len(seen) == 2 and seen[1].headers["x-api-key"] == "key"
    assert [(h.doc, h.title, h.snippet) for h in hits] == [("https://a.org/x", "T", "[2020] S")]


async def test_bad_key_is_not_retried():
    seen = []

    def handler(r):
        seen.append(1)
        return httpx.Response(403)

    with pytest.raises(BackendError) as e:
        await web(handler).search("q", 5)
    assert e.value.kind == "blocked" and len(seen) == 1


async def test_page_text_is_extracted_and_redirects_are_checked():
    checked = []

    async def check(url):
        checked.append(url)

    def handler(r):
        if r.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return httpx.Response(200, text=PAGE, headers={"content-type": "text/html; charset=utf-8"})

    doc = await web(handler, check).fetch("https://a.org/old")
    assert (
        "born in Bergen in 1961" in doc.text
        and doc.title == "Elin Ward"
        and checked == ["https://a.org/old", "https://a.org/new"]
    )


async def test_blocked_site_uses_the_backup_and_is_skipped_after_three_failures():
    direct = []

    def handler(r):
        if r.url.host == "r.jina.ai":
            return httpx.Response(200, text="Title: x\nMarkdown Content:\n" + "Elin Ward was born in Bergen. " * 10)
        direct.append(str(r.url))
        return httpx.Response(403)

    backend = web(handler)
    for i in range(5):
        assert "born in Bergen" in (await backend.fetch(f"https://a.org/{i}")).text
    assert len(direct) == 3


async def test_original_error_is_reported_when_the_backup_fails_too():
    with pytest.raises(BackendError) as e:
        await web(lambda r: httpx.Response(404 if r.url.host == "a.org" else 500)).fetch("https://a.org/gone")
    assert e.value.kind == "not_found"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.8/",
        "http://[::1]/",
        "file:///etc/passwd",
        "ftp://a.org/x",
    ],
)
async def test_private_addresses_and_other_schemes_are_refused(url):
    with pytest.raises(BackendError) as e:
        await check_public(url)
    assert e.value.kind == "blocked"


async def test_redirect_to_a_private_address_is_refused():
    async def check(url):
        if "internal" in url:
            raise BackendError("blocked", "指向非公网地址")

    calls = []

    def handler(r):
        calls.append(r.url.host)
        return httpx.Response(302, headers={"location": "http://internal/secret"})

    with pytest.raises(BackendError) as e:
        await web(handler, check).fetch("https://a.org/x")
    assert e.value.kind == "blocked" and calls == ["a.org"], "不能请求内网地址，也不能把它交给备用来源"


async def test_recorded_run_can_be_replayed_offline(tmp_path):
    live = FakeBackend(dict(DOCS))
    rec = CachedBackend(live, tmp_path)
    hits, doc = await rec.search("Ash Canal", 3), await rec.fetch("bio")
    await rec.search("Ash Canal", 3)
    assert (rec.hits, rec.misses, len(live.searched)) == (1, 2, 1)
    replay = CachedBackend(None, tmp_path, "replay")
    assert await replay.search("Ash Canal", 3) == hits and await replay.fetch("bio") == doc
    with pytest.raises(BackendError):
        await replay.search("never asked", 3)
