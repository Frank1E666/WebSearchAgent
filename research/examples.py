"""Extract three inspectable HotpotQA examples locally, without a label or answer column."""
import argparse
import json
from pathlib import Path

from .hotpot import INPUTS, items, make_index
from .sources import DEFAULT_CACHE, digest

IDS = {"5a877e5d5542993e715abf7d": ("screen", "沿线索找作品"),
       "5a7cbf8c554299452d57b9f4": ("films", "比较两部电影"),
       "5a75e05c55429976ec32bc5f": ("names", "名称部分重合")}
HASH = "3014c82617adb0ca74c47c7f8581a72da152f8c81f2b3fb71f169c3b28168d7f"
FILE = "hotpot-cases.json"


def extract(path, cache):
    samples = [s for s in items(path, INPUTS) if s["id"] in IDS]
    raw = json.dumps(samples, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if digest(raw) != HASH:
        raise ValueError("Case selection changed")
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / FILE
    if not target.exists():
        with target.open("xb") as out:
            out.write(raw)
    return cases(cache)


def cases(cache):
    path = Path(cache)/FILE
    if not path.is_file():
        return {}
    raw = path.read_bytes()
    if digest(raw) != HASH:
        raise ValueError("HotpotQA case hash mismatch")
    result = {}
    for item in json.loads(raw):
        slug, label = IDS[item["id"]]
        result[slug] = (label, item["question"], make_index(item["context"]))
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, default=DEFAULT_CACHE/"hotpot.parquet")
    p.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = p.parse_args()
    print("Cases checked:", list(extract(args.file, args.cache)))
