"""命令行入口。

wsa ask "问题" [--json] [--run-dir 目录] [--corpus 目录]
wsa resume 目录
wsa serve [--port 8000]
wsa mcp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from .agent import Agent, Config, Result
from .backends.cached import CachedBackend
from .backends.web import WebBackend
from .cost import CostLedger
from .llm import LLM

MARK = {"supported": "有证据", "contradicted": "被反驳", "unknown": "未核实"}
STATUS = {"verified": "全部条件都有证据", "partial": "部分条件没有核实", "insufficient": "证据不足，没有作答"}


def backend(corpus: str | None = None, cache: str | None = None):
    if corpus:
        from .backends.corpus import CorpusBackend

        return CorpusBackend(corpus)
    web = WebBackend()
    return CachedBackend(web, cache) if cache else web


def make_llm() -> LLM:
    limit = os.environ.get("WSA_COST_LIMIT")
    return LLM(CostLedger(os.environ.get("WSA_COST_FILE") or None, float(limit) if limit else None))


def show(r: Result) -> str:
    lines = [f"答案：{r.answer or '没有找到有证据支持的答案'}", f"状态：{STATUS[r.status]}，把握 {r.confidence}%"]
    if r.explanation:
        lines.append(f"说明：{r.explanation}")
    if r.checks:
        lines.append("条件核对：")
        names = {c["id"]: c["text"] for c in r.ledger["constraints"]}
        lines += [
            f"  {c} {MARK[v['verdict']]} {names[c]}" + (f"（{', '.join(v['evidence'])}）" if v["evidence"] else "")
            for c, v in r.checks.items()
        ]
    if r.citations:
        lines.append("引用：")
        lines += [
            f"  [{c['id']}] {c['title']}\n      {c['url']}\n      「{' '.join(c['quote'].split())}」"
            for c in r.citations
        ]
    lines.append(
        f"用时 {r.seconds:.0f} 秒，{r.rounds} 轮，搜索 {r.counts.get('search', 0)} 次，阅读 {r.counts.get('read', 0)} 篇，费用 {r.yuan:.3f} 元"
    )
    return "\n".join(lines)


async def ask(a: argparse.Namespace) -> int:
    def progress(e: dict) -> None:
        if a.quiet:
            return
        if e["name"] == "plan":
            print("条件：" + "；".join(c["text"] for c in e["ledger"]["constraints"]), file=sys.stderr)
        elif e["name"] == "think":
            for name, args in e["calls"]:
                print(f"第 {e['round']} 轮 {name} {args[:160]}", file=sys.stderr)

    llm = make_llm()
    try:
        agent = Agent(llm, backend(a.corpus, a.cache), Config(), progress)
        r = await (agent.resume(a.run_dir) if a.cmd == "resume" else agent.run(a.question, a.run_dir))
    finally:
        await llm.close()
    print(json.dumps(asdict(r), ensure_ascii=False, indent=2) if a.json else show(r))
    return 0 if r.answer else 2


def app():
    """给 uvicorn 用的应用工厂。"""
    from .service import create_app

    llm, source = make_llm(), backend(os.environ.get("WSA_CORPUS"), os.environ.get("WSA_CACHE"))
    return create_app(
        lambda on_event: Agent(llm, source, Config(), on_event), run_dir=os.environ.get("WSA_RUN_DIR", "runs/service")
    )


def main() -> None:
    p = argparse.ArgumentParser(prog="wsa", description="带证据核验的多跳联网检索 Agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("ask", help="回答一个问题")
    q.add_argument("question")
    q.add_argument("--run-dir", type=Path, help="保存轨迹、快照和检查点的目录")
    r = sub.add_parser("resume", help="从检查点继续一次中断的任务")
    r.add_argument("run_dir", type=Path)
    for x in (q, r):
        x.add_argument("--json", action="store_true", help="输出完整的 JSON 结果")
        x.add_argument("--quiet", action="store_true", help="不显示过程")
        x.add_argument("--corpus", help="使用本地语料目录，不联网")
        x.add_argument("--cache", help="缓存搜索结果和网页的目录")
    s = sub.add_parser("serve", help="启动 HTTP 服务和网页界面")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    sub.add_parser("mcp", help="以 MCP 工具的形式提供给其他 Agent")
    a = p.parse_args()
    if a.cmd in ("ask", "resume"):
        sys.exit(asyncio.run(ask(a)))
    if a.cmd == "serve":
        import uvicorn

        uvicorn.run("websearch_agent.cli:app", factory=True, host=a.host, port=a.port)
    if a.cmd == "mcp":
        from .mcp_server import serve

        serve()


if __name__ == "__main__":
    main()
