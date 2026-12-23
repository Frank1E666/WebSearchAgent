"""MCP 服务：把整条检索策略作为一个工具提供给其他 Agent，返回答案、逐条核对结果和引用。"""

from __future__ import annotations

from .agent import Agent, Config


def build(agent: Agent):
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("websearch-agent")

    @server.tool()
    async def research(question: str) -> dict:
        """Answer a question that needs several searches. Returns a short answer, whether every condition of the question
        was verified, and exact quotes with their URLs. Use it for multi-step factual questions."""
        r = await agent.run(question)
        return dict(
            answer=r.answer,
            status=r.status,
            confidence=r.confidence,
            explanation=r.explanation,
            unverified=[
                c["text"] for c in r.ledger["constraints"] if r.checks.get(c["id"], {}).get("verdict") != "supported"
            ],
            citations=[dict(url=c["url"], title=c["title"], quote=c["quote"]) for c in r.citations],
        )

    return server


def serve() -> None:
    from .cli import backend, make_llm

    build(Agent(make_llm(), backend(), Config())).run()
