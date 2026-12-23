"""检查点：每轮结束后保存任务状态，进程中断后各次尝试从自己最近的一轮继续。

只保存恢复所需的数据，网页快照已经单独落盘。先写临时文件再改名，中途断电不会留下半份检查点。
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from .attempt import Attempt
from .context import Context, Turn
from .cost import Usage
from .evidence import Document, Evidence
from .ledger import Constraint, Entry, Ledger
from .tools import FinishArgs
from .verifier import Verdict

if TYPE_CHECKING:
    from .agent import Run

FIELDS = ("round", "idle", "stuck", "acted", "over", "accepted", "error", "notes")
BOX = ("alias", "docs", "readings", "counts")
FILE = "checkpoint.json"


def _pack(a: Attempt) -> dict:
    ctx, box = a.ctx, a.tools
    return dict(
        number=a.number,
        fields={k: getattr(a, k) for k in FIELDS},
        ledger=a.ledger.snapshot(),
        box={k: getattr(box, k) for k in BOX},
        queries=[[q, sorted(words), docs] for q, words, docs in box.queries],
        context=dict(
            system=ctx.system,
            task=ctx.task,
            state=ctx.state,
            scale=ctx.scale,
            turns=[[t.assistant, t.results] for t in ctx.turns],
        ),
        proposals=[[args.model_dump(), asdict(verdict), cited] for args, verdict, cited in a.proposals],
    )


def _unpack(run: Run, s: dict) -> Attempt:
    a, c = Attempt(run, s["number"]), s["context"]
    ledger = Ledger(s["ledger"]["target"], [Constraint(**x) for x in s["ledger"]["constraints"]])
    ledger.entries = [Entry(**x) for x in s["ledger"]["entries"]]
    a.open(ledger)
    for k, v in s["box"].items():
        setattr(a.tools, k, v)
    a.tools.docs = {k: tuple(v) for k, v in a.tools.docs.items()}
    a.tools.queries = [(q, frozenset(words), docs) for q, words, docs in s["queries"]]
    a.ctx = Context(c["system"], c["task"], run.cfg.context_limit, run.cfg.keep_rounds)
    a.ctx.state, a.ctx.scale, a.ctx.turns = c["state"], c["scale"], [Turn(x, y) for x, y in c["turns"]]
    for args, v, cited in s["proposals"]:
        verdict = Verdict(
            {k: tuple(x) for k, x in v["checks"].items()}, v["fits"], v["advice"], v["usable"], v["quoted"]
        )
        a.proposals.append((FinishArgs(**args), verdict, cited))
    for k, v in s["fields"].items():
        setattr(a, k, v)
    return a


def save(run: Run) -> None:
    state = dict(
        question=run.question,
        elapsed=run.elapsed(),
        yuan=run.llm.yuan,
        usage=run.llm.usage.astuple(),
        calls=run.llm.calls,
        evidence=[asdict(e) for e in run.store.items.values()],
        snapshots={d: dict(url=doc.url, title=doc.title, sha256=sha) for d, (doc, sha) in run.store.docs.items()},
        attempts=[_pack(a) for a in run.attempts if a.round and hasattr(a, "ctx")],
        launched=len(run.attempts),
    )
    temporary = run.dir / (FILE + ".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temporary.replace(run.dir / FILE)


def question(directory: str | Path) -> str:
    return json.loads((Path(directory) / FILE).read_text(encoding="utf-8"))["question"]


def load(run: Run) -> None:
    """把检查点写回一个刚建好的 Run。快照被改过时，引用阶段会拒绝，这里不重复检查。"""
    s = json.loads((run.dir / FILE).read_text(encoding="utf-8"))
    run.offset, run.llm.yuan, run.llm.usage, run.llm.calls = s["elapsed"], s["yuan"], Usage(*s["usage"]), s["calls"]
    for d, m in s["snapshots"].items():
        text = (run.dir / "snapshots" / f"{m['sha256']}.txt").read_text(encoding="utf-8")
        run.store.docs[d] = (Document(d, m["url"], m["title"], text), m["sha256"])
    for e in s["evidence"]:
        item = Evidence(**e)
        run.store.items[item.id] = item
        run.store.keys[(item.doc, item.start, item.end)] = item.id
    done = {a["number"]: _unpack(run, a) for a in s["attempts"]}
    run.attempts = [done.get(n) or Attempt(run, n) for n in range(1, s["launched"] + 1)]  # 还没完成第一轮的尝试重新开始
