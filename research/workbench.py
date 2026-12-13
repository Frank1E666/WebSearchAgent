"""A local-only workbench. No provider, API key or file path comes from a web request."""
from pathlib import Path
from secrets import choice
from threading import Lock
from uuid import uuid4
import json

from .agent import save_json
from .examples import cases
from .excerpts import POLICIES
from .report import STRATEGY, readable, render
from .retrieval import Index
from .runtime import run_once
from .sources import DATA, DEFAULT_CACHE, Document, load_library, read_json

COMPARISONS = {"compare": ("flat", "plan"), "compare_dynamic": ("plan", "adaptive"),
               "compare_link": ("titles", "linked")}
EXAMPLES = {"frameworks": ["frame-02", "frame-07", "frame-10"],
            "python": ["python-01", "python-04", "unknown-003"]}


def supplied(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 6:
        raise ValueError("请提供 1 到 6 份公开材料")
    idx = Index()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != {"title", "url", "text"}:
            raise ValueError("材料字段无效")
        for name, limit in (("title", 160), ("url", 1200), ("text", 120000)):
            if not isinstance(row[name], str) or not 1 <= len(row[name].strip()) <= limit:
                raise ValueError(f"第 {i} 份材料的标题、网址或正文为空或超过长度限制")
        doc = Document(f"doc-{i}", row["title"].strip(), row["url"].strip(), row["text"])
        if not idx.add(doc):
            raise ValueError("两份材料的网址或正文相同，请去掉重复项")
    return idx


def blind_cards(v):
    return [{"title": e["title"], "url": e["url"], "quote": e["quote"], "preview": readable(e["quote"]),
             "before": v.context[e["evidence_id"]][0], "after": v.context[e["evidence_id"]][2]}
            for e in v.report["evidence"]]


class Workbench:
    def __init__(self, output, cache=DEFAULT_CACHE):
        self.output = Path(output)
        self.libraries = {}
        if all((Path(cache) / p["path"]).is_file() for p in read_json(DATA/"frameworks.json")):
            self.libraries["frameworks"] = Index(load_library("frameworks", cache))
        self.libraries["python"] = Index(load_library("python"))
        self.cases = cases(cache)
        self.libraries.update({k: index for k, (_, _, index) in self.cases.items()})
        self.sessions = {}
        self.reports = {}
        self.lock = Lock()

    def catalogue(self):
        questions = {q["id"]: q["question"] for q in read_json(DATA/"questions.json")}
        data = {}
        for key, index in self.libraries.items():
            entry = {"documents": [d.title for d in index.documents.values()]}
            if key in self.cases:
                name, question, _ = self.cases[key]
                entry.update(name=name, examples=[question])
            else:
                entry.update(examples=[questions[qid] for qid in EXAMPLES[key]])
            data[key] = entry
        return data

    def research(self, data):
        if not isinstance(data, dict) or set(data) - {"excerpts"} != {"question", "library", "texts", "strategy", "reads"}:
            raise ValueError("只接受离线研究参数")
        q, library, strategy, k = (data[key] for key in ("question", "library", "strategy", "reads"))
        if not isinstance(q, str) or not 0 < len(q.strip()) <= 1200:
            raise ValueError("请输入 1 到 1200 字的问题")
        if not isinstance(strategy, str) or strategy not in (*STRATEGY, *COMPARISONS):
            raise ValueError("未提供有效策略")
        policy = data.get("excerpts", "sliding")
        if policy not in (*POLICIES, "compare_cards") or (strategy in COMPARISONS and policy != "sliding"):
            raise ValueError("一次只能对照一个因素，请检查阅读与摘录方式")
        if type(k) is not int or k not in (2, 4, 6):
            raise ValueError("请选择 2、4 或 6 次阅读")
        if library == "supplied":
            index = supplied(data["texts"])
        elif isinstance(library, str) and library in self.libraries and not data["texts"]:
            index = self.libraries[library]
        else:
            raise ValueError("当前资料库不可用")
        compare_cards = policy == "compare_cards"
        arms = ("sliding", "multi") if compare_cards else COMPARISONS.get(strategy, (strategy,))
        if len(arms) == 2 and choice([False, True]):
            arms = arms[::-1]
        pairs = [run_once(q, index=index, strategy=strategy if compare_cards else s,
                          excerpts=s if compare_cards else policy, reads=k, output=self.output)
                 for s in arms]
        if len(arms) == 1:
            folder, verified = pairs[0]
            self.reports[folder.name] = folder
            return {"type": "single", "id": folder.name, "html": render(verified)}
        a, b = (blind_cards(v) for _, v in pairs)
        pair_id = uuid4().hex
        folder = self.output / "comparisons" / pair_id
        folder.mkdir(parents=True)
        manifest = {"order": list(arms), "runs": [p.name for p, v in pairs], "identical": a == b,
                    "reads_per_arm": k, "scope": library}
        if compare_cards:
            windows = [[(e["sha256"], e["start"], e["end"]) for e in v.report["events"]
                        if e["action"] == "read"] for _, v in pairs]
            if windows[0] != windows[1]:
                raise ValueError("两组读取的窗口不一致，无法比较摘录")
            manifest["fixed_strategy"] = strategy
        save_json(folder/"assignment.json", manifest)
        self.sessions[pair_id] = manifest
        return {"type": "pair", "id": pair_id, "question": q, "arms": [a, b]}

    def review(self, data):
        if not isinstance(data, dict) or set(data) != {"id", "pick", "comment"}:
            raise ValueError("请填写反馈")
        key, pick, comment = data["id"], data["pick"], data["comment"]
        if pick not in ("A", "B", "tie", "neither") or not isinstance(comment, str) or len(comment) > 400:
            raise ValueError("请选择一项，并将备注限制在 400 字内")
        with self.lock:
            if not isinstance(key, str) or key not in self.sessions:
                raise ValueError("此对照已提交或不存在")
            record = self.sessions[key]
            order = record["order"]
            folder = self.output / "comparisons" / key
            selected = order[0 if pick == "A" else 1] if pick in ("A", "B") else pick
            feedback = {"pick": pick, "comment": comment.strip(), "selected": selected,
                        "include_preference": not record["identical"]}
            with (folder/"feedback.json").open("x", encoding="utf-8") as out:
                json.dump(feedback, out, ensure_ascii=False, indent=2)
            self.sessions.pop(key)
            for ident in record["runs"]:
                self.reports[ident] = self.output / ident
            names = POLICIES if "fixed_strategy" in record else STRATEGY
            return {"order": [names[s] for s in order], "identical": record["identical"],
                    "runs": record["runs"]}
