"""判分：沿用 BrowseComp-Plus 官方判分提示词，由独立的裁判模型给出 yes 或 no。

python -m evals.judge <运行名> [...]。结果存进每题目录的 judge.json，答案没变就不重复判。
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import re
import sys
import warnings
from pathlib import Path

from evals.data import ROOT, questions
from evals.run import LIMIT, RUNS
from websearch_agent.cost import CostLedger
from websearch_agent.llm import LLM

JUDGE = "qwen3.5-plus"


def template() -> str:
    """直接读取官方脚本里的提示词，保证口径一致。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)  # 官方脚本里有一处转义写法会触发警告
        tree = ast.parse((ROOT / "official" / "evaluate_run.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "GRADER_TEMPLATE":
            return ast.literal_eval(node.value.func.value)
    raise RuntimeError("官方脚本里没有找到 GRADER_TEMPLATE")


def response(r: dict) -> str:
    return f"Explanation: {r['explanation']}\nExact Answer: {r['answer'] or 'None'}\nConfidence: {r['confidence']}%"


async def judge(names: list[str], model: str = JUDGE, file: str = "judge.json", jobs: int = 12) -> None:
    Q, T = questions(), template()
    llm = LLM(CostLedger(RUNS / "cost.jsonl", LIMIT), max_concurrency=jobs)
    start = llm.ledger.total

    async def one(path: Path) -> None:
        r, q = json.loads((path / "result.json").read_text(encoding="utf-8")), Q[path.name]
        text = response(r)
        key, target = hashlib.sha256((model + text).encode()).hexdigest()[:16], path / file
        if target.exists() and json.loads(target.read_text())["key"] == key:
            return
        if not r["answer"]:
            target.write_text(json.dumps(dict(key=key, correct=False, extracted="None", raw="")))
            return
        reply = await llm.chat(
            [{"role": "user", "content": T.format(question=q["question"], response=text, correct_answer=q["answer"])}],
            model,
            temperature=0,
            max_tokens=900,
            purpose="judge",
        )
        clean = reply.content.replace("*", "")
        hit = re.findall(r"^\s*correct:\s*(yes|no)", clean, re.I | re.M)
        got = re.search(r"extracted_final_answer:\s*(.*)", clean)
        target.write_text(
            json.dumps(
                dict(
                    key=key,
                    correct=bool(hit) and hit[-1].lower() == "yes",
                    parsed=bool(hit),
                    extracted=got.group(1).strip() if got else "",
                    raw=reply.content,
                ),
                ensure_ascii=False,
            )
        )

    paths = [p.parent for n in names for p in (RUNS / n).glob("*/result.json")]
    await asyncio.gather(*(one(p) for p in paths))
    await llm.close()
    print(f"判分 {len(paths)} 题，花费 {llm.ledger.total - start:.3f} 元")


if __name__ == "__main__":
    asyncio.run(judge(sys.argv[1:]))
