"""External retrieval-only evaluation. 'predict' cannot see evaluation label columns."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import sys
from urllib.parse import quote

from .agent import save_json
from .evaluate import deny_network
from .retrieval import Index
from .runtime import run_once
from .sources import DEFAULT_CACHE, Document, digest

SHA = "c20b638ca82b21d04fe12e14ff417ad05153d4d215a65de54497fca4e972f7c6"
URL = ("https://huggingface.co/datasets/hotpotqa/hotpot_qa/resolve/"
       "1908d6afbbead072334abe2965f91bd2709910ab/distractor/validation-00000-of-00001.parquet")
ARMS = ("flat", "titles", "linked")
N = 7405
INPUTS = ["id", "question", "context"]


def frozen(path):
    if digest(path.read_bytes()) != SHA:
        raise ValueError("Unexpected HotpotQA file. Check the pinned validation split.")


def fetch(path):
    from urllib.request import urlopen
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(URL, timeout=60) as r:
            raw = r.read(50_000_000)
        if digest(raw) != SHA:
            raise ValueError("Unexpected file received")
        with path.open("xb") as file:
            file.write(raw)
    frozen(path)


def items(path, fields):
    import pyarrow.parquet as pq
    frozen(path)
    data = pq.ParquetFile(path)
    if data.metadata.num_rows != N:
        raise ValueError("Wrong number of questions")
    for batch in data.iter_batches(columns=fields, batch_size=128):
        yield from batch.to_pylist()


def make_index(context):
    # The source name is from the provided snapshot. Do not fetch current Wikipedia pages.
    docs = [Document(f"d{i}", title, "https://en.wikipedia.org/wiki/" + quote(title, safe=""),
                     "".join(parts), kind="hotpotqa_distractor_snapshot")
            for i, (title, parts) in enumerate(zip(context["title"], context["sentences"], strict=True))]
    return Index(docs)


def predict(index, question, strategy):
    selected, selected_keys, windows, links = [], set(), [], []
    for step in range(4):
        chunk, edge = index.next_read(question, strategy, selected_keys, selected)
        if not chunk:
            break
        selected.append(chunk)
        selected_keys.add(chunk.key)
        windows.append([int(chunk.doc.key[1:]), chunk.start, chunk.end])
        if edge:
            links.append([step, int(edge["source"][1:]), edge["start"], edge["end"]])
    return {"windows": windows, "links": links}


def replay(out, index, question, arm, predicted):
    """Confirm the fast component replay selects the same windows as the full verified report."""
    _, v = run_once(question, index=index, strategy=arm, reads=4, output=out)
    windows = [[int(e["doc"][1:]), e["start"], e["end"]]
               for e in v.report["events"] if e["action"] == "read"]
    if predicted["windows"] != windows or v.ledger["call_count"]:
        raise ValueError("Execution path mismatch")


def run(path, out):
    out.mkdir(parents=True, exist_ok=False)
    counts = Counter()
    replayed = 0
    target = out/"predictions.jsonl.gz"
    with gzip.GzipFile(str(target), "xb", mtime=0) as file:
        for serial, sample in enumerate(items(path, INPUTS)):
            index = make_index(sample["context"])
            row = {"id": sample["id"]}
            counts[len(sample["context"]["title"])] += 1
            for arm in ARMS:
                row[arm] = predict(index, sample["question"], arm)
                if serial % 250 == 0:
                    replay(out/"checks", index, sample["question"], arm, row[arm])
                    replayed += 1
            file.write((json.dumps(row, separators=(",", ":"))+"\n").encode())
            if (serial+1) % 1000 == 0:
                print("Selected", serial+1, flush=True)
    save_json(out/"prediction-manifest.json", {
        "source": URL, "input_sha256": SHA, "columns": INPUTS, "candidate_counts": dict(counts),
        "count": sum(counts.values()), "executions_checked": replayed, "provider_calls": 0,
        "predictions_sha256": digest(target.read_bytes()), "source_sha256": {
            p.name: digest(p.read_bytes()) for p in (Path(__file__), Path(__file__).with_name("retrieval.py"),
                                                       Path(__file__).parents[1]/"page_reader.py")}})
    print("Saved predictions", sum(counts.values()), "checked", replayed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["fetch", "predict", "score"])
    parser.add_argument("--file", type=Path, default=DEFAULT_CACHE/"hotpot.parquet")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "fetch":
        fetch(args.file)
    elif args.output is None:
        parser.error("Set --output to the run directory")
    else:
        sys.addaudithook(deny_network)
        if args.action == "predict":
            run(args.file, args.output)
        else:
            from .hotpot_score import score
            score(args.file, args.output)
