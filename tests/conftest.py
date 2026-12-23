"""测试替身：脚本化的模型和内存语料，不联网、不花钱。"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict

import pytest

from websearch_agent.backends import BackendError, Hit
from websearch_agent.cost import Usage
from websearch_agent.evidence import Document, terms
from websearch_agent.llm import LLMError, Reply, ToolCall


class Crash(BaseException):
    """模拟进程被杀：不属于 Exception，业务代码不会捕获它。"""


class FakeBackend:
    """按词重合度检索。broken 里的文档一打开就报错。"""

    def __init__(self, docs: dict[str, tuple[str, str]], broken: dict[str, str] | None = None):
        self.docs, self.broken, self.fetched, self.searched = docs, broken or {}, [], []

    async def search(self, query: str, limit: int) -> list[Hit]:
        self.searched.append(query)
        if "search" in self.broken:
            raise BackendError(self.broken["search"])
        want = set(terms(query))
        ranked = sorted(
            ((len(want & set(terms(t + " " + x))), d, t, x) for d, (t, x) in self.docs.items()), reverse=True
        )
        return [Hit(d, t, f"https://example.org/{d}", x[:300]) for n, d, t, x in ranked if n][:limit]

    async def fetch(self, doc: str) -> Document:
        self.fetched.append(doc)
        if doc in self.broken:
            raise BackendError(self.broken[doc])
        title, text = self.docs[doc]
        return Document(doc, f"https://example.org/{doc}", title, text)


def call(name: str, _id: str = "", **args) -> Reply:
    return Reply(tool_calls=[ToolCall(_id or f"c{abs(hash(str(args))) % 9999}", name, json.dumps(args))])


class FakeLLM:
    """按用途依次给出预先写好的回复。回复可以是 Reply、字典（转成 JSON 正文）、异常，或接收消息的函数。"""

    def __init__(self, **script):
        self.script = {k: list(v) if isinstance(v, (list, tuple)) else v for k, v in script.items()}
        self.seen: dict[str, list] = defaultdict(list)
        self.delay: dict[str, float] = {}

    async def chat(self, messages, model, *, purpose="main", **kw) -> Reply:
        self.seen[purpose].append(dict(messages=json.loads(json.dumps(messages)), model=model, **kw))
        self.model = model  # 脚本里的函数可以据此区分是第几次尝试
        await asyncio.sleep(self.delay.get(model, 0))
        plan = self.script.get(purpose)
        if plan is None:
            raise AssertionError(f"没有为 {purpose} 准备回复")
        item = plan if callable(plan) else plan.pop(0) if len(plan) > 1 else plan[0]
        if callable(item):
            item = item(messages)
        if isinstance(item, BaseException):
            raise item
        reply = item if isinstance(item, Reply) else Reply(content=json.dumps(item, ensure_ascii=False))
        size = sum(len(m.get("content") or "") for m in messages) // 4
        return Reply(reply.content, reply.tool_calls, "", Usage(size, 50, 0, 0), "stop", 0.001, 0.1, 1)


FILM, BIO = "Ash Canal", "Elin Ward"
DOCS = {
    "film": (
        "Ash Canal (film)",
        "Elin Ward attended a screening of Ash Canal.\nAsh Canal was directed by Elin Ward in 1998.",
    ),
    "bio": ("Elin Ward", "Elin Ward was born in Bergen in 1961. She studied economics before making films."),
    "noise": ("Canal boats", "Canal boats of Europe are often painted by hand."),
}
PLAN = {
    "target": "birthplace of the director",
    "constraints": [
        {"id": "C1", "text": "the person directed Ash Canal", "depends_on": []},
        {"id": "C2", "text": "the birthplace of that person", "depends_on": ["C1"]},
    ],
}


def reader(messages):
    """按文档内容返回引文，模拟读者模型。"""
    text, out = messages[0]["content"], []
    if "directed by Elin Ward" in text:
        out.append(
            {
                "quote": "Ash Canal was directed by Elin Ward in 1998.",
                "constraint": "C1",
                "about": BIO,
                "verdict": "supports",
            }
        )
    if "born in Bergen" in text:
        out.append(
            {"quote": "Elin Ward was born in Bergen in 1961.", "constraint": "C2", "about": BIO, "verdict": "supports"}
        )
    return {"evidence": out, "leads": [], "note": ""}


def scout_all(messages):
    import re

    return {"picks": [{"doc": d, "goal": "check"} for d in re.findall(r"^(D\d+) \|", messages[0]["content"], re.M)]}


def checks(c1="supported", c2="supported", e1=("E1",), e2=("E2",)):
    return {
        "checks": [
            {"constraint": "C1", "verdict": c1, "evidence": list(e1), "reason": "r1"},
            {"constraint": "C2", "verdict": c2, "evidence": list(e2), "reason": "r2"},
        ],
        "answer_fits_target": True,
        "advice": "look up the birthplace",
    }


@pytest.fixture
def backend():
    return FakeBackend(dict(DOCS))


@pytest.fixture
def error():
    return LLMError
