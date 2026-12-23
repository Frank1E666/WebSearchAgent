"""BrowseComp-Plus 数据。题目和答案只保存在本机数据目录，不进入代码仓库，也不写进报告。

划分用固定种子生成：开发集 60 题用于迭代，测试集 200 题只在方案冻结后使用。
"""

from __future__ import annotations

import json
import os
import random
from collections import defaultdict
from pathlib import Path

ROOT = Path(os.environ.get("BCP_ROOT") or Path.home() / "data" / "browsecomp-plus")
SEED = 20261222


def questions() -> dict[str, dict]:
    return {r["id"]: r for r in map(json.loads, (ROOT / "queries.jsonl").read_text(encoding="utf-8").splitlines())}


def split(name: str) -> list[str]:
    ids = sorted(questions(), key=int)
    random.Random(SEED).shuffle(ids)
    return {"dev": ids[:60], "test": ids[60:260], "extra": ids[260:]}[name]


def qrels(kind: str = "evidence") -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for line in (ROOT / "official" / f"qrel_{kind}.txt").read_text().splitlines():
        q, _, doc, rel = line.split()
        if int(rel) > 0:
            out[q].add(doc)
    return out
