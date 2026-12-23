"""证据库、账本、规划、上下文、检索去重和计费的单元测试。"""

import hashlib

import pytest
from conftest import DOCS, PLAN, FakeBackend, FakeLLM, reader, scout_all

from websearch_agent.context import Context, Turn
from websearch_agent.cost import BudgetExceeded, CostLedger, Usage, price
from websearch_agent.evidence import Document, EvidenceError, EvidenceStore, focus, locate, segments
from websearch_agent.ledger import Constraint, Ledger
from websearch_agent.llm import LLMError, classify, parse_json
from websearch_agent.planner import build, plan
from websearch_agent.reader import select
from websearch_agent.tools import SearchArgs, Toolbox, parse, schema

TEXT = "Intro line.\nShe said “hello  world” – in 1998.\nEnd of page."


@pytest.mark.parametrize(
    "quote,found",
    [
        ("in 1998.\nEnd of page", "in 1998.\nEnd of page"),
        ('She said "hello world" - in 1998.', "She said “hello  world” – in 1998."),
        ("SHE SAID “HELLO WORLD”", "She said “hello  world"),
        ("She said goodbye in 1998", None),
        ("She said ... in 1998", None),
        ("short", None),
    ],
)
def test_locate_accepts_only_text_that_is_really_there(quote, found):
    span = locate(TEXT, quote)
    assert (TEXT[span[0] : span[1]] if span else None) == found


def test_quotes_survive_markup_and_ellipsis_but_stay_verbatim():
    text = "In 2007 [Mira Solberg](https://x.org/n) won the **Harbour Prize** for poetry.\nShe was born in Tromsund in 1966."
    a, b = locate(text, "Mira Solberg](https://x.org/n) won the Harbour Prize for poetry")
    assert text[a:b] == "Mira Solberg](https://x.org/n) won the **Harbour Prize** for poetry"
    assert locate(text, "Mira Solberg lost the Harbour Prize") is None
    parts = segments("won the **Harbour Prize** for poetry... She was born in Tromsund ... x")
    assert parts == ["won the **Harbour Prize** for poetry", "She was born in Tromsund"] and all(
        locate(text, p) for p in parts
    )
    assert segments("no ellipsis here") == ["no ellipsis here"]


def test_citation_is_cut_from_an_unchanged_snapshot(tmp_path):
    store = EvidenceStore(tmp_path)
    sha = store.snapshot(Document("d", "https://x.org", "T", TEXT))
    e = store.add("d", "in 1998.\nEnd of page")
    assert (
        e.id == "E1"
        and store.cite("E1")["quote"] == "in 1998.\nEnd of page"
        and sha == hashlib.sha256(TEXT.encode()).hexdigest()
    )
    assert store.add("d", "End of page").id == "E1", "已有引文包含的片段沿用原编号"
    with pytest.raises(EvidenceError):
        store.cite("E9")
    (tmp_path / "snapshots" / f"{sha}.txt").write_text(TEXT.replace("1998", "1999"))
    with pytest.raises(EvidenceError):
        store.cite("E1")


def test_ledger_groups_names_and_tracks_open_conditions():
    g = Ledger("t", [Constraint("C1", "a"), Constraint("C2", "b", ["C1"])])
    assert g.add("C1", "Elin Ward", "supports", "E1") and not g.add("C1", "Elin Ward", "supports", "E1")
    g.add("C1", "Ward", "supports", "E2")
    g.add("C2", "Bergen", "contradicts", "E3")
    g.add("C7", "x", "related", "E4")
    view = g.render()
    assert g.open() == ["C2"] and "+ Elin Ward (E1, E2)" in view and "x Bergen (E3)" in view and "[after C1]" in view


def test_plan_structure_is_normalised():
    g = build(
        {
            "target": "t",
            "constraints": [
                {"id": "a", "text": "one", "depends_on": ["b", "zz", "a"]},
                {"id": "b", "text": "two", "depends_on": ["a"]},
                {"text": ""},
                "bad",
            ],
        }
    )
    assert g.ids == ["C1", "C2"] and all(d in g.ids for c in g.constraints for d in c.depends_on)
    order, left = [], {c.id: set(c.depends_on) for c in g.constraints}
    while left:
        ready = [k for k, v in left.items() if v <= set(order)]
        assert ready, "依赖不能成环"
        order += ready
        [left.pop(k) for k in ready]
    assert build({"constraints": []}) is None and build([1]) is None


async def test_invalid_check_keeps_the_draft():
    g, info = await plan(FakeLLM(plan=[PLAN], plan_check=[{"constraints": "?"}]), "q", "m", check_model="n")
    assert len(g.constraints) == 2 and not info["checked"]
    g, info = await plan(FakeLLM(plan=[PLAN], plan_check=[LLMError("timeout")]), "q", "m", check_model="n")
    assert len(g.constraints) == 2 and info["check_error"] == "timeout"


def test_context_grows_by_appending_and_folds_whole_turns():
    c = Context("s", "task", limit=60, keep=1)
    first = c.messages()
    c.turns.append(
        Turn({"role": "assistant", "content": "a" * 200}, [{"role": "tool", "tool_call_id": "1", "content": "b" * 200}])
    )
    assert c.messages()[:2] == first and not c.full(), "最近几轮不折叠"
    c.turns.append(Turn({"role": "assistant", "content": "c"}, [{"role": "tool", "tool_call_id": "2", "content": "d"}]))
    assert c.full() and c.fold("STATE") == 1
    assert "STATE" in c.messages()[1]["content"] and [m["role"] for m in c.messages()] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]


def test_focus_and_select_find_the_relevant_part_of_long_text():
    text = "filler words here. " * 300 + "The Bergen lighthouse opened in 1911. " + "more filler text. " * 300
    assert "Bergen lighthouse" in focus(text, "Bergen lighthouse 1911", 300) and len(focus(text, "Bergen", 300)) < 330
    long = (
        "\n".join("paragraph about nothing in particular " * 8 for _ in range(200))
        + "\nThe Bergen lighthouse opened in 1911.\n"
    )
    part, share = select(long, "Bergen lighthouse", 6000)
    assert "Bergen lighthouse" in part and len(part) < 6500 and 0 < share < 0.2
    assert select("short", "x", 100) == ("short", 1.0)


async def test_repeated_queries_are_not_run_again():
    backend = FakeBackend(dict(DOCS))
    box = Toolbox(
        backend, FakeLLM(scout=scout_all, read=reader), "m", EvidenceStore(), Ledger("t", [Constraint("C1", "a")]), "q"
    )
    await box.search(SearchArgs(queries=["Ash Canal director"]))
    out = await box.search(SearchArgs(queries=["director of the Ash Canal", "Elin Ward born"]))
    assert (
        backend.searched == ["Ash Canal director", "Elin Ward born"]
        and "was not run" in out
        and box.counts["repeated"] == 1
    )


async def test_screening_failure_falls_back_to_top_results():
    box = Toolbox(
        FakeBackend(dict(DOCS)),
        FakeLLM(scout=[LLMError("server")], read=reader),
        "m",
        EvidenceStore(),
        Ledger("t", [Constraint("C1", "a")]),
        "q",
        auto_read=1,
    )
    out = await box.search(SearchArgs(queries=["Ash Canal"]))
    assert "screening failed" in out and box.counts["read"] == 1


async def test_invented_quotes_are_dropped():
    fake = FakeLLM(
        scout=scout_all,
        read=[
            {
                "evidence": [
                    {
                        "quote": "Ash Canal won an award in 2001.",
                        "constraint": "C1",
                        "about": "x",
                        "verdict": "supports",
                    }
                ]
            }
        ],
    )
    box = Toolbox(FakeBackend(dict(DOCS)), fake, "m", EvidenceStore(), Ledger("t", [Constraint("C1", "a")]), "q")
    out = await box.search(SearchArgs(queries=["Ash Canal"]))
    assert not box.store.items and box.counts["quotes_dropped"] >= 1 and "no usable evidence" in out


def test_tool_schema_and_argument_errors():
    s = schema("search")["function"]
    assert s["parameters"]["required"] == ["queries"] and "title" not in s["parameters"]["properties"]["queries"]
    with pytest.raises(ValueError, match="invalid arguments for read"):
        parse("read", '{"docs": []}')


def test_price_tiers_cache_discount_and_limit(tmp_path):
    assert price("qwen3.7-flash", Usage(32_000, 1000)) == pytest.approx(0.0064 + 0.0008)
    assert price("qwen3.7-flash", Usage(32_001, 0)) == pytest.approx(32_001 * 0.6 / 1e6)
    assert price("qwen3.7-flash", Usage(10_000, 0, 10_000)) == pytest.approx(0.0004)
    with pytest.raises(KeyError):
        price("unknown-model", Usage(1, 1))
    a, b = CostLedger(tmp_path / "c.jsonl", 0.02), CostLedger(tmp_path / "c.jsonl", 0.02)
    a.add("qwen3.7-flash", Usage(32_000, 5000))
    b.check()
    b.add("qwen3.7-flash", Usage(32_000, 5000))
    with pytest.raises(BudgetExceeded):
        a.check()


def test_error_classes_and_json_extraction():
    assert [
        classify(s, b) for s, b in ((429, ""), (503, ""), (401, ""), (400, "DataInspectionFailed"), (400, "bad"))
    ] == ["rate_limit", "server", "auth", "content_filter", "bad_request"]
    assert (
        parse_json('```json\n{"a": 1}\n```') == {"a": 1}
        and parse_json("x [1, 2] y") == [1, 2]
        and parse_json("{broken") is None
    )


def test_calibrated_confidence_rises_with_support():
    from websearch_agent.verifier import calibrated

    values = [calibrated(x / 20) for x in range(-5, 25)]
    assert values == sorted(values) and values[0] == 0.02 and values[-1] == 0.96 and calibrated(0.5) == 0.57


def test_answer_spelling_follows_the_quote_only_when_nearly_identical():
    from websearch_agent.verifier import Verdict, as_quoted

    store = EvidenceStore()
    store.snapshot(Document("d", "u", "t", "NORD VESTA Group reported results. The bridge opened in 1911, not 1912."))
    a, b = store.add("d", "NORD VESTA Group reported results."), store.add("d", "The bridge opened in 1911, not 1912.")
    fix = lambda answer, quoted: as_quoted(answer, Verdict(quoted=quoted), store, [a.id, b.id])  # noqa: E731
    assert fix("NORD VETSA Group", "NORD VESTA Group") == "NORD VESTA Group"
    assert fix("NORD VETSA Group", "NORD VESTAIR Group") == "NORD VETSA Group", "引文里没有这种写法"
    assert fix("Oslo", "NORD VESTA Group") == "Oslo", "差别太大说明是另一个答案"
    assert fix("opened in 1912", "opened in 1911") == "opened in 1912", "数字不同绝不改写"
    assert fix("Bergen", "") == "Bergen"


async def test_queries_of_one_round_run_in_parallel_with_stable_numbering():
    """先返回的查询不能抢先分配编号，否则同样的输入会得到不同的结果。"""
    import asyncio
    import time

    class Slow(FakeBackend):
        async def search(self, query, limit):
            await asyncio.sleep(0.2 if "Canal" in query else 0.05)
            return await super().search(query, limit)

    fake = FakeLLM(scout=[{"picks": []}])
    box = Toolbox(Slow(dict(DOCS)), fake, "m", EvidenceStore(), Ledger("t", [Constraint("C1", "a")]), "q")
    start = time.monotonic()
    out = await box.search(
        SearchArgs(queries=["Ash Canal director", "Elin Ward economics", "the director of Ash Canal"])
    )
    assert time.monotonic() - start < 0.3 and box.docs["D1"][0] == "film" and box.counts["repeated"] == 1
    assert out.index("Ash Canal director") < out.index("Elin Ward economics") < out.index("was not run")


def test_spoiled_runs_are_never_counted(tmp_path):
    """回归：账户欠费时近百道题在几秒内带着空答案「完成」，差点被当成正常结果计分。"""
    import json

    from evals.run import spoiled

    trace = tmp_path / "trace.jsonl"
    for kind, detail, bad in (
        ("budget", "x", True),
        ("bad_request", '{"code":"Arrearage"}', True),
        ("timeout", "", False),
    ):
        trace.write_text(
            json.dumps({"name": "start"}) + "\n" + json.dumps({"name": "error", "kind": kind, "detail": detail})
        )
        assert bool(spoiled(trace)) == bad
    assert not spoiled(tmp_path / "missing.jsonl")


def test_env_template_works_when_optional_values_stay_empty(monkeypatch):
    """回归：行尾注释会被 docker --env-file 当成值，留空的 LLM_BASE_URL 曾盖掉默认地址。"""
    from pathlib import Path

    from websearch_agent.cli import make_llm
    from websearch_agent.llm import BASE_URL

    lines = (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8").splitlines()
    for key, _, value in (line.partition("=") for line in lines if line and not line.startswith("#")):
        assert value == "", f"{key} 后面不能写注释"
        monkeypatch.setenv(key, value)
    llm = make_llm()
    assert str(llm._http.base_url).rstrip("/") == BASE_URL.rstrip("/") and llm.ledger.limit is None


def test_report_numbers_can_be_recomputed_from_published_results():
    """报告和 README 里的主要数字必须能从公开的逐题结果重新算出来。"""
    from pathlib import Path

    from evals.testset import compare, published

    a, b = published()
    text, root = compare(a, b, list(a)), Path(__file__).parent.parent
    report, readme = (root / "docs" / "评测报告.md").read_text("utf-8"), (root / "README.md").read_text("utf-8")
    for number in ("75.2%（94/125）", "51.2%（64/125）", "77.1%（108/140）"):
        assert number in text and number.replace("%（", "%**（") in report or number in report
    assert "75.2%" in readme and "51.2%" in readme and "全部约束有证据：98.0%（50/51）" in text
