"""Download the frozen texts once, search offline or export a portable reader."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen
from uuid import uuid4

from evidence_store import EvidenceStore
from .index import Index, ROOT, STOP, load_sections


def fetch(cache):
    cache.mkdir(parents=True, exist_ok=True)
    for n, expected in json.loads((ROOT / "sources.json").read_text("utf-8")).items():
        path = cache / f"rfc{n}.txt"
        if path.exists():
            raw = path.read_bytes()
        else:
            with urlopen(f"https://www.rfc-editor.org/rfc/rfc{n}.txt", timeout=25) as response:
                raw = response.read()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError(f"RFC {n}: source differs from manifest, inspect before replacing")
        if not path.exists():
            with path.open("xb") as handle:
                handle.write(raw)
        print(f"RFC {n} verified")


def citations(index, question, cache, output):
    run_id = uuid4().hex
    store = EvidenceStore(output / run_id, run_id)
    results = []
    for section in index.search(question):
        number = section.key.split("#")[0]
        span = {"start": section.start, "end": section.start + len(section.text), "quote": section.text}
        store.add_page({"url": section.url, "source_kind": "rfc_editor_text",
                        "snapshot_path": str((cache / f"rfc{number}.txt").resolve()),
                        "snapshot_sha256": section.sha256, "evidence": [span]})
        results.append({"section": section.key, "url": section.url,
                        "snapshot_sha256": section.sha256, "offset_unit": "python_characters", **span})
    record = {"run_id": run_id, "kind": "retrieved_sections_only", "citations": results}
    store.path.with_name("result.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return record


def export(index, cache, target):
    # Keep the complete downloaded text, including attribution and original notices.
    documents = {}
    for n, sha in json.loads((ROOT / "sources.json").read_text("utf-8")).items():
        raw = (cache / f"rfc{n}.txt").read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError(f"RFC {n}: snapshot hash mismatch")
        documents[n] = [sha, raw.decode("utf-8")]
    sections = []
    for s in index.docs:
        text = documents[s.key.split("#")[0]][1]
        end = s.start + len(s.text)
        if text[s.start:end] != s.text:
            raise ValueError(f"Invalid source position for {s.key}")
        sections.append([s.key, s.title, s.start, end, s.url])
    postings = defaultdict(list)
    for term, values in index.postings.items():
        for i, score, in_title in values:
            postings[term].append([i, index.idf[term] * score,
                                   index.idf[term] * (score + 1.35 * in_title)])
    payload = {"documents": documents, "sections": sections, "postings": postings,
               "glossary": index.glossary, "stop": sorted(STOP)}
    template = (ROOT / "reader.html").read_text("utf-8")
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    with target.open("x", encoding="utf-8") as f:
        f.write(template.replace("__CORPUS__", encoded))
    print(f"{len(sections)} sections exported to {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("artifacts/my-rfc-sources"))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch")
    search = sub.add_parser("search")
    search.add_argument("question")
    search.add_argument("--output", type=Path, default=Path("artifacts/my-rfc-runs"))
    build = sub.add_parser("export")
    build.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.cache)
        return
    index = Index(load_sections(args.cache))
    if args.command == "export":
        export(index, args.cache, args.file)
        return
    result = citations(index, args.question, args.cache, args.output)
    print(args.output / result["run_id"] / "result.json")
    for item in result["citations"]:
        print(item["section"], item["url"])


if __name__ == "__main__":
    main()
