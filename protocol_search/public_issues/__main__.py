"""Reconstruct the public Issue probe from GitHub or an exact offline snapshot."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from ..benchmark import run

ROOT = Path(__file__).parent


def fetch_cases():
    rows = []
    for item in json.loads((ROOT / "manifest.json").read_text("utf-8")):
        path = item["issue_url"].removeprefix("https://github.com/")
        with urlopen("https://api.github.com/repos/" + path, timeout=20) as response:
            issue = json.load(response)
        title = issue["title"]
        if issue["html_url"] != item["issue_url"] or item["section_url"] not in (issue["body"] or ""):
            raise ValueError(f"{item['id']}: source or referenced section changed")
        if hashlib.sha256(title.encode()).hexdigest() != item["title_sha256"]:
            raise ValueError(f"{item['id']}: title changed")
        rows.append({"id": item["id"], "question": title, "gold": item["gold"],
                     "issue_url": item["issue_url"], "section_url": item["section_url"]})
    # Preserve the original Windows snapshot byte for byte, including its final CRLF.
    text = json.dumps(rows, ensure_ascii=False, indent=2) + "\n"
    return text.replace("\n", "\r\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("artifacts/my-rfc-sources"))
    parser.add_argument("--cases", type=Path, help="Use an exact local cases.json instead of GitHub")
    parser.add_argument("--output", type=Path, default=Path("artifacts/my-public-issues"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output directory before replaying")
    raw = args.cases.read_bytes() if args.cases else fetch_cases()
    archived = (ROOT / "results.json").read_bytes()
    expected = json.loads(archived)
    if hashlib.sha256(raw).hexdigest() != expected["sha256"]["cases.json"]:
        raise ValueError("cases.json differs from the frozen snapshot")
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "cases.json"
        path.write_bytes(raw)
        if run(args.cache, path) != expected:
            raise ValueError("Recomputed rankings or source hashes differ from the archive")
    args.output.mkdir(parents=True)
    (args.output / "cases.json").write_bytes(raw)
    (args.output / "results.json").write_bytes(archived)
    for mode, result in expected["runs"].items():
        print(mode, result["counts"]["5"], "/", expected["questions"])


if __name__ == "__main__":
    main()
