"""One bounded research loop, shared by library replay, model synthesis and live search."""
from dataclasses import dataclass, field
import json
import re

from evidence_store import EvidenceError, EvidenceStore
from model_requests import ModelResponseProtocolError
from run_context import ExplorationBudgetExhausted, RunContext, RunStopped, bind_run
from .excerpts import POLICIES, select_excerpts
from .policy import (MAX_TASKS, Note, ProtocolError, RejectedObservation, RESERVE, normalized,
                     pack_evidence, parse_plan)
from .retrieval import CARD_CHARS, STRATEGIES, SOURCE_STRATEGIES, split_goals, terms, segments


def save_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


@dataclass
class Task:
    task_id: str
    goal: str
    query: str
    status: str = "pending"
    attempts: int = 0
    ids: list = field(default_factory=list)
    note: str = ""
    covered: set = field(default_factory=set)
    stalled: int = 0
    conflict: bool = False
    seen_queries: set = field(default_factory=set)
    sibling_terms: set = field(default_factory=set)
    sibling_queries: set = field(default_factory=set)

    @property
    def active(self):
        return self.status not in ("enough", "exhausted", "stalled", "conflict_pending")

    def observe(self, result, new_ids):
        self.ids.extend(new_ids)
        self.note = result.note
        self.conflict |= result.status == "conflict"
        self.stalled = 0 if new_ids else self.stalled + 1
        self.status = result.status
        if self.conflict and result.status == "enough":
            self.status = "conflict_pending"
        elif self.stalled >= 2 and result.status != "enough":
            self.status = "stalled"

    def rewrite(self, proposed):
        """Retain the original search on a cycle or explicit switch to a sibling topic."""
        key = normalized(proposed)
        if key in self.seen_queries:
            return "repeated_query"
        if key in self.sibling_queries or self.sibling_terms.intersection(terms(proposed)):
            return "sibling_topic"
        self.query = proposed
        self.seen_queries.add(key)

    def state(self):
        return {"task": self.task_id, "goal": self.goal, "query": self.query,
                "status": self.status, "attempts": self.attempts,
                "evidence_ids": self.ids.copy(), "note": self.note, "conflict": self.conflict}

    def missing(self, index):
        weights = index.weights(self.query)
        return [t for t in weights if t not in self.covered]

    def priority(self, index):
        # Every goal gets an initial turn. Break ties by how much of the goal remains unseen.
        weights = index.weights(self.query)
        missing = sum(w for t, w in weights.items() if t not in self.covered)
        return self.attempts, not self.conflict, -(missing / sum(weights.values()) if weights else 0)


def build_tasks(question, goals):
    # Restrict only names explicitly in the question and assigned to other goals.
    # A new entity discovered in a passage can still bridge to another document.
    names = {s.casefold() for s in re.findall(r"[A-Za-z][A-Za-z0-9_]*", question)
             if s != s.lower() or "_" in s}
    queries = {normalized(q) for _, q in goals}
    scopes = [names.intersection(terms(goal + " " + q)) for goal, q in goals]
    assigned = set().union(*scopes)
    return [Task(f"T{i}", goal, q, seen_queries={normalized(q)}, sibling_terms=assigned - scope,
                 sibling_queries=queries - {normalized(q)})
            for i, ((goal, q), scope) in enumerate(zip(goals, scopes), 1)]


class Researcher:
    """Runs once per question. Share an immutable library index across independent runs."""

    def __init__(self, index, *, strategy="plan", reads=4, model=None, web=None, excerpts="sliding"):
        if strategy not in STRATEGIES + SOURCE_STRATEGIES or not 1 <= reads <= 12:
            raise ValueError("Unknown strategy or invalid reading limit")
        if web and (not model or index.documents):
            raise ValueError("Web research requires a model and a fresh empty index")
        if excerpts not in POLICIES or (model and excerpts != "sliding"):
            raise ValueError("Custom excerpt policies require offline research")
        self.excerpts = excerpts
        self.pending = []
        self.focus = set()
        self.index = index
        self.strategy = strategy
        self.reads = reads
        self.model = model
        self.web = web
        self.events = []
        self.seen = set()
        self.history = []
        self.tasks = []
        self.locations = {}
        self.read_bytes = 0

    def event(self, action, **details):
        entry = {"seq": len(self.events) + 1, "action": action, **details}
        self.events.append(entry)
        with (self.ctx.directory / "events.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def run(self, question, context=None, *, shared_plan=None):
        if self.events or not 0 < len(question.strip()) <= 1200:
            raise ValueError("Use a fresh researcher and a 1..1200 character question")
        self.ctx = ctx = context or RunContext(max_calls=20, max_tokens_estimate=64000, timeout_seconds=180)
        self.store = EvidenceStore(ctx.directory, ctx.run_id)
        self.question = question.strip()
        self.event("start", question=self.question, strategy=self.strategy, max_reads=self.reads,
                   source_mode="web" if self.web else "library", model_enabled=bool(self.model),
                   review_protocol=2, **({"excerpts": self.excerpts} if not self.model else {}))
        ok = False
        try:
            with bind_run(ctx):
                ctx.check()
                if self.model:
                    ctx.reserve_finalization(RESERVE, 20)
                try:
                    self._plan(shared_plan)
                    reason = self._explore()
                except ExplorationBudgetExhausted as stop:
                    reason = "reserved_" + stop.dimension
                ctx.check()
                self.event("end_exploration", reason=reason)
                if self.pending:
                    self._pack()
                result = self._report(reason)
                ctx.check()
                self.event("finish", status=result["status"])
                result["events"] = self.events
                save_json(ctx.directory / "report.json", result)
                ok = True
                return result
        except (ProtocolError, RunStopped, ModelResponseProtocolError, EvidenceError) as exc:
            category = "evidence" if isinstance(exc, EvidenceError) else getattr(exc, "category", None)
            ctx.cancel(str(exc), category=category)
            self.event("stop", reason=str(exc), category=ctx.summary()["stop_category"])
            raise
        finally:
            # Retain execution evidence on any exception, without catching or serializing its body.
            ctx.finish("finished" if ok else "failed")

    def _plan(self, shared_plan):
        if shared_plan is not None:
            goals = parse_plan(shared_plan, min(MAX_TASKS, self.reads))
        elif self.strategy in ("legacy", "flat", *SOURCE_STRATEGIES):
            goals = [(self.question, self.question)]
        elif self.model:
            goals = self.model.plan(self.question, self.reads)
        else:
            goals = [(g, g) for g in split_goals(self.question)]
        self.tasks = build_tasks(self.question, goals)
        self.event("plan", shared=shared_plan is not None, tasks=[task.state() for task in self.tasks])

    def _explore(self):
        adaptive = self.strategy == "adaptive"
        for _ in range(self.reads):
            self.ctx.check()
            active = [t for t in self.tasks if t.active]
            if not active:
                break
            task = min(active, key=lambda t: t.priority(self.index) if adaptive else t.attempts)
            if self.web:
                cursor = len(self.web.history)
                new = self.web.expand(task.query, self.index)
                self.event("discover", task=task.task_id, query=task.query, result=new,
                           tools=self.web.history[cursor:])
            task.attempts += 1
            chunk, edge = self.index.next_read(task.query, self.strategy, self.seen, self.history, task.covered)
            if not chunk:
                remaining = bool(self.web and self.web.has_unread_hit(task.query))
                if not remaining:
                    task.status = "exhausted"
                self.event("no_candidate", task=task.task_id, query=task.query, pending_url=remaining)
                continue
            if edge:
                self.event("follow_source", task=task.task_id, **edge)
            self._read(task, chunk)
        if all(t.status == "enough" for t in self.tasks):
            return "all_goals_answered"
        if not any(t.active for t in self.tasks):
            return "conflict_pending" if any(t.conflict for t in self.tasks) else "no_progress"
        return "read_limit"

    def _read(self, task, chunk):
        doc = chunk.doc
        self.seen.add(chunk.key)
        self.history.append(chunk)
        self.read_bytes += len(chunk.text.encode("utf-8"))
        folder = self.ctx.directory / "snapshots"
        folder.mkdir(exist_ok=True)
        path = folder / (doc.sha + ".txt")
        if not path.exists():
            path.write_bytes(doc.text.encode("utf-8"))
        self.event("read", task=task.task_id, query=task.query, doc=doc.key, title=doc.title, url=doc.url,
                   sha256=doc.sha, start=chunk.start, end=chunk.end,
                   source_kind=doc.kind, retrieved_at=doc.retrieved_at)
        if self.excerpts != "sliding":
            # Freeze the original schedule before borrowing another window's allowance.
            # Adaptive retrieval still sees exactly the old focus terms, never future reads.
            self.pending.append((task, task.query, chunk, self.events[-1]["seq"]))
            task.status = "excerpt"
            if self.strategy == "adaptive":
                a, b = self.index.excerpt(task.query, chunk)
                key = (task.task_id, doc.key, chunk.start+a, chunk.start+b)
                task.stalled = task.stalled + 1 if key in self.focus else 0
                self.focus.add(key)
                task.covered.update(terms(chunk.text[a:b]))
                if task.stalled >= 2:
                    task.status = "stalled"
                else:
                    self.event("replan", task=task.task_id, previous_query=task.query,
                               query=task.query, status=task.status, uncovered_terms=task.missing(self.index))
            return
        if self.model:
            parts = segments(chunk.text)
            previous = [self.store.materialize_citation(i, evidence_ids=task.ids)["quote"] for i in task.ids[-2:]]
            payload = {"goal": task.goal, "query": task.query, "previous_evidence": previous,
                       "source": doc.url,
                       "segments": {str(i): chunk.text[a:b] for i, (a, b) in enumerate(parts, 1)}}
            try:
                result = self.model.inspect(payload)
            except ExplorationBudgetExhausted as error:
                self.event("review_deferred", task=task.task_id, reason=error.dimension)
                raise
            except RejectedObservation as error:
                # Only a pointer to the original window. Never grant a rejected selection a citation ID.
                self.event("rejected_observation", task=task.task_id, reason=str(error), sha256=doc.sha,
                           candidates=[{"segment": i, "start": chunk.start + parts[i-1][0],
                                        "end": chunk.start + parts[i-1][1]} for i in error.select])
                raise
            chosen = [parts[i-1] for i in result.select]
        else:
            chosen = [self.index.excerpt(task.query, chunk)]
            result = Note((), "excerpt", "", "")
        new_ids = []
        for span in self._register(chunk, chosen):
            eid = span["evidence_id"]
            if eid in task.ids:
                continue
            task.covered.update(terms(span["quote"]))
            self.locations[eid] = doc.key
            new_ids.append(eid)
        task.observe(result, new_ids)
        self.event("observation", task=task.task_id, evidence_ids=new_ids,
                   status=task.status, note=result.note, observed=result.status, conflict=task.conflict,
                   note_warning="note_too_long" if result.omitted_chars else None,
                   omitted_chars=result.omitted_chars)
        if self.strategy == "adaptive" and task.active:
            before = task.query
            if result.next_query:
                reason = task.rewrite(result.next_query)
                if reason:
                    self.event("rewrite_blocked", task=task.task_id, reason=reason,
                               proposed=result.next_query, retained=before)
                    return
            self.event("replan", task=task.task_id, previous_query=before,
                       query=task.query, status=task.status, uncovered_terms=task.missing(self.index))

    def _register(self, chunk, chosen):
        doc = chunk.doc
        path = self.ctx.directory / "snapshots" / (doc.sha + ".txt")
        spans = [{"start": chunk.start+a, "end": chunk.start+b, "quote": chunk.text[a:b]}
                 for a, b in chosen]
        self.store.add_page({"url": doc.url, "source_kind": doc.kind, "snapshot_path": str(path.resolve()),
                             "snapshot_sha256": doc.sha, "fetched_at": doc.retrieved_at, "evidence": spans})
        return spans

    def _pack(self):
        reads = [(q, chunk) for _, q, chunk, _ in self.pending]
        selections = select_excerpts(self.index, reads, self.excerpts)
        for (task, _, chunk, seq), chosen in zip(self.pending, selections, strict=True):
            self.ctx.check()
            ids = [s["evidence_id"] for s in self._register(chunk, chosen)]
            for eid in ids:
                self.locations[eid] = chunk.doc.key
                if eid not in task.ids:
                    task.ids.append(eid)
            self.event("extract", task=task.task_id, read_seq=seq, evidence_ids=ids,
                       characters=sum(b-a for a, b in chosen), allowance=CARD_CHARS)

    def _report(self, reason):
        # Re-read actual quotes. A saved catalogue or a model note cannot authorize a citation.
        eligible = set(self.locations)
        evidence = []
        for eid, key in self.locations.items():
            citation = self.store.materialize_citation(eid, evidence_ids=eligible)
            doc = self.index.documents[key]
            evidence.append(dict(citation, doc=key, title=doc.title, retrieved_at=doc.retrieved_at,
                                 source_kind=doc.kind))
        findings = []
        candidates = []
        if self.model and evidence:
            self.ctx.begin_finalization(reason)
            brief = [{"task": t.task_id, "goal": t.goal, "status": "conflict" if t.conflict else t.status}
                     for t in self.tasks]
            # Interleave tasks so a long first branch cannot crowd out the others.
            by_id = {e["evidence_id"]: e for e in evidence}
            for depth in range(max(len(t.ids) for t in self.tasks)):
                for task in self.tasks:
                    if depth < len(task.ids):
                        eid = task.ids[depth]
                        if eid in by_id:
                            e = by_id.pop(eid)
                            owners = [t.task_id for t in self.tasks if eid in t.ids]
                            candidates.append({"evidence_id": eid, "tasks": owners,
                                               "quote": e["quote"], "source": e["url"]})
            offered = pack_evidence(self.question, brief, candidates)
            if offered:
                findings = self.model.write(self.question, brief, offered)
            self.event("synthesize", offered_ids=[e["evidence_id"] for e in offered],
                       omitted_ids=[e["evidence_id"] for e in candidates if e not in offered],
                       finding_count=len(findings))
        cited = {i for f in findings for i in f["evidence_ids"]}
        gaps = [t.task_id for t in self.tasks if t.conflict or t.status != "enough" or not cited.intersection(t.ids)]
        if self.model:
            status = "insufficient" if not findings else "partial" if gaps else "draft"
        else:
            status = "evidence_only" if evidence else "no_evidence"
        return {"schema": 2, "run_id": self.ctx.run_id, "question": self.question,
                "strategy": self.strategy, "status": status, "stop": reason,
                "tasks": [t.state() for t in self.tasks], "gaps": gaps, "findings": findings,
                "evidence": evidence, "reads": len(self.seen), "read_bytes": self.read_bytes,
                "support": "exact_spans_only_pending_semantic_review"}
