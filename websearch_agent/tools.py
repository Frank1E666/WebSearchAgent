"""工具层：参数校验、并发执行、去重和结构化报错。

工具出错不会中断任务。参数不合法、文档打不开、来源被拒绝等情况都会作为工具结果返回给模型，
并写明原因和可行的下一步，由模型改正后继续。
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .backends import Backend, BackendError, Hit
from .evidence import EvidenceError, EvidenceStore, terms
from .ledger import Ledger
from .llm import LLM, LLMError
from .reader import Reading, read
from .scout import scout
from .trace import Tracer


class _Args(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SearchArgs(_Args):
    """Run several queries at once. Promising documents are opened automatically and returned as exact quotes with \
evidence IDs. The rest are listed by title."""

    why: str = Field(
        "",
        description="one or two sentences: what is settled so far, which condition or candidate this \
targets",
    )
    queries: list[str] = Field(min_length=1, max_length=4, description="1 to 4 different queries, 3 to 8 words each")


class ReadArgs(_Args):
    """Open up to 3 documents and extract exact quotes that matter for the goal and the conditions."""

    docs: list[str] = Field(min_length=1, max_length=3, description="document IDs from search results, such as D7")
    goal: str = Field(min_length=3, description="what you want to learn from these documents")


class RecallArgs(_Args):
    """Show stored evidence again with the text around it."""

    ids: list[str] = Field(min_length=1, max_length=6, description="evidence IDs such as E12")


class FinishArgs(_Args):
    """Submit the final answer. An independent checker reviews it against the cited quotes."""

    answer: str = Field(min_length=1, description="only the requested name, number, date or phrase")
    explanation: str = Field("", description="two or three sentences linking the evidence to the answer")
    evidence: list[str] = Field(default_factory=list, description="evidence IDs that support the answer")
    confidence: int = Field(50, ge=0, le=100, description="how likely the answer is right, 0 to 100")


ARGS: dict[str, type[_Args]] = {"search": SearchArgs, "read": ReadArgs, "recall": RecallArgs, "finish": FinishArgs}


def schema(name: str) -> dict:
    model = ARGS[name]
    body = model.model_json_schema()
    props = {k: {a: b for a, b in v.items() if a not in ("title", "default")} for k, v in body["properties"].items()}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": " ".join(model.__doc__.split()),
            "parameters": {"type": "object", "properties": props, "required": body.get("required", [])},
        },
    }


def parse(name: str, arguments: str) -> _Args:
    """校验参数，失败时抛出 ValueError，内容可以直接返回给模型。"""
    if name not in ARGS:
        raise ValueError(f"unknown tool {name}. Available tools: {', '.join(ARGS)}")
    try:
        return ARGS[name].model_validate_json(arguments or "{}")
    except ValidationError as error:
        why = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in error.errors()[:3])
        need = {k: v.get("type", "") for k, v in schema(name)["function"]["parameters"]["properties"].items()}
        raise ValueError(f"invalid arguments for {name} ({why}). Expected {need}. Send the call again.") from None


class Toolbox:
    def __init__(
        self,
        backend: Backend,
        llm: LLM,
        reader_model: str,
        store: EvidenceStore,
        ledger: Ledger,
        question: str,
        *,
        results: int = 10,
        auto_read: int = 3,
        max_chars: int = 24_000,
        fetch_seconds: float = 30,
        tag: str = "",
        tracer: Tracer | None = None,
    ):
        self.backend, self.llm, self.reader_model, self.store = backend, llm, reader_model, store
        self.ledger, self.question, self.results, self.max_chars, self.tag = ledger, question, results, max_chars, tag
        self.auto_read, self.fetch_seconds, self.tracer = auto_read, fetch_seconds, tracer or Tracer()
        self.alias: dict[str, str] = {}  # 后端文档 -> 短编号
        self.docs: dict[str, tuple[str, str]] = {}  # 短编号 -> (后端文档, 标题)
        self.queries: list[tuple[str, frozenset[str], list[str]]] = []
        self.readings: dict[str, list[str]] = {}  # 短编号 -> 读过的目标
        self.rejected: list[tuple[str, str]] = []
        self.counts = dict(search=0, repeated=0, read=0, recall=0, errors=0, quotes_dropped=0)
        self.new_support = self.actions = 0  # 本轮新的支持证据和真正执行的操作，用来判断是否停滞

    async def _timed(self, job):
        """给后端调用加硬性时限，慢站点不会拖住整轮。"""
        try:
            return await asyncio.wait_for(job, self.fetch_seconds)
        except TimeoutError:
            raise BackendError("timeout", f"{self.fetch_seconds:.0f} 秒内没有返回") from None

    # ---- 搜索 ----
    def _id(self, hit: Hit) -> str:
        if hit.doc not in self.alias:
            self.alias[hit.doc] = f"D{len(self.alias) + 1}"
            self.docs[self.alias[hit.doc]] = (hit.doc, hit.title)
        return self.alias[hit.doc]

    def _similar(self, words: frozenset[str]) -> tuple[str, list[str]] | None:
        for text, old, docs in self.queries:
            if words and len(words & old) / len(words | old) >= 0.85:
                return text, docs
        return None

    async def _retrieve(self, query: str) -> list[Hit] | BackendError:
        try:
            with self.tracer.span("retrieve", query=query) as span:
                hits = await self._timed(self.backend.search(query, self.results))
                span["hits"] = len(hits)
            return hits
        except BackendError as error:
            return error

    async def _all(self, queries: list[str]) -> tuple[list[str], dict[str, Hit]]:
        """并行执行一轮查询，返回给模型看的说明和去重后的文档。与之前基本相同的查询不再执行。

        编号按查询顺序分配，与各条查询谁先返回无关，因此结果是确定的。
        """
        jobs: list[tuple[str, tuple | None, asyncio.Task | str]] = []
        for query in queries:
            words = frozenset(terms(query))
            old = self._similar(words)
            if old:
                self.counts["repeated"] += 1
                jobs.append((query, None, old[0]))
                continue
            slot = (query, words, [])
            self.queries.append(slot)
            jobs.append((query, slot, asyncio.create_task(self._retrieve(query))))
        await asyncio.gather(*(job for _, slot, job in jobs if slot))
        lines, rows = [], {}
        for query, slot, job in jobs:
            if slot is None:
                lines.append(
                    f'query "{query}" repeats "{job}" and was not run. Try a different angle, another condition or '
                    "another name."
                )
                continue
            hits = job.result()
            if isinstance(hits, BackendError):
                self.queries.remove(slot)
                self.counts["errors"] += 1
                lines.append(f'query "{query}" failed ({hits.kind}). Try again later or use another query.')
                continue
            self.counts["search"] += 1
            self.actions += 1
            for hit in hits:
                did = self._id(hit)
                slot[2].append(did)
                rows.setdefault(did, hit)
            lines.append(
                f'query "{query}": {len(hits)} documents'
                if hits
                else f'query "{query}" returned nothing. Use fewer or different words.'
            )
        return lines, rows

    async def search(self, args: SearchArgs) -> str:
        queries = list(dict.fromkeys(q.strip() for q in args.queries if q.strip()))
        if not queries:
            return "ERROR all queries were empty"
        lines, rows = await self._all(queries)
        # 读过的文档不再参与筛选，其余按查询顺序和名次排列
        fresh = {d: h for d, h in rows.items() if d not in self.readings}
        picks: list[tuple[str, str]] = []
        if fresh and self.auto_read:
            table = [(d, h.title, urlparse(h.url).netloc.removeprefix("www."), h.snippet) for d, h in fresh.items()]
            try:
                picks = await scout(
                    self.llm, self.reader_model, self.ledger, self.question, args.why, table, self.auto_read, self.tag
                )
            except LLMError as error:  # 筛选失败时退回到按检索名次打开
                self.counts["errors"] += 1
                picks = [(d, args.why or "check the conditions") for d in list(fresh)[: self.auto_read]]
                lines.append(f"(screening failed: {error.kind}, opened the top results instead)")
        if picks:
            lines.append("\nOpened:")
            lines += await asyncio.gather(*(self._read(d, goal) for d, goal in picks))
        rest = [f"{d} {h.title[:70]}" for d, h in fresh.items() if d not in dict(picks)]
        if rest:
            lines.append("\nNot opened: " + "; ".join(rest[:14]))
        read = [d for d in rows if d in self.readings and d not in dict(picks)]
        if read:
            lines.append("Read before: " + ", ".join(read[:10]))
        return "\n".join(lines)

    # ---- 阅读 ----
    async def _read(self, did: str, goal: str) -> str:
        did = did.strip().strip("[]")
        if did not in self.docs:
            self.counts["errors"] += 1
            return f"{did}: unknown document ID. Use IDs shown in search results."
        if any(set(terms(goal)) == set(terms(g)) for g in self.readings.get(did, [])):
            return f"{did}: already read with this goal. Its evidence is stored, use recall or read another document."
        key, title = self.docs[did]
        try:
            with self.tracer.span("fetch", doc=key) as span:
                doc = await self._timed(self.backend.fetch(key))
                span["chars"] = len(doc.text)
            got: Reading = await read(
                self.llm,
                self.reader_model,
                self.store,
                self.ledger,
                self.question,
                doc,
                goal,
                max_chars=self.max_chars,
                tag=self.tag,
            )
        except BackendError as error:
            self.counts["errors"] += 1
            return f"{did}: could not be opened ({error.kind}). Use another document."
        except LLMError as error:
            self.counts["errors"] += 1
            return f"{did}: could not be processed ({error.kind}). Use another document."
        self.readings.setdefault(did, []).append(goal)
        self.actions += 1
        self.counts["read"] += 1
        self.counts["quotes_dropped"] += got.dropped
        self.rejected += [(did, q) for q in got.rejected]
        lines = [
            f'{did} "{title[:110]}"'
            + ("" if got.coverage >= 1 else f" (read {got.coverage:.0%}, the most relevant parts)")
        ]
        for item, constraint, about, verdict in got.items:
            if (
                self.ledger.add(constraint, about, verdict, item.id)
                and verdict == "supports"
                and constraint in self.ledger.ids
            ):
                self.new_support += 1
            lines.append(f'  {item.id} [{constraint} {verdict}, about {about}] "{item.quote}"')
        if not got.items:
            lines.append("  no usable evidence")
        if got.leads:
            lines.append("  leads: " + "; ".join(got.leads))
        if got.note:
            lines.append("  note: " + got.note)
        return "\n".join(lines)

    async def read(self, args: ReadArgs) -> str:
        docs = list(dict.fromkeys(args.docs))
        return "\n\n".join(await asyncio.gather(*(self._read(d, args.goal) for d in docs)))

    # ---- 回看证据 ----
    async def recall(self, args: RecallArgs) -> str:
        self.counts["recall"] += 1
        out = []
        for eid in args.ids:
            try:
                c = self.store.cite(eid, context=300)
                out.append(f'{eid} from "{c["title"][:90]}": ...{c["before"]}[[{c["quote"]}]]{c["after"]}...')
            except EvidenceError as error:
                out.append(f"{eid}: {error}")
        return "\n\n".join(out)
