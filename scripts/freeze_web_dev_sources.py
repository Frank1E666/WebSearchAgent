"""Fetch public PSF-licensed documentation, never a model or Jina service.

Output must be new. Keep original HTML, deterministic main-body text and hashes.
This command is separate from all offline evaluation commands.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from bs4 import BeautifulSoup
import requests

ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "asyncio_task": "asyncio-task", "dataclasses": "dataclasses",
    "pathlib": "pathlib", "sqlite3": "sqlite3",
    "concurrent_futures": "concurrent.futures", "json": "json",
    "urllib_parse": "urllib.parse", "collections": "collections",
}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def fetch(source_id, url, directory):
    response = requests.get(url, timeout=45, headers={"User-Agent": "WebSearchAgent-Development-Evaluation/1.0"})
    response.raise_for_status()
    raw = response.content
    soup = BeautifulSoup(raw, "html.parser")
    main = soup.find(attrs={"role": "main"})
    if main is None:
        raise ValueError(f"No main documentation body in {url}")
    for element in main.select("script, style"):
        element.decompose()
    text = main.get_text("\n", strip=True) + "\n"
    html_path = directory / "snapshots" / f"{source_id}.html"
    text_path = directory / "snapshots" / f"{source_id}.txt"
    html_path.write_bytes(raw)
    text_path.write_text(text, encoding="utf-8", newline="\n")
    return {"source_id": source_id, "url": url, "final_url": response.url,
            "title": soup.title.get_text(strip=True),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "http_last_modified": response.headers.get("Last-Modified"),
            "publication_date": None, "language": "en", "domain": "software_documentation",
            "html_path": html_path.relative_to(directory).as_posix(),
            "text_path": text_path.relative_to(directory).as_posix(),
            "html_sha256": digest(raw), "text_sha256": digest(text.encode("utf-8")),
            "characters": len(text), "utf8_bytes": len(text.encode("utf-8")),
            "extraction": "beautifulsoup-html.parser;role=main;get_text(newline,strip=True);LF",
            "source_kind": "frozen_official_documentation_main_text_not_jina_or_live_DOM",
            "license": "PSF License Version 2", "license_url": "https://docs.python.org/3.13/license.html"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "data/web_reading_dev_v1")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "snapshots").mkdir()
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(fetch, key, f"https://docs.python.org/3.13/library/{name}.html", args.output)
                   for key, name in PAGES.items()]
        sources = [future.result() for future in futures]
    license_source = fetch("python_license", "https://docs.python.org/3.13/license.html", args.output)
    metadata = {"schema_version": 1, "dataset_id": "web_reading_dev_v1",
                "split": "development", "sources": sources, "license_source": license_source,
                "notice": "Python documentation copyright Python Software Foundation and contributors. "
                          "PSF license and original notices preserved in snapshots/python_license.html and source HTML. "
                          "Evaluation text extracts the main body and normalizes whitespace; no synthetic content added.",
                "limitations": ["English Python documentation only; Chinese questions.",
                                "Several questions per source are correlated; no population or live-search claim.",
                                "No human gold review yet; annotations are assistant-authored development labels."]}
    (args.output / "sources.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "sources": len(sources),
                      "characters": {s['source_id']: s['characters'] for s in sources}}, ensure_ascii=True))


if __name__ == "__main__":
    main()
