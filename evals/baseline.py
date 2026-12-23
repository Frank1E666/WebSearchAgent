"""对照组：官方口径的朴素 ReAct。只用于评测，不属于产品。

与 BrowseComp-Plus 官方框架一致：search 每次一条查询，返回 5 篇文档的开头约 512 token；
get_document 返回正文。历史只追加不折叠，没有规划、证据登记和核验。
模型、检索库和 token 上限与正式策略相同，单篇文档按与正式策略相同的字符数截断。

2026-12-22 的测试集结果出自修正前的版本：token 上限是 50 万，最后一次请求仍开着思考。两处影响见评测报告。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from websearch_agent.agent import INSUFFICIENT, PARTIAL, Agent, Config, Meter, Result
from websearch_agent.backends import BackendError
from websearch_agent.llm import LLMError
from websearch_agent.trace import Tracer

ROUNDS = 36  # 主模型轮数上限，与正式策略三次尝试合计相同

PROMPT = """You are a deep research agent. You need to answer the given question by interacting with a search engine, \
using the search tool provided. Please perform reasoning and use the tools step by step, in an interleaved manner. You \
may use the search tool multiple times.

Question: {question}

Your final response should be in the following format:
Explanation: {{your explanation for your final answer}}
Exact Answer: {{your succinct, final answer}}
Confidence: {{your confidence score between 0% and 100% for your answer}}"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Perform a search on a knowledge source. Returns the top 5 hits with docid and "
            "the beginning of each document.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_document",
            "description": "Retrieve a full document by its docid.",
            "parameters": {"type": "object", "properties": {"docid": {"type": "string"}}, "required": ["docid"]},
        },
    },
]


class Baseline(Agent):
    async def run(self, question: str, run_dir=None, tag: str = "") -> Result:
        c: Config = self.config
        tracer = Tracer(Path(run_dir) / "trace.jsonl" if run_dir else None)
        llm, started, out = Meter(self.llm, tracer), time.monotonic(), Result(question)
        messages = [{"role": "user", "content": PROMPT.format(question=question)}]
        counts, seen, opened = dict(search=0, read=0, errors=0), [], []
        content = ""
        try:
            for out.rounds in range(1, ROUNDS + 1):
                spent = llm.usage.input_tokens + llm.usage.output_tokens
                last = out.rounds == ROUNDS or spent >= c.max_tokens or time.monotonic() - started > c.max_seconds
                if last:
                    messages.append(
                        {
                            "role": "user",
                            "content": "The budget is used up. Do not call tools. Give your final "
                            "response now in the required format.",
                        }
                    )
                reply = await llm.chat(
                    messages,
                    c.main_model,
                    tools=None if last else TOOLS,
                    purpose="main",
                    tag=tag,
                    max_tokens=2500,
                    thinking=c.thinking and not last,  # 与正式策略一致，避免思考用完额度后没有正文
                    thinking_budget=c.thinking_budget,
                )
                messages.append(reply.message())
                if not reply.tool_calls:
                    content, out.stop = reply.content, "budget" if last else "answered"
                    break
                for call in reply.tool_calls:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": await self._tool(call, counts, seen, opened),
                        }
                    )
        except LLMError as error:
            out.stop = "error"
            tracer.event("error", kind=error.kind, detail=error.detail[:300])
        for line in content.replace("**", "").splitlines():
            for key, attr in (
                ("Explanation:", "explanation"),
                ("Exact Answer:", "answer"),
                ("Confidence:", "confidence"),
            ):
                if line.strip().startswith(key):
                    setattr(out, attr, line.split(":", 1)[1].strip())
        digits = "".join(ch for ch in str(out.confidence) if ch.isdigit())
        out.confidence = out.self_confidence = min(100, int(digits)) if digits else 0
        out.answer = out.answer or content.strip()[-300:]
        out.status = PARTIAL if out.answer else INSUFFICIENT
        u = llm.usage
        out.seconds, out.yuan, out.counts = round(time.monotonic() - started, 1), round(llm.yuan, 6), counts
        out.usage = dict(
            input=u.input_tokens,
            output=u.output_tokens,
            cached=u.cached_tokens,
            reasoning=u.reasoning_tokens,
            calls=llm.calls,
        )
        out.retrieved, out.read = list(dict.fromkeys(seen)), list(dict.fromkeys(opened))
        tracer.event("finish", answer=out.answer, stop=out.stop, rounds=out.rounds, yuan=out.yuan)
        return out

    async def _tool(self, call, counts: dict, seen: list, opened: list) -> str:
        try:
            args = json.loads(call.arguments or "{}")
            if call.name == "search":
                counts["search"] += 1
                hits = await self.backend.search(str(args["query"]), 5)
                seen += [h.doc for h in hits]
                rows = []
                for h in hits:
                    text = (await self.backend.fetch(h.doc)).text
                    rows.append({"docid": h.doc, "snippet": text[:2200]})
                return json.dumps(rows, ensure_ascii=False)
            if call.name == "get_document":
                counts["read"] += 1
                doc = await self.backend.fetch(str(args["docid"]))
                opened.append(doc.id)
                return doc.text[: self.config.read_chars]
            return f"Unknown tool {call.name}"
        except (KeyError, TypeError, json.JSONDecodeError, BackendError) as error:
            counts["errors"] += 1
            return f"Error: {type(error).__name__} {error}"
