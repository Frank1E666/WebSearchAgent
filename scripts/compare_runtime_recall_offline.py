"""Compare archived code with current normal execution using scripted services.

This is a software-behavior comparison, not a model-quality, latency or bill
benchmark. The original source is loaded from the verified local ZIP; no .env
is loaded, no provider is called, and no previous experiment is overwritten.
"""
import argparse
import asyncio
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from offline_test_support import blocked_network


def load_archived(archive, filename, name):
    module = ModuleType(name)
    module.__file__ = str(ROOT / filename)
    sys.modules[name] = module
    source = archive.read(filename)
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def tool_call(name, arguments):
    return "<tool_call>" + json.dumps({"name": name, "arguments": arguments}) + "</tool_call>"


def response(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, reasoning_content=None))],
        usage=SimpleNamespace(prompt_tokens=8, completion_tokens=2, total_tokens=10),
    )


async def timeout_case(app_module, managed, directory):
    """The endpoint is real; only the external worker workload is scripted."""
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    calls = []
    reason = []
    from run_context import RunStopped, bind_run

    def worker(req, run_context=None):
        def issued():
            calls.append("in_flight")
            entered.set()
            if not release.wait(3):
                raise AssertionError("timeout comparison did not release worker")
            return "returned_after_timeout"
        try:
            if managed:
                with bind_run(run_context):
                    run_context.external_call("fetch", issued)
                    run_context.external_call("main", lambda: calls.append("after_http_timeout"))
            else:
                issued()
                calls.append("after_http_timeout")
        except RunStopped as stopped:
            reason.append(stopped.reason)
        finally:
            done.set()
        return {"answer": "fixture"}

    with patch.dict(os.environ, {"RUN_ARTIFACT_DIR": str(directory)}), \
            patch.object(app_module, "_run_once", side_effect=worker), \
            patch.object(app_module, "REQUEST_TIMEOUT_SECONDS", 0.05):
        try:
            await app_module.query(app_module.InvokeRequest(question="fixture"), SimpleNamespace(headers={}))
            raise AssertionError("Expected HTTP timeout")
        except app_module.HTTPException as error:
            assert error.status_code == 504
            assert entered.is_set() and not done.is_set()
        finally:
            release.set()
        assert await asyncio.to_thread(done.wait, 3)
    return {"http_status": 504, "worker_in_flight_at_http_timeout": True,
            "new_calls_after_http_timeout": calls.count("after_http_timeout"),
            "external_events": calls, "worker_stop_reason": reason}


class ScriptedServices:
    """Replies depend on model role and current visible messages, not disk evidence."""
    def __init__(self, recall_scenario=False, supports_recall=False, first_main_error=False):
        self.events = []
        self.inputs = []
        self.main_round = 0
        self.recall_scenario = recall_scenario
        self.supports_recall = supports_recall
        self.first_main_error = first_main_error
        self.fact = "The fixture recovery code is 7391."
        self.source = ("Background paragraph without the recovery code. " * 78 + self.fact
                       if recall_scenario else "The fixture has seven parts.")

    def sdk(self, **kwargs):
        model, messages = kwargs["model"], kwargs["messages"]
        self.events.append({"kind": "llm", "model": model})
        if model == "offline-main":
            if self.first_main_error:
                self.first_main_error = False
                import httpx
                from openai import APITimeoutError
                raise APITimeoutError(request=httpx.Request("POST", "https://example.invalid/offline"))
            self.main_round += 1
            self.inputs.append(deepcopy(messages))
            if self.main_round == 1:
                text = tool_call("visit", {"url": "https://example.invalid/source", "goal": "Find the fixture fact"})
            elif self.main_round <= (6 if self.recall_scenario else 3):
                text = tool_call("search", {"query": ["Synthetic supplementary query"]})
            elif not self.recall_scenario:
                text = "<verify>Scripted result.</verify><answer>seven</answer>"
            else:
                visible = "\n".join(m["content"] for m in messages)
                if self.fact in visible:
                    text = "<verify>Exact quote is visible.</verify><answer>7391</answer>"
                elif not self.supports_recall:
                    text = "<verify>Original evidence no longer visible.</verify><answer>unknown</answer>"
                elif self.main_round == 7:
                    text = tool_call("recall", {})
                else:
                    raw = messages[-1]["content"].split("<tool_response>\n", 1)[1].split("\n</tool_response>", 1)[0]
                    # A later summary reminder may follow the JSON response.
                    payload, _ = json.JSONDecoder().raw_decode(raw)
                    if "evidence_id" in payload:
                        assert payload["next_offset"] is not None
                        arguments = {"evidence_id": payload["evidence_id"], "offset": payload["next_offset"], "limit": 1200}
                    else:
                        arguments = {"evidence_id": payload["evidence"][0]["evidence_id"], "limit": 1200}
                    text = tool_call("recall", arguments)
            return response(text)
        if model in {"offline-planner", "offline-checker"}:
            return response(json.dumps([{"step": 1, "task": "Read fixture."}, {"step": 2, "task": "Check sources."}]))
        if model == "offline-scratchpad":
            # Deliberately lossy summary: Recall must work even if a fact is omitted.
            return response("The source was read; auxiliary searches are inconclusive. Recheck original evidence if needed.")
        if model == "offline-reader":
            supplied = json.loads(messages[1]["content"])["webpage_content"]
            return response(json.dumps({"evidence": [{"quote": supplied}], "summary": "A source quote was retained."}))
        raise AssertionError(f"Unexpected model: {model}")

    def fetch(self, *args, **kwargs):
        self.events.append({"kind": "fetch"})
        return SimpleNamespace(status_code=200, text=self.source)

    def search(self, *args, **kwargs):
        self.events.append({"kind": "search"})
        return SimpleNamespace(status_code=200, json=lambda: {"organic": [
            {"title": "Supplementary fixture", "link": "https://example.invalid/other", "snippet": "No additional fact."}
        ]})


def agent_case(modules, directory, *, managed, cap=80, recall=False, retry=False):
    agent_module, visit_module, search_module, prompt_module = modules
    from run_context import RunContext
    from tool_recall import Recall
    service = ScriptedServices(recall_scenario=recall, supports_recall=managed, first_main_error=retry)
    agent = object.__new__(agent_module.MultiTurnReactAgent)
    agent.tool_protocol = "legacy"  # Archived XML protocol fixtures.
    agent.system_message = "Offline integration test: use search and visit" + (" and recall." if managed else ".")
    agent.llm_generate_cfg = {"temperature": 0, "top_p": 1}
    agent.function_map = {"search": search_module.Search(), "visit": visit_module.Visit()}
    if managed:
        agent.function_map["recall"] = Recall()
    client = MagicMock()
    client.__enter__.return_value = client
    client.chat.completions.create.side_effect = service.sdk
    session = MagicMock()
    session.post.side_effect = service.search
    session.__enter__.return_value = session
    env = {"DASHSCOPE_API_KEY": "offline-test-key", "DASHSCOPE_SUMMARY_MODEL": "offline-reader",
           "DECOMPOSER_MODEL": "offline-planner", "CHECKER_MODEL": "offline-checker",
           "SCRATCHPAD_MODEL": "offline-scratchpad", "ENABLE_THINKING": "false",
           "VISIT_ARTIFACT_DIR": str(directory / "visits"), "RUN_ARTIFACT_DIR": str(directory / "runs"),
           "RUN_MAX_CALLS": str(cap), "RUN_MAX_TOKENS_ESTIMATE": "2000000",
           "VISIT_MAX_OUTPUT_TOKENS": "6000"}
    env["VISIT_MAX_TOTAL_INPUT_UNITS" if managed else "VISIT_MAX_TOTAL_TOKENS"] = "100000"
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.dict(sys.modules, {"prompt": prompt_module}))
        stack.enter_context(patch.object(agent_module, "OpenAI", return_value=client))
        stack.enter_context(patch.object(visit_module, "OpenAI", return_value=client))
        stack.enter_context(patch.object(visit_module.requests, "get", side_effect=service.fetch))
        stack.enter_context(patch.object(search_module.requests, "Session", return_value=session))
        stack.enter_context(patch.object(search_module, "GOOGLE_SEARCH_KEY", "offline-test-key"))
        stack.enter_context(patch.object(agent, "count_tokens", return_value=1))
        if managed:
            # Historical workload isolates runtime budgets and Recall with plain
            # answer fixtures. Final provenance has its own retained-reply tests.
            stack.enter_context(patch.object(agent, "_validate_final_answer", return_value={
                "passed": True, "policy": "historical_control_flow_fixture_only"}))
        context = RunContext(root=directory / "runs", max_calls=cap, max_tokens_estimate=2000000) if managed else None
        kwargs = {"run_context": context} if managed else {}
        result = agent._run({"item": {"question": "Find the fixture fact.", "answer": ""}, "rollout_id": 1},
                            "offline-main", "Question: ", **kwargs)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model_inputs.json").write_text(json.dumps(service.inputs, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {"external_calls": len(service.events), "external_events": service.events,
              "termination": result["termination"], "prediction": result["prediction"],
              "main_model_calls": service.main_round}
    if recall:
        report["fact_visible_after_compaction_before_recall"] = service.fact in json.dumps(service.inputs[6], ensure_ascii=False)
        report["fact_visible_in_final_main_input"] = service.fact in json.dumps(service.inputs[-1], ensure_ascii=False)
    if managed:
        report["runtime"] = context.summary()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/runtime-recall-20261206/comparison")
    parser.add_argument("--baseline", type=Path, default=ROOT.parent / "backup/runtime-recall-pre-20261206/WebSearchAgent_before.zip")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    log = (args.output / "execution.log").open("x", encoding="utf-8")
    # Windows builds an event-loop wakeup socketpair locally. Create it before
    # blocking socket connections; all project imports and workload stay guarded.
    with log, asyncio.Runner() as runner, blocked_network(), redirect_stdout(log), redirect_stderr(log), patch("dotenv.load_dotenv", return_value=False), ZipFile(args.baseline) as archive:
        old = {name: load_archived(archive, name + ".py", "runtime_comparison_legacy_" + name)
               for name in ("page_reader", "tool_visit", "tool_search", "react_agent", "prompt", "app")}
        for name in ("PageReader", "ReadConfig", "ExtractionError"):
            setattr(old["tool_visit"], name, getattr(old["page_reader"], name))
        current = {name: importlib.import_module(name) for name in ("tool_visit", "tool_search", "react_agent", "prompt", "app")}
        old_modules = tuple(old[k] for k in ("react_agent", "tool_visit", "tool_search", "prompt"))
        new_modules = tuple(current[k] for k in ("react_agent", "tool_visit", "tool_search", "prompt"))
        source_paths = sorted(ROOT.glob("*.py")) + [Path(__file__).resolve()]
        report = {"schema_version": 2, "kind": "offline_scripted_runtime_comparison", "network_blocked": True, "real_model_calls": 0,
                  "baseline_zip_sha256": hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
                  "source_sha256": {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                                    for path in source_paths},
                  "timeout": {"legacy": runner.run(timeout_case(old["app"], False, args.output / "timeout-legacy")),
                              "candidate": runner.run(timeout_case(current["app"], True, args.output / "timeout-candidate"))},
                  "budget": {}, "recall": {}}
        for label, managed, modules, cap, retry in (
            ("legacy_cap4", False, old_modules, 4, False),
            ("candidate_cap4", True, new_modules, 4, False),
            ("candidate_full", True, new_modules, 80, False),
            ("candidate_retry", True, new_modules, 80, True),
        ):
            report["budget"][label] = agent_case(modules, args.output / label, managed=managed, cap=cap, retry=retry)
        for label, managed, modules in (("legacy", False, old_modules), ("candidate", True, new_modules)):
            report["recall"][label] = agent_case(modules, args.output / ("recall-" + label), managed=managed, recall=True)
        report["checks"] = {
            "old_timeout_reproduced": report["timeout"]["legacy"]["new_calls_after_http_timeout"] == 1,
            "new_timeout_blocks_next_request": report["timeout"]["candidate"]["new_calls_after_http_timeout"] == 0,
            "old_has_no_shared_request_cap": report["budget"]["legacy_cap4"]["external_calls"] > 4,
            "new_obeys_shared_request_cap": report["budget"]["candidate_cap4"]["external_calls"] <= 4,
            "roomy_run_finishes": report["budget"]["candidate_full"]["prediction"] == "seven",
            "every_external_call_has_one_ledger_entry": all(
                case["external_calls"] == case["runtime"]["call_count"]
                for name, case in report["budget"].items() if name.startswith("candidate")),
            "all_seven_external_purposes_are_accounted": {
                call["purpose"] for call in report["budget"]["candidate_full"]["runtime"]["calls"]
            } == {"planner", "checker", "main", "fetch", "visit", "search", "scratchpad"},
            "retry_is_an_extra_external_call": report["budget"]["candidate_retry"]["external_calls"] == report["budget"]["candidate_full"]["external_calls"] + 1,
            "unknown_retry_keeps_reservation": any(
                call["status"] == "usage_unknown" and call["accounted_tokens"] == call["reserved_estimate"] > 0
                for call in report["budget"]["candidate_retry"]["runtime"]["calls"]),
            "both_start_recall_without_fact_in_context": all(
                not case["fact_visible_after_compaction_before_recall"] for case in report["recall"].values()),
            "fact_lost_from_old_visible_context": not report["recall"]["legacy"]["fact_visible_in_final_main_input"],
            "new_recovers_original_quote": report["recall"]["candidate"]["fact_visible_in_final_main_input"],
            "recall_does_not_refetch_webpage": sum(
                event["kind"] == "fetch" for event in report["recall"]["candidate"]["external_events"]) == 1,
        }
        report["limits"] = ["Synthetic pages and deterministic service replies; no real-model quality claim.",
                            "This historical control-flow workload explicitly stubs final-answer validation to keep its original plain-text answers. It verifies budget/timeout/Recall only; the action regression suite separately exercises the real final-answer guard.",
                            "Candidate reader budgets now use input-only units, while archived code retains its original mixed estimate. Reader budget values are not directly comparable with earlier reports; this workload checks request counts and Recall behavior, not token efficiency.",
                            "Timeout workload models an in-flight request, not provider-side cancellation or refunds.",
                            "Fake provider usage is 10 tokens per successful model reply; not a monetary benchmark.",
                            "Lossy summary is intentional fault injection; not a measured model summarization rate."]
    (args.output / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Offline runtime / Recall comparison", "",
             "Actual archived and current execution code; scripted external services. No model-quality or billing claim.", "",
             "| Workload | Archived baseline | Candidate |", "| --- | --- | --- |",
             f"| New external calls after HTTP 504 | {report['timeout']['legacy']['new_calls_after_http_timeout']} | {report['timeout']['candidate']['new_calls_after_http_timeout']} |",
             f"| Shared request cap = 4 | {report['budget']['legacy_cap4']['external_calls']} actual external calls | {report['budget']['candidate_cap4']['external_calls']} calls, stopped |",
             f"| Quote visible after history compaction, before Recall | {report['recall']['legacy']['fact_visible_after_compaction_before_recall']} | {report['recall']['candidate']['fact_visible_after_compaction_before_recall']} |",
             f"| Quote visible in final model input | {report['recall']['legacy']['fact_visible_in_final_main_input']} | {report['recall']['candidate']['fact_visible_in_final_main_input']} |",
             f"| Recall scenario total external calls | {report['recall']['legacy']['external_calls']} | {report['recall']['candidate']['external_calls']} |", "",
             "All main, planner, checker, scratchpad, reader, fetch and search calls share the candidate ledger.",
             f"The roomy workload takes {report['budget']['candidate_full']['external_calls']} external calls; injecting one main-model timeout takes {report['budget']['candidate_retry']['external_calls']} and retains the unknown request's reservation.",
             "Recall uses local evidence, but asking the model to select and read it still costs extra model turns. No overall cost reduction is demonstrated.", "",
             "## Checks", ""]
    lines.extend(f"- {name}: {value}" for name, value in report["checks"].items())
    lines += ["", "## Limits", ""] + ["- " + item for item in report["limits"]]
    (args.output / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "checks": report["checks"]}, ensure_ascii=True))
    assert all(report["checks"].values()), "One or more comparison checks failed; inspect the saved evidence."


if __name__ == "__main__":
    main()
