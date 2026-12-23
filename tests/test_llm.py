"""模型调用层：流式解析、重试、错误分类、费用上限和取消。用本地替身服务器，不联网。"""

import asyncio
import json

import httpx
import pytest

from websearch_agent.cost import BudgetExceeded, CostLedger, Usage
from websearch_agent.llm import LLM, LLMError

MODEL = "qwen3.7-flash"
USAGE = {
    "prompt_tokens": 1000,
    "completion_tokens": 200,
    "prompt_tokens_details": {"cached_tokens": 400},
    "completion_tokens_details": {"reasoning_tokens": 50},
}


def delta(finish=None, **d):
    return {"choices": [{"delta": d, "finish_reason": finish}]}


def sse(*chunks, done=True):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + ("data: [DONE]\n\n" if done else "")
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr("websearch_agent.llm.asyncio.sleep", lambda s: real(0))


def client(*replies, **kw):
    """依次返回预设的响应，最后一个会重复使用。"""
    seen, left = [], list(replies)

    def handler(request):
        seen.append(json.loads(request.content))
        item = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(item, Exception):
            raise item
        return item

    llm = LLM(kw.pop("ledger", CostLedger()), api_key="k", transport=httpx.MockTransport(handler), **kw)
    return llm, seen


async def test_streamed_text_tool_calls_and_usage_are_assembled():
    llm, seen = client(
        sse(
            delta(reasoning_content="think "),
            delta(content="Look "),
            delta(content="here."),
            delta(tool_calls=[{"index": 0, "id": "a", "function": {"name": "search", "arguments": '{"quer'}}]),
            delta(
                tool_calls=[
                    {"index": 0, "function": {"arguments": 'ies": ["x"]}'}},
                    {"index": 1, "id": "b", "function": {"name": "read", "arguments": "{}"}},
                ]
            ),
            delta("tool_calls"),
            {"choices": [], "usage": USAGE},
        )
    )
    r = await llm.chat(
        [{"role": "user", "content": "q"}], MODEL, tools=[{"type": "function"}], thinking=True, thinking_budget=9
    )
    assert (r.content, r.reasoning, r.finish_reason) == ("Look here.", "think ", "tool_calls")
    assert [(c.id, c.name, c.arguments) for c in r.tool_calls] == [
        ("a", "search", '{"queries": ["x"]}'),
        ("b", "read", "{}"),
    ]
    assert r.usage == Usage(1000, 200, 400, 50) and r.yuan == pytest.approx((600 * 0.2 + 400 * 0.04 + 200 * 0.8) / 1e6)
    assert seen[0]["parallel_tool_calls"] is True and seen[0]["thinking_budget"] == 9
    assert "think" not in json.dumps(r.message()), "思考内容不写回历史"


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(503),
        httpx.Response(429, text="slow down"),
        httpx.ReadTimeout("t"),
        httpx.ConnectError("c"),
        sse(delta(content="half"), done=False),
    ],
)
async def test_transient_failures_are_retried(bad):
    llm, seen = client(bad, sse(delta("stop", content="ok"), {"choices": [], "usage": USAGE}))
    r = await llm.chat([{"role": "user", "content": "q"}], MODEL)
    assert r.content == "ok" and r.attempts == 2 and len(seen) == 2


@pytest.mark.parametrize(
    "status,text,kind",
    [(400, "data_inspection_failed", "content_filter"), (400, "bad field", "bad_request"), (401, "", "auth")],
)
async def test_permanent_failures_are_reported_at_once(status, text, kind):
    llm, seen = client(httpx.Response(status, text=text))
    with pytest.raises(LLMError) as e:
        await llm.chat([{"role": "user", "content": "q"}], MODEL)
    assert e.value.kind == kind and len(seen) == 1


async def test_gives_up_after_the_last_attempt():
    llm, seen = client(httpx.Response(500), max_attempts=3)
    with pytest.raises(LLMError) as e:
        await llm.chat([{"role": "user", "content": "q"}], MODEL)
    assert e.value.kind == "server" and len(seen) == 3


async def test_no_request_is_sent_once_the_budget_is_spent():
    ledger = CostLedger(limit_yuan=0.0001)
    llm, seen = client(sse(delta("stop", content="ok"), {"choices": [], "usage": USAGE}), ledger=ledger)
    await llm.chat([{"role": "user", "content": "q"}], MODEL)
    with pytest.raises(BudgetExceeded):
        await llm.chat([{"role": "user", "content": "q"}], MODEL)
    assert len(seen) == 1


async def test_cancelled_request_is_still_booked():
    async def slow(request):
        await asyncio.Event().wait()

    llm = LLM(CostLedger(), api_key="k", transport=httpx.MockTransport(slow))
    task = asyncio.create_task(llm.chat([{"role": "user", "content": "x" * 9000}], MODEL))
    await asyncio.wait([task], timeout=0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert llm.ledger.total == pytest.approx(3000 * 0.2 / 1e6)
