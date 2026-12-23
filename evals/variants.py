"""消融开关。只存在于评测代码里，产品只有一条策略。

每个变体去掉完整策略中的一个环节，其余完全相同。用法：python -m evals.run <运行名> --variant single_model
"""

from __future__ import annotations

import dataclasses

from websearch_agent import prompts
from websearch_agent.agent import Agent
from websearch_agent.attempt import Attempt
from websearch_agent.context import Context
from websearch_agent.ledger import Ledger

RETRY = """

Earlier attempts failed. Do not repeat them.
{failed}
Queries already used: {queries}
Start again from a different angle: begin with {start}, look for a different kind of source, and consider candidates that \
were not tried."""


class Informed(Attempt):
    """后续尝试知道哪些候选已被否定，沿用同一份规划，旧查询和读过的文档不再重复。"""

    async def _begin(self) -> None:
        before = [a for a in self.run.attempts if a.number < self.number and hasattr(a, "tools")]
        if not before:
            return await super()._begin()
        self.event("attempt", number=self.number, model=self.model)
        old = before[-1]
        ledger = Ledger(old.ledger.target, old.ledger.constraints)
        self.event("plan", reused=True, ledger=ledger.snapshot())
        self.open(ledger)
        for name in ("alias", "docs", "readings"):
            setattr(self.tools, name, dict(getattr(old.tools, name)))
        self.tools.queries = list(old.tools.queries)
        failed = "\n".join(
            f"- {a.answer[:100]}: supported {', '.join(v.ids('supported')) or 'nothing'}; not supported "
            f"{', '.join(v.ids('contradicted') + v.ids('unknown'))}"
            for x in before
            for a, v, _ in x.proposals
        )
        task = prompts.TASK.format(question=self.question, ledger=ledger.render()) + RETRY.format(
            failed=failed or "- no candidate was found",
            start=ledger.ids[self.number * 2 % len(ledger.ids)],
            queries="; ".join(q for q, _, _ in self.tools.queries[-60:]),
        )
        system = prompts.SYSTEM.format(hint=getattr(self.run.backend, "hint", prompts.SEARCH_HINT))
        self.ctx = Context(system, task, self.cfg.context_limit, self.cfg.keep_rounds)


VARIANTS: dict[str, tuple[type[Attempt], dict]] = {
    "": (Attempt, {}),
    "informed": (Informed, {"parallel": 1}),  # 顺序重试，并带上失败信息
    "single_model": (Attempt, {"strong_model": ""}),  # 不升级模型
    "cheap_once": (Attempt, {"max_attempts": 1}),  # 便宜模型只做一次尝试
    "strong_once": (Attempt, {"max_attempts": 1, "main_model": "qwen3.8-flash"}),  # 强模型只做一次尝试
}


def build(name: str, llm, backend, config) -> Agent:
    kind, changes = VARIANTS[name]
    agent = Agent(llm, backend, dataclasses.replace(config, **changes))
    agent.attempt_type = kind
    return agent
