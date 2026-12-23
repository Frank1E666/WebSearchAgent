"""模型调用层：OpenAI 兼容接口，异步，带重试、错误分类和计费。

上层只看到 Reply 或 LLMError。错误分五类，处理方式不同：
- 限流、服务端错误、超时：指数退避后重试。
- 内容审查拒绝：不重试，由主循环移除触发的工具输出后继续。
- 请求不合法、鉴权失败：不重试，直接上报。
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from dataclasses import dataclass, field

import httpx

from .cost import CostLedger, Usage

BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
RETRYABLE = {"rate_limit", "server", "timeout"}


class LLMError(RuntimeError):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail[:300]}")
        self.kind, self.detail = kind, detail


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class Reply:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning: str = ""
    usage: Usage = Usage()
    finish_reason: str = ""
    yuan: float = 0.0
    seconds: float = 0.0
    attempts: int = 1

    def message(self) -> dict:
        """写回对话历史的消息。思考内容不写回，避免历史膨胀。"""
        m: dict = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            m["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in self.tool_calls
            ]
        return m


def classify(status: int, body: str) -> str:
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    if status == 400 and "inspection" in body.lower():
        return "content_filter"
    return "server" if status >= 500 else "bad_request"


class LLM:
    def __init__(
        self,
        ledger: CostLedger | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 180,
        max_attempts: int = 5,
        max_concurrency: int = 16,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.ledger = ledger or CostLedger()
        self.timeout, self.max_attempts = timeout, max_attempts
        self._sem = asyncio.Semaphore(max_concurrency)
        key = api_key or os.environ.get("DASHSCOPE_API_KEY", "")
        self._http = httpx.AsyncClient(
            base_url=base_url or os.environ.get("LLM_BASE_URL") or BASE_URL,
            headers={"Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(timeout, connect=8),
            transport=transport,
            limits=httpx.Limits(max_connections=max_concurrency + 4),
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def chat(
        self,
        messages: list[dict],
        model: str,
        *,
        tools: list[dict] | None = None,
        tool_choice=None,
        json_mode: bool = False,
        thinking: bool = False,
        thinking_budget: int | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        purpose: str = "main",
        tag: str = "",
    ) -> Reply:
        body: dict = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
            "enable_thinking": thinking,
        }
        if thinking and thinking_budget:
            body["thinking_budget"] = thinking_budget
        if tools:
            body.update(tools=tools, tool_choice=tool_choice or "auto", parallel_tool_calls=True)
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        start, last = time.monotonic(), None
        for attempt in range(1, self.max_attempts + 1):
            self.ledger.check()
            try:
                async with self._sem:
                    reply = await asyncio.wait_for(self._once(body), self.timeout)
                reply.attempts, reply.seconds = attempt, time.monotonic() - start
                reply.yuan = self.ledger.add(model, reply.usage, purpose=purpose, tag=tag)
                return reply
            except asyncio.CancelledError:
                # 并行的尝试里有一次先通过时，其余请求会被取消。服务端可能已经计费，按输入长度保守记一笔
                size = sum(len(str(m.get("content") or "")) for m in messages) // 3
                self.ledger.add(model, Usage(size, 0), purpose=purpose, tag=tag, cancelled=True)
                raise
            except LLMError as error:
                last = error
            except (TimeoutError, httpx.TimeoutException):
                last = LLMError("timeout", f"{self.timeout}s 内没有完成")
            except httpx.HTTPError as error:
                last = LLMError("server", repr(error))
            if last.kind not in RETRYABLE or attempt == self.max_attempts:
                raise last
            await asyncio.sleep(min(30, 1.5 * 2 ** (attempt - 1)) * (0.7 + 0.6 * random.random()))
        raise last  # pragma: no cover

    async def _once(self, body: dict) -> Reply:
        reply, calls = Reply(), {}
        async with self._http.stream("POST", "/chat/completions", json=body) as r:
            if r.status_code != 200:
                text = (await r.aread()).decode("utf-8", "ignore")
                raise LLMError(classify(r.status_code, text), text)
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    text = json.dumps(chunk["error"], ensure_ascii=False)
                    raise LLMError("content_filter" if "inspection" in text.lower() else "server", text)
                if chunk.get("usage"):
                    u = chunk["usage"]
                    reply.usage = Usage(
                        u.get("prompt_tokens") or 0,
                        u.get("completion_tokens") or 0,
                        (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
                        (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                    )
                for choice in chunk.get("choices") or []:
                    d = choice.get("delta") or {}
                    reply.content += d.get("content") or ""
                    reply.reasoning += d.get("reasoning_content") or ""
                    for c in d.get("tool_calls") or []:
                        slot = calls.setdefault(c.get("index", 0), ToolCall("", "", ""))
                        slot.id = c.get("id") or slot.id
                        f = c.get("function") or {}
                        slot.name = f.get("name") or slot.name
                        slot.arguments += f.get("arguments") or ""
                    reply.finish_reason = choice.get("finish_reason") or reply.finish_reason
        if not reply.finish_reason:
            raise LLMError("server", "流在结束标记之前中断")
        reply.tool_calls = [c for _, c in sorted(calls.items())]
        for i, c in enumerate(reply.tool_calls):
            c.id = c.id or f"call_{int(time.time() * 1000)}_{i}"
        return reply


def parse_json(text: str) -> dict | list | None:
    """从模型输出里取出 JSON。只去掉代码围栏和前后多余文字，不猜测、不补全内容。"""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = text.find(opener), text.rfind(closer)
        if 0 <= a < b:
            try:
                return json.loads(text[a : b + 1])
            except json.JSONDecodeError:
                continue
    return None
