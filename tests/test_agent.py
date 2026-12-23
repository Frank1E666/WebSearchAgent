"""执行策略：单次尝试的流程与容错，以及多次尝试的升级、并行、取消、择优和恢复。"""

import asyncio
import json

import pytest
from conftest import DOCS, PLAN, Crash, FakeBackend, FakeLLM, call, checks, reader, scout_all

from websearch_agent.agent import INSUFFICIENT, PARTIAL, VERIFIED, Agent, Config
from websearch_agent.attempt import EMPTY
from websearch_agent.cost import BudgetExceeded
from websearch_agent.evidence import EvidenceError
from websearch_agent.llm import LLMError, Reply, ToolCall

SEARCH = call("search", why="find the director", queries=["Ash Canal director"])
SEARCH2 = call("search", why="find the birthplace", queries=["Elin Ward born"])
FINISH = call("finish", answer="Bergen", explanation="E1 and E2", evidence=["E1", "E2"], confidence=90)
WRONG = call("finish", answer="Oslo", explanation="", evidence=["E1"], confidence=80)
NOTHING = checks("unknown", "unknown", (), ())
ONE = Config(max_attempts=1)


def base(**kw):
    return dict(plan=[PLAN], plan_check=[PLAN], scout=scout_all, read=reader, verify=[checks()]) | kw


def offered_only_finish(messages):
    return "Call finish now" in messages[-1]["content"]


def turns(messages):
    return sum(m["role"] == "assistant" for m in messages)


# ---- 单次尝试 ----
async def test_answers_with_verified_citations(tmp_path, backend):
    llm = FakeLLM(**base(main=[SEARCH, SEARCH2, FINISH]))
    r = await Agent(llm, backend).run("Where was the director of Ash Canal born?", tmp_path)
    assert (r.answer, r.status, r.stop, r.attempt) == ("Bergen", VERIFIED, "accepted", 1)
    assert (r.confidence, r.self_confidence, r.counts["attempts"]) == (96, 90, 1)
    assert {c["quote"] for c in r.citations} == {
        "Ash Canal was directed by Elin Ward in 1998.",
        "Elin Ward was born in Bergen in 1961.",
    }
    assert all(DOCS[c["doc"]][1][c["start"] : c["end"]] == c["quote"] for c in r.citations)
    names = [json.loads(x)["name"] for x in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert (
        names[0] == "start"
        and names[-1] == "finish"
        and {"plan", "tool", "llm", "verify", "retrieve", "fetch"} <= set(names)
    )


async def test_gap_is_returned_and_loop_continues(backend):
    """第一次提交缺一条证据，核验退回；补查后第二次通过。"""
    llm = FakeLLM(**base(main=[SEARCH, FINISH, SEARCH2, FINISH], verify=[checks(c2="unknown", e2=()), checks()]))
    r = await Agent(llm, backend, ONE).run("q")
    assert r.status == VERIFIED and r.counts["verify"] == 2
    told = llm.seen["main"][2]["messages"][-1]["content"]
    assert "C2 unknown" in told and "look up the birthplace" in told


async def test_second_submission_accepts_a_mostly_supported_answer(backend):
    five = {"target": "t", "constraints": [{"id": f"C{i}", "text": f"fact {i}"} for i in range(1, 6)]}
    partly = {
        "checks": [
            {"constraint": f"C{i}", "verdict": "supported" if i < 5 else "unknown", "evidence": ["E1"]}
            for i in range(1, 6)
        ]
    }
    llm = FakeLLM(**base(main=[SEARCH, FINISH, SEARCH2, FINISH], plan=[five], plan_check=[five], verify=[partly]))
    r = await Agent(llm, backend).run("q")
    assert (r.status, r.stop, r.counts["verify"]) == (PARTIAL, "accepted", 2)


async def test_contradicted_answer_is_never_accepted(backend):
    llm = FakeLLM(**base(main=[SEARCH, FINISH], verify=[checks(c2="contradicted", e2=("E1",))]))
    r = await Agent(llm, backend, ONE).run("q")
    assert (
        (r.status, r.stop) == (PARTIAL, "best_effort")
        and r.checks["C2"]["verdict"] == "contradicted"
        and r.confidence < 20
    )


async def test_verdict_without_quote_counts_as_unknown(backend):
    llm = FakeLLM(**base(main=[SEARCH, FINISH], verify=[checks(e2=("E99",))]))
    r = await Agent(llm, backend, ONE).run("q")
    assert r.checks["C2"]["verdict"] == "unknown" and r.status == PARTIAL


async def test_round_limit_forces_a_final_answer(backend):
    llm = FakeLLM(
        **base(
            main=lambda m: (
                FINISH if offered_only_finish(m) else call("search", queries=[f"Ash Canal {turns(m)} x{turns(m)}"])
            ),
            verify=[NOTHING],
        )
    )
    r = await Agent(llm, backend, Config(max_attempts=1, attempt_rounds=4, max_idle=9)).run("q")
    assert (r.stop, r.answer, r.rounds) == ("best_effort", "Bergen", 4)
    assert [t["function"]["name"] for t in llm.seen["main"][-1]["tools"]] == ["finish"]


async def test_bad_arguments_and_unknown_tools_go_back_to_the_model(backend):
    bad = Reply(
        tool_calls=[
            ToolCall("a", "search", '{"queries": "not a list"}'),
            ToolCall("b", "browse", "{}"),
            ToolCall("c", "read", "{broken json"),
        ]
    )
    llm = FakeLLM(**base(main=[bad, SEARCH, SEARCH2, FINISH]))
    r = await Agent(llm, backend).run("q")
    replies = [m["content"] for m in llm.seen["main"][1]["messages"] if m["role"] == "tool"]
    assert r.status == VERIFIED and r.counts["errors"] == 3
    assert (
        "invalid arguments for search" in replies[0]
        and "unknown tool browse" in replies[1]
        and "invalid arguments" in replies[2]
    )


async def test_every_tool_call_gets_exactly_one_result(backend):
    two = Reply(tool_calls=SEARCH.tool_calls + SEARCH2.tool_calls)
    llm = FakeLLM(**base(main=[two, FINISH]))
    await Agent(llm, backend).run("q")
    m = llm.seen["main"][1]["messages"]
    asked = [c["id"] for x in m if x["role"] == "assistant" for c in x["tool_calls"]]
    assert asked == [x["tool_call_id"] for x in m if x["role"] == "tool"]


async def test_broken_document_does_not_stop_the_task():
    backend = FakeBackend(dict(DOCS), broken={"noise": "blocked"})
    llm = FakeLLM(**base(main=[call("search", queries=["Ash Canal boats"]), SEARCH2, FINISH]))
    r = await Agent(llm, backend).run("q")
    assert r.status == VERIFIED
    assert any("could not be opened (blocked)" in m["content"] for m in llm.seen["main"][1]["messages"])


async def test_slow_document_hits_the_deadline_and_the_run_goes_on(backend):
    quick = backend.fetch

    async def fetch(doc):
        await asyncio.sleep(5 if doc == "noise" else 0)
        return await quick(doc)

    backend.fetch = fetch
    llm = FakeLLM(**base(main=[call("search", queries=["Ash Canal boats"]), SEARCH2, FINISH]))
    r = await Agent(llm, backend, Config(fetch_seconds=0.05)).run("q")
    assert r.status == VERIFIED and r.seconds < 2
    assert any("could not be opened (timeout)" in m["content"] for m in llm.seen["main"][1]["messages"])


async def test_search_outage_ends_with_an_honest_empty_result():
    backend = FakeBackend(dict(DOCS), broken={"search": "timeout"})
    llm = FakeLLM(**base(main=lambda m: call("finish", answer="None") if offered_only_finish(m) else SEARCH))
    r = await Agent(llm, backend, Config(attempt_rounds=3)).run("q")
    assert (r.status, r.answer, r.confidence, r.citations) == (INSUFFICIENT, "", 0, []) and r.counts["attempts"] == 3


async def test_refused_content_is_removed_and_the_run_goes_on(backend):
    """模型服务以内容审查为由拒绝请求时，移除最近的工具输出后继续。"""
    llm = FakeLLM(**base(main=[SEARCH, LLMError("content_filter"), SEARCH2, FINISH]))
    r = await Agent(llm, backend).run("q")
    assert r.answer == "Bergen"
    assert any(m["content"].startswith("[removed") for m in llm.seen["main"][2]["messages"])


async def test_model_outage_returns_a_result_instead_of_raising(backend):
    llm = FakeLLM(**base(main=[SEARCH, LLMError("server", "503")]))
    r = await Agent(llm, backend).run("q")
    assert (r.stop, r.status) == ("error", INSUFFICIENT)


async def test_cost_limit_returns_the_best_answer_so_far(backend):
    """费用触顶时不抛异常，也不再启动新的尝试，直接返回已有的最好答案。"""
    llm = FakeLLM(**base(main=[SEARCH, FINISH, BudgetExceeded("limit")], verify=[checks(c2="unknown", e2=())]))
    r = await Agent(llm, backend).run("q")
    assert (r.answer, r.status, r.stop, r.counts["attempts"]) == ("Bergen", PARTIAL, "best_effort", 1)


async def test_plan_failure_falls_back_to_the_question(backend):
    llm = FakeLLM(**base(main=[SEARCH, FINISH], plan=[Reply(content="not json")], verify=[Reply(content="oops")]))
    r = await Agent(llm, backend, ONE).run("Where was she born?")
    assert r.ledger["constraints"][0]["text"] == "Where was she born?" and r.status == PARTIAL


async def test_plain_text_reply_is_asked_to_call_a_tool(backend):
    llm = FakeLLM(**base(main=[Reply(content="Bergen, I think."), SEARCH, SEARCH2, FINISH]))
    r = await Agent(llm, backend).run("q")
    assert r.status == VERIFIED and "Call a tool" in llm.seen["main"][1]["messages"][-1]["content"]


async def test_folding_keeps_evidence_and_valid_message_order(backend):
    many = [call("search", why=f"step {i}", queries=[f"Ash Canal topic{i} angle{i}"]) for i in range(8)]
    llm = FakeLLM(**base(main=[SEARCH, SEARCH2, *many, FINISH]))
    r = await Agent(llm, backend, Config(context_limit=700, max_idle=20, max_attempts=1)).run("q")
    last = llm.seen["main"][-1]["messages"]
    assert r.status == VERIFIED and "directed by Elin Ward" in last[1]["content"] and "topic3" in last[1]["content"]
    assert [m["role"] for m in last[:3]] == ["system", "user", "assistant"] and turns(last) <= 3


async def test_repeating_the_same_action_never_spins(backend):
    """模型只会重复旧查询时，很快被要求提交，并且提交后没有新操作就结束。"""
    llm = FakeLLM(
        **base(main=lambda m: FINISH if offered_only_finish(m) else SEARCH, verify=[checks(c2="unknown", e2=())])
    )
    r = await Agent(llm, backend, ONE).run("q")
    assert r.answer == "Bergen" and r.status == PARTIAL and r.rounds <= 7 and len(backend.searched) == 1


@pytest.mark.parametrize(
    "text,empty",
    [
        ("None", True),
        ("No specific individual identified", True),
        ("No answer found", True),
        ("Unable to determine", True),
        ("没有找到符合条件的人", True),
        ("No Country for Old Men", False),
        ("Norway", False),
        ("Nonesuch Records", False),
        ("Unknown Pleasures", False),
    ],
)
def test_empty_answers_are_recognised(text, empty):
    """以 None、No、Unknown 开头的真实名称不能被当成空答案。"""
    assert bool(EMPTY.match(text)) == empty


# ---- 多次尝试 ----
def by_model(cheap, strong):
    """便宜模型和强模型各按自己的脚本回复，脚本是「第几轮 -> 回复」。"""

    def reply(llm):
        def inner(messages):
            script = strong if llm.model == "qwen3.8-flash" else cheap
            return script[min(turns(messages), len(script) - 1)]

        return inner

    return reply


async def test_failed_check_escalates_to_independent_attempts_with_the_strong_model(backend):
    llm = FakeLLM(**base())
    llm.script["main"] = by_model(
        [SEARCH, WRONG, call("search", queries=["Oslo harbour"]), WRONG], [SEARCH, SEARCH2, FINISH]
    )(llm)
    llm.script["verify"] = lambda m: checks() if "Proposed answer: Bergen" in m[0]["content"] else NOTHING
    r = await Agent(llm, backend).run("q")
    assert (r.answer, r.status, r.stop) == ("Bergen", VERIFIED, "accepted") and r.attempt > 1
    strong = [x for x in llm.seen["main"] if x["model"] == "qwen3.8-flash"]
    assert strong and all("Oslo" not in json.dumps(x["messages"]) for x in strong), "独立尝试看不到之前失败的候选"
    assert len(strong) > 3 and backend.searched.count("Elin Ward born") == 1, (
        "并行的尝试共用检索缓存，相同的词只真正搜索一次"
    )


async def test_first_accepted_attempt_cancels_the_others(backend):
    llm = FakeLLM(**base())
    state = {"strong": 0, "finished": 0}

    async def chat(messages, model, purpose="main", **kw):
        if purpose == "main" and model == "qwen3.8-flash" and turns(messages) == 0:
            state["strong"] += 1
            if state["strong"] > 1:  # 除第一个以外，其余并行尝试都很慢
                await asyncio.sleep(5)
                state["finished"] += 1
        return await FakeLLM.chat(llm, messages, model, purpose=purpose, **kw)

    llm.script["main"] = by_model([SEARCH, WRONG, WRONG], [SEARCH, SEARCH2, FINISH])(llm)
    llm.script["verify"] = lambda m: checks() if "Proposed answer: Bergen" in m[0]["content"] else NOTHING
    llm.chat = chat
    r = await Agent(llm, backend).run("q")
    assert (
        r.status == VERIFIED and r.counts["attempts"] == 3 and r.seconds < 3 and state == {"strong": 2, "finished": 0}
    )


async def test_one_contradiction_does_not_outweigh_broad_support(backend):
    """回归：曾经只要有一条被反驳就整体扣 1 分，支持率 0.78 的正确答案输给了支持率为 0 的答案。"""
    five = {"target": "t", "constraints": [{"id": f"C{i}", "text": f"fact {i}"} for i in range(1, 6)]}

    def verdict(messages):
        v = (
            ["supported"] * 4 + ["contradicted"]
            if "Proposed answer: Bergen" in messages[0]["content"]
            else ["unknown"] * 5
        )
        return {
            "checks": [
                {"constraint": f"C{i}", "verdict": x, "evidence": ["E1"], "reason": ""} for i, x in enumerate(v, 1)
            ]
        }

    llm = FakeLLM(**base(plan=[five], plan_check=[five], verify=verdict))
    llm.script["main"] = by_model([SEARCH, FINISH, FINISH], [SEARCH, WRONG, WRONG])(llm)
    r = await Agent(llm, backend, Config(max_attempts=2)).run("q")
    assert (r.answer, r.attempt, r.stop, r.status) == ("Bergen", 1, "best_effort", PARTIAL)


async def test_answer_found_independently_twice_wins_a_tie(backend):
    seen = []

    def main(messages):
        if turns(messages) == 0:
            seen.append(1)
            return call("search", queries=["Ash Canal director"], why=str(len(seen)))
        number = json.loads(messages[2]["tool_calls"][0]["function"]["arguments"])["why"]
        return FINISH if number in "13" else WRONG

    llm = FakeLLM(**base(main=main, verify=[checks(c2="unknown", e2=())]))
    r = await Agent(llm, backend, Config(max_attempts=3)).run("q")
    assert r.answer == "Bergen" and r.counts["attempts"] == 3


# ---- 中断与恢复 ----
async def test_interrupted_run_continues_from_the_last_round(tmp_path, backend):
    """第三次模型请求时进程被杀。从检查点继续，不重复规划和已做过的搜索，证据编号不变。"""
    first = FakeLLM(**base(main=[SEARCH, SEARCH2, Crash()]))
    with pytest.raises(Crash):
        await Agent(first, backend).run("Where was the director of Ash Canal born?", tmp_path)
    searched = list(backend.searched)
    second = FakeLLM(main=[FINISH], verify=[checks()])
    r = await Agent(second, backend).resume(tmp_path)
    assert (r.answer, r.status, r.rounds) == ("Bergen", VERIFIED, 3) and backend.searched == searched
    assert (
        {c["id"] for c in r.citations} == {"E1", "E2"}
        and r.usage["calls"]["plan"] == 1
        and r.usage["calls"]["main"] == 3
    )
    assert first.seen["main"][2]["messages"] == second.seen["main"][0]["messages"], "恢复后模型看到的内容与中断前一致"


async def test_resume_continues_every_parallel_attempt(tmp_path, backend):
    """并行阶段中断：已否决的第一次尝试不重跑，其余尝试各自从断点继续。"""
    first = FakeLLM(**base(verify=[NOTHING]))

    def crash(messages):
        if first.model == "qwen3.8-flash" and turns(messages) == 1:
            raise Crash()
        return SEARCH if turns(messages) == 0 else WRONG

    first.script["main"] = crash
    with pytest.raises(Crash):
        await Agent(first, backend, Config(max_attempts=2)).run("q", tmp_path)
    second = FakeLLM(
        main=lambda m: SEARCH2 if turns(m) == 1 else FINISH, verify=[checks()], scout=scout_all, read=reader
    )
    r = await Agent(second, backend, Config(max_attempts=2)).resume(tmp_path)
    assert (r.answer, r.status, r.attempt) == ("Bergen", VERIFIED, 2) and {x["model"] for x in second.seen["main"]} == {
        "qwen3.8-flash"
    }


async def test_tampered_snapshot_is_refused_after_resume(tmp_path, backend):
    with pytest.raises(Crash):
        await Agent(FakeLLM(**base(main=[SEARCH, SEARCH2, Crash()])), backend).run("q", tmp_path)
    for path in (tmp_path / "snapshots").glob("*.txt"):
        path.write_text(path.read_text().replace("Bergen", "Oslo"))
    with pytest.raises(EvidenceError):
        await Agent(FakeLLM(main=[FINISH], verify=[checks()]), backend).resume(tmp_path)
