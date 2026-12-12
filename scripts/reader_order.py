"""Offline input-coverage diagnostic for WebSearchAgent 05c3a07, not model evaluation.

Run with python -B scripts/reader_order.py [path/to/WebSearchAgent]. The data, code and
standard library suffice. No answers are generated. Output goes to stdout.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile

repo = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and len(sys.argv) > 1:
    repo = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(repo.resolve()))
from page_reader import PageReader, ReadConfig


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def measure(reader, question, source, text):
    # The Reader receives only the public question and snapshot. Labels enter
    # the analysis only after both schedules have been fixed.
    result = reader.read(source["url"], question, text)
    chunks = result["chunks"]
    sizes = [reader.input_size(reader.messages(question, c["id"], text[c["start"]:c["end"]]))
             for c in chunks]
    cfg = reader.config

    def schedule(order):
        used = 0
        selected = []
        for i in order[:cfg.max_calls]:
            if used + sizes[i] > cfg.max_total_input_units:
                break
            used += sizes[i]
            selected.append(i)
        return selected

    schedules = {"document": schedule(list(range(len(chunks)))),
                 "ranked": schedule(result["reading_order"])}
    actual = []
    for call in result["requests"]:
        i = call["chunk_id"]
        actual.append(i)
        assert call["status"] == "processed" and call["input_units"] == sizes[i]
        raw = json.loads(call["messages"][1]["content"])["webpage_content"]
        assert raw == text[chunks[i]["start"]:chunks[i]["end"]]
    assert schedules["ranked"] == actual
    return schedules, sizes, chunks


def audit(directory, *, examples=None):
    data = repo / "data/web_reading_dev_v2"
    pages = json.loads((data / "sources.json").read_text(encoding="utf-8"))["sources"]
    sources = {s["source_id"]: s for s in pages}
    labels = (data / "cases.jsonl").read_bytes()
    reader = PageReader(lambda s: len(s.encode("utf-8")),
                        lambda _: '{"evidence":[],"summary":"offline"}', directory,
                        ReadConfig(retries_per_chunk=1, fail_on_invalid_response=True))
    rows = []
    for line in labels.splitlines():
        case = json.loads(line)
        if not case["answerable"]:
            continue
        key, = case["source_ids"]
        source = sources[key]
        raw = (data / source["text_path"]).read_bytes()
        assert digest(raw) == source["text_sha256"]
        text = raw.decode("utf-8")
        plans, sizes, chunks = measure(reader, case["question"], source, text)
        spans = case["evidence"]
        assert spans and all(e["source_id"] == key and text[e["start"]:e["end"]] == e["quote"]
                             for e in spans)
        assert len({e["group"] for e in spans}) == len(spans)
        if examples is not None:
            examples.append((case, source, text, chunks))
        for policy, ids in plans.items():
            for limit in (1, 2, 3, reader.config.max_calls):
                chosen = ids[:limit]
                missing = [e["group"] for e in spans
                           if not any(chunks[i]["start"] <= e["start"] and
                                      e["end"] <= chunks[i]["end"] for i in chosen)]
                rows.append(dict(case=case["case_id"], source=key, policy=policy, cap=limit,
                                 chunks=chosen, units=sum(sizes[i] for i in chosen),
                                 missing=missing, total_spans=len(spans)))
    summary = []
    for cap in sorted({r["cap"] for r in rows}):
        for policy in ("document", "ranked"):
            subset = [r for r in rows if r["cap"] == cap and r["policy"] == policy]
            summary.append(dict(cap=cap, policy=policy, cases=len(subset),
                                all_spans_visible=sum(not r["missing"] for r in subset),
                                visible_spans=sum(r["total_spans"] - len(r["missing"]) for r in subset),
                                total_spans=sum(r["total_spans"] for r in subset),
                                calls=sum(len(r["chunks"]) for r in subset),
                                units=sum(r["units"] for r in subset),
                                missed=[r["case"] for r in subset if r["missing"]]))
    return dict(scope="Reader input only, frozen answerable development cases, no model",
                method="Same chunks; document order simulated, ranked order checked against PageReader.read. "
                       "At most 8192 estimated units per request and 48000 per page. Units count "
                       "UTF-8 bytes of message content plus 32, not billed tokens. No extraction or QA.",
                page_reader_sha256=digest((repo / "page_reader.py").read_bytes()),
                labels_sha256=digest(labels), summary=summary, rows=rows)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(audit(Path(tmp)), indent=2))
