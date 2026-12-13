"""Small deterministic two-goal control. No archived model text, provider or measured cost."""
import argparse
from pathlib import Path
import json
import os
import sys
from unittest.mock import patch


def control(root, strategy):
    from research.agent import Researcher
    from research.audit import verify
    from research.policy import ResearchModel
    from research.retrieval import Index
    from research.sources import Document
    from run_context import RunContext
    from test_research_execution import SDK, finding, note

    docs = ["Atlas is blue.", "Orion uses a queue.", "Atlas is blue, according to the journal.",
            "Orion stores the queue on disk."]
    index = Index([Document(str(i), f"Doc {i}", f"https://example.org/{i}", text)
                   for i, text in enumerate(docs)])
    goals = [{"goal": "Atlas color?", "query": "Atlas"}, {"goal": "Orion storage?", "query": "Orion"}]

    def respond(payload):
        if "evidence" in payload:
            return finding(payload)
        if payload["goal"] == "Atlas color?" or "disk" in payload["segments"]["1"]:
            return note("enough")
        return note("more", "Orion disk")

    sdk = SDK({"tasks": goals}, *([respond] * 5))
    ctx = RunContext(root=root/strategy, max_calls=6, max_tokens_estimate=64_000, timeout_seconds=180)
    agent = Researcher(index, strategy=strategy, reads=4, model=ResearchModel(sdk))
    with patch.dict(os.environ, {"DASHSCOPE_API_KEY": ""}):
        agent.run("Atlas color? Orion storage?", ctx)
    result = verify(ctx.directory).report
    return {"order": [e["task"] for e in result["events"] if e["action"] == "read"],
            "scripted_calls": len(sdk.requests), "status": result["status"], "stop": result["stop"]}


if __name__ == "__main__":
    def offline(event, args):
        if event.startswith("socket."):
            raise RuntimeError("This control is offline")
    sys.addaudithook(offline)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    sys.path[:0] = [str(args.project.resolve()), str(args.project.resolve()/"tests")]
    args.output.mkdir(exist_ok=False, parents=True)
    receipt = {"kind": "scripted_schedule_only", "provider_calls": 0,
               **{s: control(args.output, s) for s in ["plan", "adaptive"]}}
    content = json.dumps(receipt, indent=2)
    (args.output/"receipt.json").write_bytes((content+"\n").encode())
    print(content)
