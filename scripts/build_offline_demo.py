"""Package the frozen reading and RFC comparisons. No HTTP requests or model calls."""
import argparse
import json
from pathlib import Path
import re
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from reader_order import audit, repo
from protocol_search.__main__ import export
from protocol_search.index import Index, load_sections
from protocol_search.report import render


def reading_demo(directory):
    examples = []
    results = audit(directory, examples=examples)
    frozen = repo / "docs/experiments/reader-order.json"
    if results != json.loads(frozen.read_text("utf-8")):
        raise ValueError("Reading order or evidence coverage changed")

    cases = []
    for case, source, text, chunks in examples:
        terms = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]", case["question"].lower()))
        blocks = []
        for c in chunks:
            block = text[c["start"]:c["end"]].lower()
            blocks.append({"id": c["id"], "start": c["start"], "end": c["end"],
                           "hits": sorted(w for w in terms if w in block)})
        for span in case["evidence"]:
            span["blocks"] = [c["id"] for c in blocks
                              if c["start"] <= span["start"] and span["end"] <= c["end"]]
        cases.append({"id": case["case_id"], "question": case["question"], "url": source["url"],
                      "name": source["source_id"], "chunks": blocks, "spans": case["evidence"],
                      "size": len(text)})
    data = json.dumps({"cases": cases, "results": results}, ensure_ascii=False).replace("<", "\\u003c")
    return Path(__file__).with_name("reader_order.html").read_text("utf-8").replace("__DATA__", data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=repo / "artifacts/my-rfc-sources")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        reader = folder / "WebSearchAgent-RFC.html"
        export(Index(load_sections(args.cache)), args.cache, reader)
        pages = {"01-reading.html": reading_demo(folder), "02-comparison.html": render(args.cache),
                 reader.name: reader.read_text("utf-8")}
    with ZipFile(args.output, "x") as archive:
        for name, html in pages.items():
            # Stable ZIP metadata, independent of local paths and timestamps.
            info = ZipInfo(name, (2026, 12, 12, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, html.encode("utf-8"), compress_type=ZIP_DEFLATED)
    print(args.output)


if __name__ == "__main__":
    main()
