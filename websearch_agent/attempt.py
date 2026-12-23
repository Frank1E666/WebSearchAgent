"""一次尝试：从规划开始，搜索、阅读、提交、核验，直到答案通过核验、停滞或预算用完。

各次尝试互相独立，只共用证据库、网页缓存、计量和总预算。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING

from . import prompts
from .context import Context, Turn, estimate
from .cost import BudgetExceeded
from .llm import LLMError, Reply, parse_json
from .planner import plan
from .tools import ARGS, FinishArgs, Toolbox, parse, schema
from .verifier import Verdict, verify

if TYPE_CHECKING:
    from .agent import Run

EMPTY = re.compile(
    r"^\W*((none|unknown|n/?a|insufficient)\W*$|not (found|identified|determined|available)\b"
    r"|no (\w+ ){0,4}(found|identified|answer|match\w*)\b|unable to\b|cannot\b|没有找到|无法|未找到|不确定)",
    re.I,
)
Proposal = tuple[FinishArgs, Verdict, list[str]]  # 提交内容、核验结果、模型引用的证据


class Attempt:
    def __init__(self, run: Run, number: int):
        self.run, self.number, self.cfg, self.tag = run, number, run.cfg, run.tag
        self.llm, self.store, self.question = run.llm, run.store, run.question
        self.model = self.cfg.strong_model if number > 1 and self.cfg.strong_model else self.cfg.main_model
        self.round = self.idle = self.stuck = 0
        self.acted = self.over = self.accepted = False  # acted 表示上次提交之后执行过新的搜索或阅读
        self.error = ""
        self.notes: list[str] = []
        self.proposals: list[Proposal] = []

    def event(self, name: str, **attrs) -> None:
        self.run.tracer.event(name, attempt=self.number, **attrs)

    # ---- 流程 ----
    async def explore(self) -> None:
        """运行到结束。模型服务不可用时记下原因，不影响其他尝试。"""
        try:
            if not self.round:
                await self._begin()
            while not self.over:
                self.round += 1
                await self._step(final=self.round >= self.cfg.attempt_rounds or self.run.exhausted())
                self.run.save()
        except LLMError as error:
            self.over, self.error = True, error.kind
            self.event("error", kind=error.kind, detail=error.detail[:300])
        except BudgetExceeded as error:  # 费用触顶：停在这里，由调度层返回目前最好的答案
            self.over, self.error = True, "budget"
            self.event("error", kind="budget", detail=str(error))

    async def _begin(self) -> None:
        self.event("attempt", number=self.number, model=self.model)
        ledger, info = await plan(
            self.llm, self.question, self.cfg.main_model, check_model=self.cfg.check_model, tag=self.tag
        )
        self.event("plan", **info, ledger=ledger.snapshot())
        self.open(ledger)
        system = prompts.SYSTEM.format(hint=getattr(self.run.backend, "hint", prompts.SEARCH_HINT))
        self.ctx = Context(
            system,
            prompts.TASK.format(question=self.question, ledger=ledger.render()),
            self.cfg.context_limit,
            self.cfg.keep_rounds,
        )

    def open(self, ledger) -> None:
        c = self.cfg
        wider = c.deeper if self.number > 1 else 1
        self.ledger = ledger
        self.tools = Toolbox(
            self.run.pages,
            self.llm,
            c.reader_model,
            self.store,
            ledger,
            self.question,
            results=round(c.results * wider),
            auto_read=round(c.auto_read * wider),
            max_chars=c.read_chars,
            fetch_seconds=c.fetch_seconds,
            tag=self.tag,
            tracer=self.run.tracer,
        )

    async def _step(self, final: bool) -> None:
        if self.ctx.full():
            n = self.ctx.fold(self._state())
            self.event("fold", round=self.round, turns=n, size=self.ctx.size())
        settle = not final and (self.stuck >= self.cfg.max_stuck or self.idle >= self.cfg.max_idle)
        if settle:
            self.event("settle", round=self.round, stuck=self.stuck, idle=self.idle)
        reply = await self._ask(final, settle)
        self._note(reply)
        self.event(
            "think",
            round=self.round,
            text=reply.content[:1000],
            calls=[(x.name, x.arguments[:500]) for x in reply.tool_calls],
        )
        turn = Turn(reply.message())
        if not reply.tool_calls:
            if final:
                await self._finish(
                    json.dumps({"answer": reply.content.strip()[:300] or "None", "confidence": 0}), final
                )
                return
            turn.results.append({"role": "user", "content": "Call a tool to continue, or call finish with the answer."})
            self.ctx.turns.append(turn)
            return
        self.tools.new_support = self.tools.actions = 0
        # 先并发执行检索类工具，再处理提交答案，这样核验能用到同一轮新拿到的证据
        work = [x for x in reply.tool_calls if x.name != "finish"]
        done = await asyncio.gather(*(self._tool(x.name, x.arguments) for x in work))
        outputs = {x.id: text for x, text in zip(work, done, strict=True)}
        for x in reply.tool_calls:
            if x.name == "finish" and not self.over:
                outputs[x.id] = await self._finish(x.arguments, final)
        if self.over:
            return
        turn.results += [{"role": "tool", "tool_call_id": x.id, "content": outputs[x.id]} for x in reply.tool_calls]
        if settle:  # 刚提交过一次，核验者给出了新的方向，重新计算停滞
            self.idle = self.stuck = 0
        else:
            self.idle = 0 if self.tools.new_support else self.idle + 1
            self.stuck = 0 if self.tools.actions else self.stuck + 1
        self.acted = self.acted or bool(self.tools.actions)
        turn.results[-1]["content"] += "\n\n" + self._status()
        self.ctx.turns.append(turn)

    # ---- 与模型交互 ----
    def _note(self, reply: Reply) -> None:
        """保留模型自己写下的进展，折叠历史后仍然可见。思考模式下正文常为空，因此也取 search 的 why。"""
        text = reply.content
        for call in reply.tool_calls:
            args = parse_json(call.arguments)
            if isinstance(args, dict):
                text += " " + str(args.get("why") or args.get("goal") or "")
        if text.strip():
            self.notes.append(f"round {self.round}: {' '.join(text.split())[:260]}")

    async def _ask(self, final: bool, settle: bool) -> Reply:
        """final 表示预算用完，settle 表示停滞。两种情况都只提供 finish，区别是停滞时核验不通过还可以继续。"""
        c, only = self.cfg, final or settle
        for _ in range(4):
            messages = self.ctx.messages()
            if only:
                why = "The budget is used up." if final else "The last rounds brought nothing new."
                messages.append(
                    {
                        "role": "user",
                        "content": f"{why} Call finish now with the best answer that the collected "
                        "evidence supports. The checker will say what is missing. If nothing is certain, name the "
                        "most likely candidate and give a low confidence.",
                    }
                )
            self.ctx.size()
            try:
                reply = await self.llm.chat(
                    messages,
                    self.model,
                    tools=[schema(n) for n in (["finish"] if only else ARGS)],
                    max_tokens=2500,
                    tool_choice={"type": "function", "function": {"name": "finish"}} if only else "auto",
                    thinking=c.thinking and not only,
                    thinking_budget=c.thinking_budget,
                    purpose="main",
                    tag=self.tag,
                )
                self.ctx.calibrate(reply.usage.input_tokens)
                return reply
            except LLMError as error:
                if error.kind != "content_filter" or not self._drop_refused():
                    raise
        raise LLMError("content_filter", "移除工具输出后仍被拒绝")

    def _drop_refused(self) -> bool:
        """模型服务拒绝了输入内容时，移除最近一轮工具输出再试。"""
        for turn in reversed(self.ctx.turns):
            live = [m for m in turn.results if m["role"] == "tool" and not m["content"].startswith("[removed")]
            if live:
                for m in live:
                    m["content"] = "[removed: the model service refused this content]"
                self.event("content_removed", round=self.round)
                return True
        return False

    async def _tool(self, name: str, arguments: str) -> str:
        with self.run.tracer.span(
            "tool", attempt=self.number, round=self.round, tool=name, arguments=arguments[:1000]
        ) as span:
            try:
                args = parse(name, arguments)
                text = await getattr(self.tools, name)(args)
            except ValueError as error:
                self.tools.counts["errors"] += 1
                text, span["status"] = f"ERROR {error}", "rejected"
            span["output"] = text[:4000]
        return text

    def _status(self) -> str:
        c, left = self.cfg, self.cfg.attempt_rounds - self.round
        name, got = self.ledger.leader()
        line = (
            f"[status] {left} rounds left. Conditions without evidence: {', '.join(self.ledger.open()) or 'none'}. "
            + (f"Best supported so far: {name} ({', '.join(got)})." if name else "No candidate has support yet.")
        )
        if left <= 2:
            line += " Settle on the best candidate and finish."
        elif self.idle >= c.max_idle - 1:
            line += (
                f" No new supporting evidence for {self.idle} rounds. If the best candidate fits most conditions, call "
                "finish. Otherwise start from another condition or a different kind of name or source."
            )
        return line

    def _state(self) -> str:
        """折叠旧轮次时替代它们的结构化进度。"""
        rows, used, mine = [], 0, {e.evidence for e in self.ledger.entries}
        for item in reversed([self.store.items[e] for e in self.store.items if e in mine]):
            marks = ", ".join(
                sorted(
                    {
                        f"{e.constraint} {e.verdict}"
                        for e in self.ledger.entries
                        if e.evidence == item.id and e.verdict != "related"
                    }
                )
            )
            if not marks and len(rows) > 12:
                continue
            row = f'{item.id} [{marks or "background"}] {item.title[:60]}: "{item.quote[:220]}"'
            used += estimate(row)
            if used > self.cfg.context_limit // 4:
                break
            rows.append(row)
        docs = "; ".join(f"{d} {self.tools.docs[d][1][:50]}" for d in list(self.tools.readings)[-25:])
        return (
            prompts.STATE.format(
                ledger=self.ledger.render(),
                evidence="\n".join(reversed(rows)) or "none",
                queries="; ".join(q for q, _, _ in self.tools.queries[-40:]) or "none",
                docs=docs or "none",
            )
            + "\n\nYour own notes:\n"
            + "\n".join(self.notes[-10:])
        )

    # ---- 提交答案与核验 ----
    async def _finish(self, arguments: str, final: bool) -> str:
        c = self.cfg
        try:
            args = parse("finish", arguments)
        except ValueError as error:
            self.over = final
            return f"ERROR {error}"
        if EMPTY.match(args.answer):  # 没有候选就不必核验，直接结束这次尝试
            self.event("no_candidate", round=self.round, answer=args.answer[:200])
            self.over = True
            return ""
        cited = [e for e in dict.fromkeys(args.evidence) if e in self.store.items]
        pool = list(dict.fromkeys(cited + [e for x in self.ledger.ids for e in self.ledger.evidence_for(x)[-4:]]))[:40]
        try:
            verdict = await verify(
                self.llm,
                c.verify_model,
                self.store,
                self.ledger,
                self.question,
                args.answer,
                args.explanation,
                pool,
                tag=self.tag,
            )
        except LLMError as error:
            verdict = Verdict({x: ("unknown", [], error.kind) for x in self.ledger.ids}, usable=False)
        self.proposals.append((args, verdict, cited))
        self.event(
            "verify",
            round=self.round,
            answer=args.answer,
            confidence=args.confidence,
            explanation=args.explanation,
            fits=verdict.fits,
            support=round(verdict.support, 3),
            checks=verdict.checks,
            advice=verdict.advice,
            pool=pool,
        )
        gaps, bad = verdict.ids("unknown"), verdict.ids("contradicted")
        # 第一次提交要求全部约束有证据，补查过一轮之后允许少量约束无法核实
        need = 1.0 if len(self.proposals) == 1 and not final else c.accept_support
        if verdict.fits and not bad and verdict.support >= need:
            self.over = self.accepted = True
            return ""
        if final or len(self.proposals) >= c.max_verify or not (self.acted or self.tools.actions):
            self.over = True  # 次数用完，或者上次提交后没有做过任何新操作
            return ""
        self.acted = False
        lines = ["The independent checker did not accept this answer yet."]
        if not verdict.fits:
            lines.append(f"- The answer does not have the requested form: {self.ledger.target}")
        for x in bad + gaps:
            v, ids, why = verdict.checks[x]
            lines.append(f"- {x} {v}{' by ' + ', '.join(ids) if ids else ''}: {why}")
        if verdict.advice:
            lines.append(f"Suggestion: {verdict.advice}")
        lines.append(
            "Look for the missing evidence, or switch to another candidate if this one fails, then call finish again."
        )
        return "\n".join(lines)
