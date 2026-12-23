"""调度：整个项目唯一的执行策略。

1. 先用便宜的模型做一次尝试。答案通过独立核验就结束，四成左右的难题和大多数普通问题停在这里。
2. 没有通过就换更强的模型，并行启动几次互相独立的尝试。谁先通过核验就采用谁，其余立即取消。
3. 都没有通过时，按核验支持率择优，并如实标明哪些约束没有核实。

尝试之间不传递失败信息。评测发现独立尝试的互补性更好：带着失败信息顺序重来，反而会被最初的错误方向影响。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import checkpoint
from .attempt import Attempt, Proposal
from .backends import Backend
from .backends.memo import MemoBackend
from .cost import Usage
from .evidence import EvidenceStore
from .ledger import same
from .llm import LLM, Reply
from .trace import Tracer
from .verifier import as_quoted, calibrated

VERIFIED, PARTIAL, INSUFFICIENT = "verified", "partial", "insufficient"


@dataclass(frozen=True)
class Config:
    main_model: str = "qwen3.7-flash"
    strong_model: str = "qwen3.8-flash"  # 第一次尝试没有通过核验时，后续尝试使用的主模型，留空表示不升级
    reader_model: str = "qwen3.7-flash"
    check_model: str = "qwen3.5-flash"  # 复核规划，与写规划的模型不同
    verify_model: str = "qwen3.8-flash"  # 核验答案，在四种候选里对错区分能力最好，见评测报告
    thinking: bool = True
    thinking_budget: int = 1200
    max_attempts: int = 3  # 总共最多尝试几次
    parallel: int = 2  # 第一次没有通过后，每批并行启动几次
    attempt_rounds: int = 12  # 单次尝试的主模型轮数上限
    max_tokens: int = 800_000  # 单次任务的输入加输出总量
    max_seconds: float = 900
    context_limit: int = 24_000  # 主模型单次输入的上限，超过就折叠旧轮次
    keep_rounds: int = 2
    results: int = 10  # 每条查询取回的文档数
    auto_read: int = 3  # 每次搜索自动打开的文档数
    deeper: float = 1.5  # 后续尝试把上面两个数放大的倍数，难题值得看得更深
    read_chars: int = 24_000  # 单篇文档交给读者模型的最大字符数
    fetch_seconds: float = 30  # 单次检索或抓取的时限
    max_verify: int = 2  # 单次尝试里最多提交几次
    accept_support: float = 0.6  # 退回过一次之后，支持比例达到这个值且没有反驳就接受
    max_idle: int = 4  # 连续多少轮没有新的支持证据就要求先提交
    max_stuck: int = 2  # 连续多少轮只有重复操作就要求先提交


@dataclass
class Result:
    question: str
    answer: str = ""
    status: str = INSUFFICIENT  # verified 全部约束有证据，partial 部分有，insufficient 没有可用答案
    confidence: int = 0  # 按核验结果标定的正确概率，百分数
    self_confidence: int = 0  # 模型自报的把握，只用于对比
    explanation: str = ""
    citations: list[dict] = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    ledger: dict = field(default_factory=dict)
    stop: str = ""  # accepted 通过核验，best_effort 择优，error 模型服务不可用
    attempt: int = 0  # 采用的是第几次尝试
    rounds: int = 0
    seconds: float = 0.0
    yuan: float = 0.0
    usage: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    retrieved: list[str] = field(default_factory=list)
    read: list[str] = field(default_factory=list)


class Meter:
    """给一次任务单独计量的模型接口，签名与 LLM.chat 相同。"""

    def __init__(self, llm: LLM, tracer: Tracer):
        self._llm, self._tracer = llm, tracer
        self.usage, self.yuan, self.calls = Usage(), 0.0, {}

    async def chat(self, messages: list[dict], model: str, **kw) -> Reply:
        purpose = kw.get("purpose", "main")
        with self._tracer.span("llm", purpose=purpose, model=model) as span:
            reply = await self._llm.chat(messages, model, **kw)
            u = reply.usage
            span.update(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cached_tokens=u.cached_tokens,
                reasoning_tokens=u.reasoning_tokens,
                yuan=round(reply.yuan, 6),
                attempts=reply.attempts,
                finish_reason=reply.finish_reason,
            )
        self.usage += reply.usage
        self.yuan += reply.yuan
        self.calls[purpose] = self.calls.get(purpose, 0) + 1
        return reply


class Agent:
    def __init__(
        self, llm: LLM, backend: Backend, config: Config | None = None, on_event: Callable[[dict], None] | None = None
    ):
        self.llm, self.backend, self.config, self.on_event = llm, backend, config or Config(), on_event
        self.attempt_type = Attempt

    async def run(self, question: str, run_dir: str | Path | None = None, tag: str = "") -> Result:
        return await Run(self, question.strip(), Path(run_dir) if run_dir else None, tag).execute()

    async def resume(self, run_dir: str | Path, tag: str = "") -> Result:
        """从检查点继续一次中断的任务。"""
        run = Run(self, checkpoint.question(run_dir), Path(run_dir), tag)
        checkpoint.load(run)
        return await run.execute(resumed=True)


class Run:
    """一次任务：管理预算、各次尝试和最终结果。"""

    def __init__(self, agent: Agent, question: str, run_dir: Path | None, tag: str):
        self.agent, self.cfg, self.question, self.dir, self.tag = agent, agent.config, question, run_dir, tag
        self.tracer = Tracer(run_dir / "trace.jsonl" if run_dir else None, agent.on_event)
        self.llm = Meter(agent.llm, self.tracer)
        self.backend, self.store = agent.backend, EvidenceStore(run_dir)
        self.pages = MemoBackend(agent.backend)
        self.started, self.offset = time.monotonic(), 0.0  # offset 是中断前已经用掉的时间
        self.attempts: list[Attempt] = []

    def elapsed(self) -> float:
        return self.offset + time.monotonic() - self.started

    def exhausted(self) -> bool:
        return (
            self.llm.usage.input_tokens + self.llm.usage.output_tokens >= self.cfg.max_tokens
            or self.elapsed() >= self.cfg.max_seconds
        )

    def save(self) -> None:
        if self.dir:
            checkpoint.save(self)

    # ---- 调度 ----
    async def execute(self, resumed: bool = False) -> Result:
        self.tracer.event("resume" if resumed else "start", question=self.question, config=asdict(self.cfg))
        if not self.attempts:
            self._launch(1)
        await self._explore()
        while (
            not self._accepted()
            and len(self.attempts) < self.cfg.max_attempts
            and not self.exhausted()
            and not any(a.error == "budget" for a in self.attempts)
        ):
            self._launch(min(self.cfg.max_attempts, len(self.attempts) + self.cfg.parallel))
            await self._explore()
        return self._result()

    def _launch(self, total: int) -> None:
        self.attempts += [self.agent.attempt_type(self, n) for n in range(len(self.attempts) + 1, total + 1)]

    def _accepted(self) -> Attempt | None:
        return next((a for a in self.attempts if a.accepted), None)

    async def _explore(self) -> None:
        """并行推进所有没有结束的尝试，第一个通过核验后取消其余的。"""
        pending = {asyncio.create_task(a.explore()) for a in self.attempts if not a.over}
        try:
            while pending and not self._accepted():
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # 预期内的错误在尝试内部已经处理，这里只会抛出程序错误
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    # ---- 结果 ----
    def _best(self) -> tuple[Attempt, Proposal] | None:
        """优先采用通过核验的答案。否则取支持减反驳比例最高的，同一答案在不同尝试里被独立提出，每多一次加 0.1。"""
        winner = self._accepted()
        if winner:
            return winner, winner.proposals[-1]
        found = [(a, p) for a in self.attempts for p in a.proposals]

        def score(i: int) -> float:
            again = {a.number for a, p in found if same(p[0].answer, found[i][1][0].answer)}
            return found[i][1][1].margin + 0.1 * (len(again) - 1)

        return found[max(range(len(found)), key=lambda i: (score(i), i))] if found else None

    def _result(self) -> Result:
        boxes, u, best = [a.tools for a in self.attempts if hasattr(a, "tools")], self.llm.usage, self._best()
        counts = sum((Counter(b.counts) for b in boxes), Counter())
        docs = lambda pick: list(dict.fromkeys(b.docs[d][0] for b in boxes for d in pick(b)))  # noqa: E731
        out = Result(
            self.question,
            rounds=sum(a.round for a in self.attempts),
            seconds=round(self.elapsed(), 1),
            yuan=round(self.llm.yuan, 6),
            usage=dict(
                input=u.input_tokens,
                output=u.output_tokens,
                cached=u.cached_tokens,
                reasoning=u.reasoning_tokens,
                calls=self.llm.calls,
            ),
            counts=dict(
                {k: counts[k] for k in ("search", "repeated", "read", "recall", "errors", "quotes_dropped")},
                attempts=len(self.attempts),
                verify=sum(len(a.proposals) for a in self.attempts),
            ),
            retrieved=docs(lambda b: b.docs),
            read=docs(lambda b: b.readings),
        )
        errors = [a.error for a in self.attempts if a.error]
        out.stop = "accepted" if self._accepted() else "error" if errors and not best else "best_effort"
        rejected = [x for b in boxes for x in b.rejected]
        if rejected:
            self.tracer.event("rejected_quotes", items=rejected)
        if best:
            attempt, (args, verdict, cited) = best
            used = list(
                dict.fromkeys(cited + [e for v, ids, _ in verdict.checks.values() if v == "supported" for e in ids])
            )
            out.answer = as_quoted(args.answer, verdict, self.store, used)
            out.explanation, out.self_confidence = args.explanation, args.confidence
            out.attempt, out.ledger, out.confidence = (
                attempt.number,
                attempt.ledger.snapshot(),
                round(100 * calibrated(verdict.margin)),
            )
            out.checks = {c: dict(verdict=v, evidence=ids, reason=why) for c, (v, ids, why) in verdict.checks.items()}
            out.citations = [self.store.cite(e) for e in used]
            out.status = VERIFIED if verdict.fits and verdict.support >= 1 and out.citations else PARTIAL
        elif boxes:
            out.ledger = boxes[0].ledger.snapshot()
        self.tracer.event(
            "finish",
            answer=out.answer,
            status=out.status,
            confidence=out.confidence,
            stop=out.stop,
            attempt=out.attempt,
            rounds=out.rounds,
            yuan=out.yuan,
            usage=out.usage,
            seconds=out.seconds,
        )
        if self.dir:
            (self.dir / "result.json").write_text(
                json.dumps(asdict(out), ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return out
