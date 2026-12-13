"""Feed only the three recorded outputs through the actual plan/read path, never a writer."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research.agent import Researcher, save_json
from research.audit import require
from research.policy import ResearchModel, ProtocolError
from research.retrieval import Index, segments
from research.sources import DATA, Document, digest, load_library, read_json
from run_context import RunContext, RunStopped

FIXTURE = Path(__file__).parent / "fixtures/research1212/frame-02.json"


class Prefix(Researcher):
    """Stop at the exact boundary of the recording, even if the new parser accepts it."""

    def _read(self, task, chunk):
        super()._read(task, chunk)
        if len(self.history) == 2:
            raise RunStopped("end_of_recording")


def replay(output, cache=None, strategy="plan"):
    fixture = read_json(FIXTURE)
    windows = fixture["windows"]
    calls = fixture["calls"]
    question = next(q["question"] for q in read_json(DATA / "questions.json") if q["id"] == fixture["qid"])
    sources = {s["id"]: s for s in read_json(DATA / "frameworks.json")}
    for w in windows:
        require(sources[w["doc"]]["sha256"] == w["sha256"], "wrong_snapshot")
    if cache:
        docs = load_library("frameworks", cache)
        originals = {d.key: d.text for d in docs}
        for w in windows:
            require(originals[w["doc"]][w["start"]:w["end"]] == w["text"], "changed_window")
    else:
        docs = [Document(w["doc"], sources[w["doc"]]["title"], sources[w["doc"]]["url"],
                         w["text"], kind="replay_window") for w in windows]
    served = []

    def create(**req):
        i = len(served)
        require(i < len(calls), "no_recorded_response_left")
        c = calls[i]
        require(req["model"] == c["model"] and digest(c["content"].encode()) == c["content_sha256"],
                "recorded_response_changed")
        data = json.loads(req["messages"][1]["content"])
        if i == 0:
            require(data["question"] == question, "different_question")
        else:
            w = windows[i-1]
            expected = {str(k): w["text"][a:b] for k, (a, b) in enumerate(segments(w["text"]), 1)}
            goal = json.loads(calls[0]["content"])["tasks"][i-1]
            require(data["source"] == sources[w["doc"]]["url"] and data["segments"] == expected
                    and data["goal"] == goal["goal"] and data["query"] == goal["query"], "different_review")
        served.append(c["purpose"])
        message = NS(role="assistant", content=c["content"])
        return NS(model=c["model"], usage=NS(**c["usage"]), choices=[NS(message=message, finish_reason=c["finish"])])

    def local_client(**options):
        require(options["max_retries"] == 0, "unexpected_retry_config")
        return nullcontext(NS(chat=NS(completions=NS(create=create))))

    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    save_json(output / "replay.json", {"offline": True, "recorded_usage_only": True, "fixture": digest(FIXTURE.read_bytes())})
    ctx = RunContext(root=output, max_tokens_estimate=64000, max_calls=6, timeout_seconds=180)
    agent = Prefix(Index(docs), strategy=strategy, reads=4, model=ResearchModel(local_client))
    with patch.dict(os.environ, {"DASHSCOPE_API_KEY": ""}):
        try:
            agent.run(question, ctx)
        except (ProtocolError, RunStopped) as e:
            stop = str(e)
        else:
            raise AssertionError("Replay produced a report beyond the recording")
    require(stop in (fixture["expected_stop"], "end_of_recording") and
            served == ["research_plan", "research_review", "research_review"], "unexpected_replay_path")
    require(not (ctx.directory / "report.json").exists(), "fabricated_report")
    # Inspect only what reached the store; translate window-local offsets back to the pinned documents.
    entries = read_json(ctx.directory / "evidence.json")["evidence"]
    spans = []
    for evidence in entries.values():
        w = next(w for w in windows if sources[w["doc"]]["url"] == evidence["url"])
        offset = 0 if cache else w["start"]
        a, b = offset + evidence["start"], offset + evidence["end"]
        citation = agent.store.materialize_citation(evidence["evidence_id"], evidence_ids=agent.locations)
        require(w["start"] <= a < b <= w["end"] and
                citation["quote"] == w["text"][a-w["start"]:b-w["start"]], "quote_mismatch")
        spans.append([w["doc"], a, b])
    labels = read_json(DATA / "labels.json")[fixture["qid"]]
    hits = sum(any(d == doc and x <= a < b <= y for d, x, y in spans) for doc, a, b in labels)
    receipt = {
        "mode": "offline_recorded_prefix", "fixture_sha256": digest(FIXTURE.read_bytes()),
        "strategy": strategy, "library_size": len(docs), "stop": stop,
        "recorded_outputs": len(served), "new_provider_calls": 0, "reports": 0, "paired_scores": 0,
        "original_coordinate_spans": spans, "stored_label_hits": hits, "label_count": len(labels),
        "local_status": [t.status for t in agent.tasks],
        "note_flags": [e["note_warning"] for e in agent.events if e.get("note_warning")],
        "blocked_rewrites": [e["reason"] for e in agent.events if e["action"] == "rewrite_blocked"],
    }
    save_json(output / "receipt.json", receipt)
    return receipt


if __name__ == "__main__":
    def offline(event, args):
        if event.startswith("socket."):
            raise RuntimeError("This replay is offline")
    sys.addaudithook(offline)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--cache", type=Path, help="Optional nine pinned READMEs, otherwise use two exact recorded windows")
    p.add_argument("--strategy", choices=("plan", "adaptive"), default="plan")
    args = p.parse_args()
    print(json.dumps(replay(args.output, args.cache, args.strategy), indent=2))
