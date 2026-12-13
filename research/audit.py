"""Verify exported reports from local files. Never resolve URLs or recorded absolute paths."""
from dataclasses import dataclass
import json
from pathlib import Path
import re

from .agent import build_tasks
from .excerpts import POLICIES
from .policy import MAX_TASKS, decode_reply, parse_findings, parse_note, parse_plan
from .retrieval import CARD_CHARS, segments
from .sources import digest, public_url, read_json


@dataclass(frozen=True)
class Verified:
    report: dict
    ledger: dict
    context: dict  # evidence ID -> (before, exact quote, after, first line, last line)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def response_path(root, call):
    filename = re.split(r"[/\\]", call["response_path"])[-1]
    require(re.fullmatch(r"[0-9a-f]{32}\.json", filename), "invalid_response_path")
    return root / "model_responses" / filename


def saved_exchange(root, call):
    raw = read_json(response_path(root, call))
    require(raw["status"] == "received" and raw["purpose"] == call["purpose"], "wrong_model_response")
    usage = raw["response"]["usage"]
    # Match model_requests.provider_usage when the provider reports only the two components.
    require(usage and all(type(usage.get(k)) is int and usage[k] > 0
                          for k in ("prompt_tokens", "completion_tokens")), "model_usage_changed")
    total = usage["prompt_tokens"] + usage["completion_tokens"]
    require(usage.get("total_tokens") in (None, total) and call["accounted_tokens"] == total and
            call["provider_usage"] == {"prompt_tokens": usage["prompt_tokens"],
                                       "completion_tokens": usage["completion_tokens"], "total_tokens": total},
            "model_usage_changed")
    payload = json.loads(raw["request"]["messages"][1]["content"])
    return payload, decode_reply(raw["response"]["choices"][0]["message"]["content"])


def verify_reviews(root, ledger, result, docs, cards):
    """Replay each local decision from the selected SDK segments, not the displayed task summary."""
    reviews = [c for c in ledger["calls"] if c["purpose"] == "research_review"]
    events = result["events"]
    require(len(reviews) == sum(e["action"] == "observation" for e in events), "review_count_mismatch")
    plan = next((e for e in events if e["action"] == "plan"), None)
    goals = [(t["goal"], t["query"]) for t in plan["tasks"]] if plan else []
    planning = [c for c in ledger["calls"] if c["purpose"] == "research_plan"]
    if planning:
        require(len(planning) == 1 and plan and not plan["shared"], "wrong_plan_origin")
        payload, response = saved_exchange(root, planning[0])
        limit = min(MAX_TASKS, events[0]["max_reads"])
        require(payload == {"question": result["question"], "max_tasks": limit, "read_budget": events[0]["max_reads"]}
                and goals == parse_plan(response, limit), "wrong_plan")
    tasks = {t.task_id: t for t in build_tasks(result["question"], goals)}
    coords = {(c["snapshot_sha256"], c["start"], c["end"]): eid for eid, c in cards.items()}
    responses = iter(reviews)
    for i, read in enumerate(events):
        if read["action"] not in ("read", "no_candidate"):
            continue
        task = tasks[read["task"]]
        require(task.active and read["query"] == task.query, "inactive_or_wrong_task")
        task.attempts += 1
        if read["action"] == "no_candidate":
            if not read["pending_url"]:
                task.status = "exhausted"
            continue
        obs = events[i+1]
        if obs["action"] == "review_deferred":
            require(result["stop"] == "reserved_" + obs["reason"] and obs["task"] == task.task_id,
                    "invalid_review_deferral")
            continue
        require(obs["action"] == "observation", "missing_observation")
        payload, response = saved_exchange(root, next(responses))
        sha, start = read["sha256"], read["start"]
        text = docs[sha][start:read["end"]]
        parts = segments(text)
        require(payload == {"goal": task.goal, "query": task.query, "source": read["url"],
                            "previous_evidence": [cards[eid]["quote"] for eid in task.ids[-2:]],
                            "segments": {str(k): text[a:b] for k, (a, b) in enumerate(parts, 1)}},
                "review_request_changed")
        parsed = parse_note(response, len(parts))
        chosen = [parts[k-1] for k in parsed.select]
        ids = [coords.get((sha, start+a, start+b)) for a, b in chosen]
        new = [eid for eid in ids if eid not in task.ids]
        require(None not in ids and new == obs["evidence_ids"], "review_selection_changed")
        task.observe(parsed, new)
        require(obs["observed"] == parsed.status and obs["status"] == task.status and
                obs["conflict"] == task.conflict and obs["note"] == parsed.note and
                obs["omitted_chars"] == parsed.omitted_chars and
                obs["note_warning"] == ("note_too_long" if parsed.omitted_chars else None), "review_response_changed")
        if task.active and result["strategy"] == "adaptive":
            before = task.query
            reason = task.rewrite(parsed.next_query)
            change = events[i+2]
            if reason:
                require(change["action"] == "rewrite_blocked" and change["reason"] == reason and
                        change["proposed"] == parsed.next_query and change["retained"] == before, "rewrite_changed")
            else:
                require(change["action"] == "replan" and change["previous_query"] == before and
                        change["query"] == task.query, "rewrite_changed")
            require(change["task"] == task.task_id, "rewrite_task_changed")
    for item in result["tasks"]:
        require(item["evidence_ids"] == tasks[item["task"]].ids, "task_evidence_mismatch")
    require(result["tasks"] == [t.state() for t in tasks.values()], "task_state_changed")


def verify_synthesis(root, ledger, result, cards, supplied):
    """Bind displayed claims to the recorded SDK request/response, even after moving the run."""
    calls = [c for c in ledger["calls"] if c["purpose"] == "main_final"]
    require(len(calls) == int(bool(supplied)), "synthesis_call_count")
    if not calls:
        return
    payload, response = saved_exchange(root, calls[0])
    require(payload["question"] == result["question"] and
            len(payload["evidence"]) == len(supplied) and
            {e["evidence_id"] for e in payload["evidence"]} == supplied, "synthesis_request_changed")
    if result["schema"] == 2:
        brief = [{"task": t["task"], "goal": t["goal"], "status": "conflict" if t["conflict"] else t["status"]}
                 for t in result["tasks"]]
        require(payload["tasks"] == brief, "synthesis_goals_changed")
    for entry in payload["evidence"]:
        e = cards[entry["evidence_id"]]
        require(entry["quote"] == e["quote"] and entry["source"] == e["url"], "synthesis_quote_changed")
        if result["schema"] == 2:
            owners = [t["task"] for t in result["tasks"] if e["evidence_id"] in t["evidence_ids"]]
            require(entry["tasks"] == owners, "synthesis_ownership_changed")
    require(response == {"findings": result["findings"]}, "synthesis_response_changed")


def verify_extraction(events, cards):
    policy = events[0].get("excerpts", "sliding")
    selected = [e for e in events if e["action"] == "extract"]
    if policy == "sliding":
        require(not selected, "unexpected_extract")
        return
    reads = [e for e in events if e["action"] == "read"]
    require(policy in POLICIES and not events[0]["model_enabled"] and
            not any(e["action"] == "observation" for e in events) and
            [e["read_seq"] for e in selected] == [r["seq"] for r in reads], "excerpt_schedule_changed")
    for i, (event, read) in enumerate(zip(selected, reads)):
        ids = event["evidence_ids"]
        max_parts = 1 if policy in ("lead", "lead_share", "transfer", "boundary", "dynamic") else 2
        require(event["seq"] > reads[-1]["seq"] and 1 <= len(ids) <= max_parts
                and all(eid in cards for eid in ids), "invalid_excerpt_count")
        spans = [(cards[eid]["start"], cards[eid]["end"]) for eid in ids]
        require(all(a[1] < b[0] for a, b in zip(spans, spans[1:])), "overlapping_excerpts")
        used = sum(b-a for a, b in spans)
        require(event["allowance"] == CARD_CHARS and event["characters"] == used, "excerpt_charge_changed")
        if policy in ("lead", "boundary", "equal_multi"):
            require(used <= CARD_CHARS, "excerpt_share_exceeded")
        if i % 2 == 0:
            pair = reads[i:i+2]
            remaining = (sum(min(r["end"]-r["start"], CARD_CHARS) for r in pair)
                         if policy == "matched" else len(pair)*CARD_CHARS)
        remaining -= used
        require(remaining >= 0, "excerpt_budget_exceeded")


def verify(directory):
    root = Path(directory)
    result = read_json(root / "report.json")
    ledger = read_json(root / "run.json")
    events = [json.loads(line) for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    require(result["schema"] in (1, 2) and ledger["status"] == "finished" and
            ledger["run_id"] == result["run_id"] and not ledger["in_flight_count"], "incomplete_run")
    require(events and events == result["events"] and events[0]["action"] == "start" and
            events[-1]["action"] == "finish" and events[-1]["status"] == result["status"] and
            events[0]["question"] == result["question"] and events[0]["strategy"] == result["strategy"],
            "event_trace_mismatch")
    model = events[0]["model_enabled"]
    require(events[0].get("review_protocol", 1) == result["schema"], "review_protocol_changed")
    docs, contexts, read_keys = {}, {}, set()
    cards = {e["evidence_id"]: e for e in result["evidence"]}
    require(len(cards) == len(result["evidence"]), "duplicate_evidence")
    verify_extraction(events, cards)
    tasks = {t["task"]: t for t in result["tasks"]}
    supplied = set()
    count = 0
    bytes_read = 0
    for i, e in enumerate(events):
        require(e["seq"] == i + 1, "event_sequence")
        if e["action"] == "read":
            sha = e["sha256"]
            require(re.fullmatch("[0-9a-f]{64}", sha) and public_url(e["url"]), "invalid_snapshot_reference")
            if sha not in docs:
                raw = (root / "snapshots" / (sha + ".txt")).read_bytes()
                require(digest(raw) == sha, "snapshot_changed")
                docs[sha] = raw.decode("utf-8")
            a, b = e["start"], e["end"]
            require(0 <= a < b <= len(docs[sha]) and (sha, a, b) not in read_keys, "invalid_read_window")
            read_keys.add((sha, a, b))
            bytes_read += len(docs[sha][a:b].encode("utf-8"))
        elif e["action"] == "follow_source":
            a, b = e["start"], e["end"]
            require(events[i+1]["action"] == "read" and events[i+1]["doc"] == e["target"] and any(
                earlier["action"] == "read" and earlier["doc"] == e["source"] and
                earlier["start"] <= a < b <= earlier["end"] and docs[earlier["sha256"]][a:b] == e["name"]
                for earlier in events[:i]), "unread_source_link")
        elif e["action"] in ("observation", "extract"):
            read = events[e["read_seq"]-1] if e["action"] == "extract" else events[i-1]
            require(read["action"] == "read" and read["task"] == e["task"] and e["task"] in tasks,
                    "observation_without_read")
            sha = read["sha256"]
            text = docs[sha]
            for eid in e["evidence_ids"]:
                require(eid in cards and (result["schema"] == 2 or eid not in contexts)
                        and eid in tasks[e["task"]]["evidence_ids"],
                        "unregistered_evidence")
                card = cards[eid]
                a, b = card["start"], card["end"]
                identity = json.dumps([result["run_id"], read["url"], sha, a, b], ensure_ascii=False)
                require(eid == "ev_" + digest(identity.encode("utf-8"))[:24] and card["url"] == read["url"]
                        and card["snapshot_sha256"] == sha and card["doc"] == read["doc"],
                        "evidence_identity_mismatch")
                require(card["title"] == read.get("title", card["title"]) and
                        card["retrieved_at"] == read["retrieved_at"], "source_display_mismatch")
                require(read["start"] <= a < b <= read["end"] and text[a:b] == card["quote"],
                        "quote_mismatch")
                contexts[eid] = (text[read["start"]:a], text[a:b], text[b:read["end"]],
                                 text.count("\n", 0, a)+1, text.count("\n", 0, b-1)+1)
        elif e["action"] == "synthesize":
            supplied = set(e["offered_ids"])
            omitted = set(e["omitted_ids"])
            count += 1
            require(model and count == 1 and (supplied | omitted) == set(contexts) and
                    not supplied.intersection(omitted) and e["finding_count"] == len(result["findings"]),
                    "invalid_synthesis_inputs")
    require(len(read_keys) == result["reads"] <= events[0]["max_reads"] and bytes_read == result["read_bytes"],
            "read_budget_mismatch")
    require(set(cards) == set(contexts) == {i for t in tasks.values() for i in t["evidence_ids"]},
            "evidence_trace_mismatch")
    if result["schema"] == 2 and (cards or (root/"evidence.json").exists()):
        saved = read_json(root / "evidence.json")
        require(saved["run_id"] == ledger["run_id"] and set(saved["evidence"]) == set(cards),
                "store_index_changed")
        for eid, card in cards.items():
            entry = saved["evidence"][eid]
            require(all(entry[k] == card[k] for k in ("evidence_id", "url", "start", "end", "snapshot_sha256")),
                    "store_span_changed")
    if model and result["schema"] == 2:
        verify_reviews(root, ledger, result, docs, cards)
    findings = parse_findings({"findings": result["findings"]}, supplied)
    verify_synthesis(root, ledger, result, cards, supplied)
    cited = {eid for f in findings for eid in f["evidence_ids"]}
    gaps = [k for k, t in tasks.items() if t["conflict"] or t["status"] != "enough"
            or not cited.intersection(t["evidence_ids"])]
    if model:
        expected = "insufficient" if not findings else "partial" if gaps else "draft"
    else:
        expected = "evidence_only" if cards else "no_evidence"
    require(gaps == result["gaps"] and expected == result["status"], "invalid_claim_of_completion")
    return Verified(result, ledger, contexts)
