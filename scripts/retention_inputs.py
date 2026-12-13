"""Verify cached public benchmark files. Only --download enables network access."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def prepare(cache, download=False):
    index = json.loads((ROOT/"docs/research-v1/retention/inputs.json").read_bytes())
    frameworks = json.loads((ROOT/"data/research_v1/frameworks.json").read_bytes())
    sources = [(d["name"], d["sha256"], d["url"], d["bytes"]) for d in index.values()]
    sources += [(p["path"], p["sha256"], p["download"], None) for p in frameworks]
    if download:
        cache.mkdir(exist_ok=True, parents=True)
    for name, expected, url, size in sources:
        path = cache/name
        if path.is_file():
            data = path.read_bytes()
        elif download:
            with urlopen(url, timeout=90) as response:
                data = response.read(size+1 if size else 2_000_000)
        else:
            raise FileNotFoundError(f"Missing {name}. Use --download to fetch pinned public sources.")
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Wrong content for {name}")
        if not path.exists():
            with path.open("xb") as file:
                file.write(data)
        print("verified", name)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path)
    p.add_argument("--download", action="store_true", help="Fetch missing public files (~389 MB)")
    a = p.parse_args()
    prepare(a.cache, a.download)
