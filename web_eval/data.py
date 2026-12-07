"""Load and validate versioned sources and separate scoring annotations."""
import hashlib
import json
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def local_path(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Dataset paths must stay inside the dataset directory")
    return path


def load_dataset(directory):
    root = Path(directory)
    metadata = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    sources = {}
    for source in metadata["sources"] + [metadata["license_source"]]:
        for kind in ("html", "text"):
            raw = local_path(root, source[f"{kind}_path"]).read_bytes()
            if sha256(raw) != source[f"{kind}_sha256"]:
                raise ValueError(f"Source hash mismatch: {source['source_id']} {kind}")
        if source["source_id"] in sources:
            raise ValueError("Duplicate source_id")
        if source != metadata["license_source"]:
            text = local_path(root, source["text_path"]).read_bytes().decode("utf-8")
            if len(text) != source["characters"]:
                raise ValueError("Source character count mismatch")
            sources[source["source_id"]] = dict(source, text=text)
    cases = [json.loads(line) for line in (root / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = set()
    for case in cases:
        if case["case_id"] in ids or case["split"] != "development":
            raise ValueError("Cases must have unique IDs and be labelled development")
        ids.add(case["case_id"])
        if not case["question"].strip() or not case["source_ids"] or set(case["source_ids"]) - sources.keys():
            raise ValueError("Invalid public question or sources")
        if case["answer_type"] not in {"short_answer", "explanation", "unanswerable"}:
            raise ValueError("Unknown answer_type")
        if case["answerable"] != (case["answer_type"] != "unanswerable"):
            raise ValueError("Inconsistent answerability")
        if case["answerable"] and not case["evidence"]:
            raise ValueError("Answerable cases need supporting source spans")
        if not case["answerable"] and case["evidence"]:
            raise ValueError("Unanswerable cases cannot have positive answer evidence")
        if case["answer_type"] == "short_answer" and not case["answer_aliases"]:
            raise ValueError("Short answers need reviewed aliases")
        for span in case["evidence"]:
            if span["source_id"] not in case["source_ids"]:
                raise ValueError("Evidence source not included in the public case")
            text = sources[span["source_id"]]["text"]
            if not 0 <= span["start"] < span["end"] <= len(text):
                raise ValueError("Invalid evidence range")
            if text[span["start"]:span["end"]] != span["quote"]:
                raise ValueError(f"Evidence does not match source: {case['case_id']}")
            if not span["group"]:
                raise ValueError("Evidence needs a named required group")
        if case["annotation"]["human_reviewed"] is not False:
            raise ValueError("Development annotations must not claim unperformed human review")
    return metadata, sources, cases


def public_case(case):
    """The only case fields allowed to reach the solver."""
    return {key: case[key] for key in ("case_id", "question", "source_ids")}


def dataset_report(directory):
    root = Path(directory)
    metadata, sources, cases = load_dataset(root)
    files = {name: sha256((root / name).read_bytes()) for name in ("sources.json", "cases.jsonl")}
    fingerprint = sha256(json.dumps(files, sort_keys=True).encode("utf-8"))
    return {
        "dataset_id": metadata["dataset_id"], "fingerprint": fingerprint,
        "files_sha256": files, "cases": len(cases), "sources": len(sources),
        "answerable_cases": sum(c["answerable"] for c in cases),
        "unanswerable_cases": sum(not c["answerable"] for c in cases),
        "required_evidence_spans": sum(len(c["evidence"]) for c in cases),
        "cross_group_cases": sum(len({e["group"] for e in c["evidence"]}) > 1 for c in cases),
        "source_lengths_chars": {key: len(s["text"]) for key, s in sources.items()},
        "annotations": "assistant_authored_not_human_gold", "split": "development",
        "all_hashes_and_spans_valid": True, "limitations": metadata["limitations"],
    }
