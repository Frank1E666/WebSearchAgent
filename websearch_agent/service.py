"""HTTP 服务：提交任务、实时查看过程、取消、幂等重试和运行指标。

POST   /v1/runs              提交问题，立即返回任务编号。带 Idempotency-Key 重复提交时返回同一个任务
GET    /v1/runs/{id}         状态和结果
GET    /v1/runs/{id}/events  过程事件（SSE），断线后可以带 Last-Event-ID 续传
DELETE /v1/runs/{id}         取消
GET    /healthz  /metrics    健康检查和 Prometheus 指标
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agent import Agent

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
SHOWN = {
    "plan",
    "attempt",
    "think",
    "tool",
    "verify",
    "settle",
    "no_candidate",
    "resume",
    "error",
    "finish",
}  # 推给前端的事件
LATENCY = (10, 30, 60, 120, 300, 600)


class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=4000)


@dataclass
class Job:
    id: str
    question: str
    status: str = QUEUED
    created: float = field(default_factory=time.time)
    result: dict | None = None
    error: str = ""
    events: list[dict] = field(default_factory=list)
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task | None = None

    def view(self) -> dict:
        return dict(
            id=self.id,
            question=self.question,
            status=self.status,
            created=self.created,
            result=self.result,
            error=self.error,
            events=len(self.events),
        )


class Jobs:
    """任务管理：限制同时运行和排队的数量，保留最近的结果。"""

    def __init__(
        self, make_agent, *, running: int = 4, waiting: int = 32, keep: int = 500, run_dir: Path | None = None
    ):
        self.make_agent, self.sem, self.limit, self.keep = (
            make_agent,
            asyncio.Semaphore(running),
            running + waiting,
            keep,
        )
        self.run_dir, self.jobs, self.keys = run_dir, OrderedDict(), {}
        self.finished, self.yuan, self.tokens, self.seconds = Counter(), 0.0, Counter(), []

    def active(self) -> int:
        return sum(j.status in (QUEUED, RUNNING) for j in self.jobs.values())

    def submit(self, question: str, key: str | None) -> tuple[Job, bool]:
        if key and key in self.keys:
            job = self.jobs[self.keys[key]]
            if job.question != question:
                raise HTTPException(409, "同一个 Idempotency-Key 对应的问题不同")
            return job, False
        if self.active() >= self.limit:
            raise HTTPException(429, "排队任务已满，请稍后重试", headers={"Retry-After": "30"})
        job = Job(uuid.uuid4().hex[:16], question)
        self.jobs[job.id] = job
        if key:
            self.keys[key] = job.id
        while len(self.jobs) > self.keep:
            old = next((k for k, j in self.jobs.items() if j.status not in (QUEUED, RUNNING)), None)
            if old is None:
                break
            del self.jobs[old]
            self.keys = {k: v for k, v in self.keys.items() if v != old}
        job.task = asyncio.create_task(self._work(job))
        return job, True

    async def _emit(self, job: Job, event: dict | None = None) -> None:
        async with job.changed:
            if event:
                job.events.append(event)
            job.changed.notify_all()

    async def _work(self, job: Job) -> None:
        loop, start = asyncio.get_running_loop(), time.monotonic()
        try:
            async with self.sem:
                job.status = RUNNING
                agent: Agent = self.make_agent(
                    lambda e: e["name"] in SHOWN and loop.create_task(self._emit(job, public(e)))
                )
                result = await agent.run(job.question, self.run_dir / job.id if self.run_dir else None, tag=job.id)
                job.result, job.status = asdict(result), DONE
                self.yuan += result.yuan
                self.tokens.update({k: result.usage[k] for k in ("input", "output", "cached")})
        except asyncio.CancelledError:
            job.status = CANCELLED
        except Exception as error:  # 服务边界：任何异常都记为任务失败，不影响其他任务
            job.status, job.error = FAILED, f"{type(error).__name__}: {error}"[:300]
        self.finished[job.status if job.status != DONE else job.result["status"]] += 1
        self.seconds.append(time.monotonic() - start)
        await asyncio.sleep(0)
        await self._emit(job)

    def metrics(self) -> str:
        lines = ["# TYPE wsa_runs_total counter"]
        lines += [f'wsa_runs_total{{status="{k}"}} {v}' for k, v in sorted(self.finished.items())]
        lines += [
            "# TYPE wsa_runs_active gauge",
            f"wsa_runs_active {self.active()}",
            "# TYPE wsa_cost_yuan_total counter",
            f"wsa_cost_yuan_total {self.yuan:.6f}",
            "# TYPE wsa_tokens_total counter",
        ]
        lines += [f'wsa_tokens_total{{kind="{k}"}} {v}' for k, v in sorted(self.tokens.items())]
        lines.append("# TYPE wsa_run_seconds histogram")
        lines += [f'wsa_run_seconds_bucket{{le="{b}"}} {sum(s <= b for s in self.seconds)}' for b in LATENCY]
        lines += [
            f'wsa_run_seconds_bucket{{le="+Inf"}} {len(self.seconds)}',
            f"wsa_run_seconds_sum {sum(self.seconds):.3f}",
            f"wsa_run_seconds_count {len(self.seconds)}",
        ]
        return "\n".join(lines) + "\n"


def public(event: dict) -> dict:
    """推给前端的事件去掉模型配置等内部信息，并限制单条长度。"""
    drop = {"config", "trace_id", "span_id"}
    return {k: (v[:3000] if isinstance(v, str) else v) for k, v in event.items() if k not in drop}


def create_app(make_agent, *, token: str | None = None, run_dir: str | Path | None = None, **limits) -> FastAPI:
    app = FastAPI(title="WebSearchAgent", version="5.0.0")
    jobs = Jobs(make_agent, run_dir=Path(run_dir) if run_dir else None, **limits)
    app.state.jobs = jobs
    token = token if token is not None else os.environ.get("WSA_API_TOKEN", "")

    async def auth(authorization: str = Header("")) -> None:
        if token and authorization != f"Bearer {token}":
            raise HTTPException(401, "需要有效的访问令牌")

    def find(run_id: str) -> Job:
        if run_id not in jobs.jobs:
            raise HTTPException(404, "没有这个任务")
        return jobs.jobs[run_id]

    @app.post("/v1/runs", status_code=202, dependencies=[Depends(auth)])
    async def submit(ask: Ask, idempotency_key: str | None = Header(None)) -> dict:
        job, _ = jobs.submit(ask.question.strip(), idempotency_key)
        return job.view()

    @app.get("/v1/runs/{run_id}", dependencies=[Depends(auth)])
    async def get(run_id: str) -> dict:
        return find(run_id).view()

    @app.delete("/v1/runs/{run_id}", dependencies=[Depends(auth)])
    async def cancel(run_id: str) -> dict:
        job = find(run_id)
        if job.status in (QUEUED, RUNNING) and job.task:
            job.task.cancel()
            await asyncio.wait([job.task], timeout=5)
        return job.view()

    @app.get("/v1/runs/{run_id}/events", dependencies=[Depends(auth)])
    async def events(run_id: str, request: Request, last_event_id: str | None = Header(None)) -> StreamingResponse:
        job, start = find(run_id), int(last_event_id) + 1 if (last_event_id or "").isdigit() else 0

        async def stream():
            i = start
            while not await request.is_disconnected():
                while i < len(job.events):
                    yield f"id: {i}\nevent: {job.events[i]['name']}\ndata: {json.dumps(job.events[i], ensure_ascii=False)}\n\n"
                    i += 1
                if job.status not in (QUEUED, RUNNING):
                    yield f"event: end\ndata: {json.dumps(job.view(), ensure_ascii=False)}\n\n"
                    return
                try:
                    async with job.changed:
                        await asyncio.wait_for(job.changed.wait(), 10)
                except TimeoutError:
                    yield ": ping\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    @app.get("/healthz")
    async def health() -> dict:
        return {"status": "ok", "active": jobs.active()}

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metrics() -> str:
        return jobs.metrics()

    @app.get("/")
    async def home() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    return app
