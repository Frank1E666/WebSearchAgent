"""Post-hoc excerpt loss using the exact windows saved by the primary HotpotQA experiment."""
import argparse
import gzip
import json
from pathlib import Path
import sys

from .agent import save_json
from .audit import require
from .evaluate import deny_network
from .hotpot import ARMS, N, INPUTS, SHA, items, make_index
from .hotpot_diagnostics import BASE
from .sources import DEFAULT_CACHE, digest, read_json


def extract(path, output, base=BASE):
    pred = base/"predictions.jsonl.gz"
    expected = read_json(base/"prediction-manifest.json")["predictions_sha256"]
    require(digest(pred.read_bytes()) == expected, "prediction_artifact_changed")
    output.mkdir(exist_ok=False, parents=True)
    target = output/"predictions.jsonl.gz"
    seen = 0
    with gzip.open(pred) as frozen, gzip.GzipFile(str(target), "xb", mtime=0) as stream:
        for row, line in zip(items(path, INPUTS), frozen, strict=True):
            previous = json.loads(line)
            require(row["id"] == previous["id"], "changed_order")
            index = make_index(row["context"])
            chunks = {(int(c.doc.key[1:]), c.start, c.end): c for c in index.chunks}
            result, cache = {"id": row["id"]}, {}
            for arm in ARMS:
                windows = []
                for win in previous[arm]["windows"]:
                    key = tuple(win)
                    if key not in cache:
                        c = chunks[key]
                        a, b = index.excerpt(row["question"], c)
                        require(0 <= a < b <= len(c.text) and b-a <= 520, "invalid_excerpt")
                        cache[key] = [win[0], c.start+a, c.start+b]
                    windows.append(cache[key])
                result[arm] = {"windows": windows}
            seen += 1
            stream.write((json.dumps(result, separators=(",", ":"))+"\n").encode())
    require(seen == N, "incomplete_replay")
    save_json(output/"prediction-manifest.json", {"input_sha256": SHA, "columns": INPUTS, "count": seen,
              "scope": "short cards only", "from_predictions_sha256": expected,
              "predictions_sha256": digest(target.read_bytes()), "provider_calls": 0})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, default=DEFAULT_CACHE/"hotpot.parquet")
    p.add_argument("--base", type=Path, default=BASE)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    sys.addaudithook(deny_network)
    extract(args.file, args.output, args.base)
