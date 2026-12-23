"""HTTP 服务：正常流程、事件续传、幂等、限流、取消、鉴权和指标。"""

import asyncio
import json

import httpx
import pytest
from conftest import FakeLLM
from test_agent import FINISH, SEARCH, SEARCH2, base

from websearch_agent.agent import Agent
from websearch_agent.service import create_app


def make(backend, main=None, gate: asyncio.Event | None = None, **kw):
    def factory(on_event):
        agent = Agent(FakeLLM(**base(main=main or [SEARCH, SEARCH2, FINISH])), backend, on_event=on_event)
        if gate:
            run = agent.run

            async def held(*a, **k):
                await gate.wait()
                return await run(*a, **k)

            agent.run = held
        return agent

    app = create_app(factory, token=kw.pop("token", ""), **kw)
    return app, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def wait(client, run_id, headers=None):
    for _ in range(200):
        r = (await client.get(f"/v1/runs/{run_id}", headers=headers)).json()
        if r["status"] not in ("queued", "running"):
            return r
        await asyncio.sleep(0.01)
    raise AssertionError("任务没有结束")


async def test_submit_poll_and_stream(backend, tmp_path):
    _, client = make(backend, run_dir=tmp_path)
    r = await client.post("/v1/runs", json={"question": "Where was the director born?"})
    assert r.status_code == 202
    done = await wait(client, r.json()["id"])
    assert done["status"] == "done" and done["result"]["answer"] == "Bergen" and done["result"]["status"] == "verified"
    text = (await client.get(f"/v1/runs/{done['id']}/events")).text
    ids = [int(x[4:]) for x in text.splitlines() if x.startswith("id: ")]
    assert (
        ids == list(range(done["events"])) and "event: plan" in text and text.rstrip().splitlines()[-2] == "event: end"
    )
    rest = (await client.get(f"/v1/runs/{done['id']}/events", headers={"Last-Event-ID": str(ids[-3])})).text
    assert [int(x[4:]) for x in rest.splitlines() if x.startswith("id: ")] == ids[-2:]
    assert "config" not in json.loads(next(x[6:] for x in text.splitlines() if x.startswith("data: ")))
    assert (tmp_path / done["id"] / "result.json").exists()


async def test_events_are_complete_as_soon_as_a_run_is_done(backend):
    """回归：事件曾经异步写入，任务已显示完成时还缺最后几条，事件流会提前结束。"""
    app, client = make(backend)
    job = app.state.jobs.jobs[(await client.post("/v1/runs", json={"question": "question one"})).json()["id"]]
    while job.status in ("queued", "running"):  # noqa: ASYNC110 要在状态刚变化的那一刻检查
        await asyncio.sleep(0)
    assert job.events[-1]["name"] == "finish"


async def test_live_streams_are_woken_and_end_after_the_last_event(backend):
    """先订阅再开始运行：每个订阅者都要及时收到全部事件，不能靠 10 秒一次的心跳兜底。"""
    gate = asyncio.Event()
    app, client = make(backend, gate=gate)
    run_id = (await client.post("/v1/runs", json={"question": "question one"})).json()["id"]
    streams = [asyncio.create_task(client.get(f"/v1/runs/{run_id}/events")) for _ in range(3)]
    await asyncio.sleep(0.01)
    gate.set()
    for r in await asyncio.wait_for(asyncio.gather(*streams), 5):
        names = [x[7:] for x in r.text.splitlines() if x.startswith("event: ")]
        assert names[-2:] == ["finish", "end"] and len(names) == len(app.state.jobs.jobs[run_id].events) + 1


async def test_same_idempotency_key_runs_once(backend):
    app, client = make(backend)
    key = {"Idempotency-Key": "k1"}
    a = (await client.post("/v1/runs", json={"question": "question one"}, headers=key)).json()
    b = (await client.post("/v1/runs", json={"question": "question one"}, headers=key)).json()
    c = await client.post("/v1/runs", json={"question": "another question"}, headers=key)
    assert a["id"] == b["id"] and len(app.state.jobs.jobs) == 1 and c.status_code == 409


async def test_queue_limit_and_cancel(backend):
    gate = asyncio.Event()
    app, client = make(backend, gate=gate, running=1, waiting=1)
    ids = [(await client.post("/v1/runs", json={"question": f"question {i}"})).json()["id"] for i in range(2)]
    await asyncio.sleep(0.01)
    full = await client.post("/v1/runs", json={"question": "question 3"})
    assert full.status_code == 429 and full.headers["retry-after"] == "30"
    assert (await client.delete(f"/v1/runs/{ids[0]}")).json()["status"] == "cancelled"
    gate.set()
    assert (await wait(client, ids[1]))["status"] == "done"
    metrics = (await client.get("/metrics")).text
    assert 'wsa_runs_total{status="cancelled"} 1' in metrics and 'wsa_runs_total{status="verified"} 1' in metrics


async def test_one_failed_run_does_not_affect_others(backend):
    def broken(on_event):
        raise RuntimeError("boom")

    app = create_app(broken, token="")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    r = await wait(client, (await client.post("/v1/runs", json={"question": "question"})).json()["id"])
    assert r["status"] == "failed" and "boom" in r["error"] and (await client.get("/healthz")).json()["active"] == 0


async def test_token_is_required_when_configured(backend):
    _, client = make(backend, token="secret")
    assert (await client.post("/v1/runs", json={"question": "question"})).status_code == 401
    ok = {"Authorization": "Bearer secret"}
    r = await client.post("/v1/runs", json={"question": "question"}, headers=ok)
    assert r.status_code == 202 and (await wait(client, r.json()["id"], ok))["status"] == "done"
    assert (await client.get("/v1/runs/none", headers=ok)).status_code == 404


async def test_mcp_tool_returns_answer_with_quotes(backend):
    pytest.importorskip("mcp")
    from websearch_agent.mcp_server import build

    server = build(Agent(FakeLLM(**base(main=[SEARCH, SEARCH2, FINISH])), backend))
    tools = await server.list_tools()
    assert [t.name for t in tools] == ["research"]
    out = await server.call_tool("research", {"question": "Where was the director born?"})
    text = json.dumps(out, default=str, ensure_ascii=False)
    assert "Bergen" in text and "https://example.org/bio" in text and "verified" in text
