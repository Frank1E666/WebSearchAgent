"""Replay the two known states of Starlette PR #2526. No target code is imported."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from urllib.request import urlopen


SNAPSHOTS = [
    ("7533b61a34f8b0dcb5fc35c717d458439f0baf18", "60e2b686f2444fad8fcdfe3e1575564c6270d2a47cbced07488dee71441cfc35"),
    ("a4cd0b5506ac2fd3fa0ce1e967f019b94df87b97", "b0148b2959e0f061b3f766e4f429264109ecc2a317f211510a2602b8ac4d08ce"),
]
FILE = "starlette/testclient.py"
HERE = Path(__file__).parent


def analyze(cache, rev, expected_digest):
    path = cache / rev
    if not path.exists():
        with urlopen(f"https://raw.githubusercontent.com/Kludex/starlette/{rev}/{FILE}", timeout=20) as r:
            path.write_bytes(r.read())
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected_digest:
        raise ValueError("Upstream Python snapshot changed")
    query = {"before": "httpx==0.27.2", "after": "httpx==0.28.1",
             "files": [{"name": FILE, "source": data.decode("utf-8")}]}
    report = json.loads(subprocess.check_output(
        ["node", str(HERE / "cli.mjs")], input=json.dumps(query).encode(), timeout=15))
    return {"revision": rev, "sha256": expected_digest,
            "matches": [[f["id"], f["line"]] for f in report["findings"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    before, after = [analyze(args.cache, *s) for s in SNAPSHOTS]
    expected = [["httpx-app", 455]]
    report = {"case": "https://github.com/Kludex/starlette/pull/2526", "file": FILE,
              "engine": sha256((HERE / "engine.mjs").read_bytes()).hexdigest(),
              "expected_before": expected, "expected_after": [], "before": before, "after": after,
              "passed": before["matches"] == expected and not after["matches"]}
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    print(report["passed"])
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
