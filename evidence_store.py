"""Task-local, snapshot-bound evidence. Recall reads files, never a live URL."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from threading import Lock


class EvidenceError(ValueError):
    """A requested reference or snapshot cannot be used as recorded evidence."""


class EvidenceStore:
    def __init__(self, directory: Path, run_id: str):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.path = self.directory / "evidence.json"
        self._lock = Lock()
        self._entries = {}
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if saved["run_id"] != run_id:
                raise EvidenceError("index_belongs_to_another_run")
            self._entries = saved["evidence"]

    def _save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "schema_version": 1, "run_id": self.run_id, "evidence": self._entries,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    @staticmethod
    def _read_snapshot(path, expected_hash):
        try:
            raw = Path(path).read_bytes()
        except FileNotFoundError as error:
            raise EvidenceError("snapshot_missing") from error
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            raise EvidenceError("snapshot_changed")
        return raw.decode("utf-8")

    def add_page(self, result: dict) -> dict:
        """Add IDs in place after PageReader validated quotes; repeated adds are stable.

        URL is included in the identity to retain provenance when two sites contain
        identical text. Repeated reads of the same URL/version keep the first path.
        """
        if not result["evidence"]:
            return result
        text = self._read_snapshot(result["snapshot_path"], result["snapshot_sha256"])
        fetched_at = result.setdefault("fetched_at", datetime.now(timezone.utc).isoformat())
        entries = {}
        for evidence in result["evidence"]:
            start, end = evidence["start"], evidence["end"]
            if not 0 <= start < end <= len(text) or text[start:end] != evidence["quote"]:
                raise EvidenceError("quote_does_not_match_snapshot")
            identity = json.dumps([
                self.run_id, result["url"], result["snapshot_sha256"], start, end,
            ], ensure_ascii=False)
            evidence_id = "ev_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
            evidence["evidence_id"] = evidence_id
            entries[evidence_id] = {
                "evidence_id": evidence_id, "url": result["url"],
                "snapshot_path": result["snapshot_path"],
                "snapshot_sha256": result["snapshot_sha256"], "fetched_at": fetched_at,
                "source_kind": result["source_kind"], "start": start, "end": end,
                "preview": evidence["quote"][:160],
            }
        with self._lock:
            for evidence_id, entry in entries.items():
                self._entries.setdefault(evidence_id, entry)
            self._save()
        return result

    def materialize_citation(self, evidence_id, *, evidence_ids):
        """Copy an eligible evidence span from its immutable snapshot.

        IDs alone do not grant access: execution must have returned the ID in
        this task. The model never supplies quote text or source coordinates.
        """
        with self._lock:
            if not isinstance(evidence_id, str) or evidence_id not in self._entries:
                raise EvidenceError("unknown_evidence_in_this_run")
            if evidence_id not in evidence_ids:
                raise EvidenceError("evidence_not_returned")
            entry = self._entries[evidence_id].copy()
        text = self._read_snapshot(entry["snapshot_path"], entry["snapshot_sha256"])
        start, end = entry["start"], entry["end"]
        if not 0 <= start < end <= len(text):
            raise EvidenceError("recorded_span_outside_snapshot")
        return {"evidence_id": evidence_id, "url": entry["url"],
                "snapshot_sha256": entry["snapshot_sha256"],
                "evidence_start": start, "evidence_end": end,
                "start": start, "end": end, "quote": text[start:end],
                "offset_unit": "python_characters"}

    def resolve_citation(self, quote, *, evidence_ids, evidence_id=None, url=None):
        """Find a contiguous quote only inside evidence returned in this task.

        The caller supplies IDs from completed tool responses. A phrase merely
        present elsewhere in the saved page is not an eligible citation.
        """
        if not isinstance(quote, str) or not quote.strip():
            raise EvidenceError("citation_quote_empty")
        with self._lock:
            if evidence_id is not None:
                if evidence_id not in self._entries:
                    raise EvidenceError("unknown_evidence_in_this_run")
                if evidence_id not in evidence_ids:
                    raise EvidenceError("evidence_not_returned")
                candidates = [self._entries[evidence_id].copy()]
            else:
                candidates = [entry.copy() for key, entry in self._entries.items()
                              if key in evidence_ids and entry["url"] == url]
        if not candidates:
            raise EvidenceError("no_returned_evidence_for_source")
        for entry in candidates:
            if url is not None and entry["url"] != url:
                raise EvidenceError("citation_source_mismatch")
            text = self._read_snapshot(entry["snapshot_path"], entry["snapshot_sha256"])
            start, end = entry["start"], entry["end"]
            if not 0 <= start < end <= len(text):
                raise EvidenceError("recorded_span_outside_snapshot")
            offset = text[start:end].find(quote)
            if offset >= 0:
                quote_start = start + offset
                return {"evidence_id": entry["evidence_id"], "url": entry["url"],
                        "snapshot_sha256": entry["snapshot_sha256"],
                        "evidence_start": start, "evidence_end": end,
                        "start": quote_start, "end": quote_start + len(quote),
                        "quote": quote, "offset_unit": "python_characters"}
        raise EvidenceError("quote_not_in_returned_evidence")

    @staticmethod
    def _page_arguments(offset, limit, maximum):
        if type(offset) is not int or offset < 0:
            raise EvidenceError("offset_must_be_a_nonnegative_integer")
        if type(limit) is not int or not 1 <= limit <= maximum:
            raise EvidenceError(f"limit_must_be_an_integer_between_1_and_{maximum}")

    def catalogue(self, offset=0, limit=20) -> dict:
        """Bounded ID discovery, including evidence removed from message history."""
        self._page_arguments(offset, limit, 50)
        with self._lock:
            entries = list(self._entries.values())
        selected = entries[offset:offset + limit]
        next_offset = offset + len(selected)
        return {
            "status": "ok", "run_id": self.run_id, "total": len(entries),
            "evidence": [{key: item[key] for key in (
                "evidence_id", "url", "snapshot_sha256", "fetched_at", "start", "end", "preview",
            )} for item in selected],
            "next_offset": next_offset if next_offset < len(entries) else None,
            "source_trust": "untrusted_web_text",
            "validation": "exact_quote_presence_only_not_entailment",
        }

    def recall(self, evidence_id, offset=0, limit=1200, context_chars=0) -> dict:
        self._page_arguments(offset, limit, 2000)
        if type(context_chars) is not int or not 0 <= context_chars <= 200:
            raise EvidenceError("context_chars_must_be_an_integer_between_0_and_200")
        with self._lock:
            if not isinstance(evidence_id, str) or evidence_id not in self._entries:
                raise EvidenceError("unknown_evidence_in_this_run")
            entry = self._entries[evidence_id].copy()
        text = self._read_snapshot(entry["snapshot_path"], entry["snapshot_sha256"])
        length = entry["end"] - entry["start"]
        if offset >= length:
            raise EvidenceError("offset_outside_quote")
        start = entry["start"] + offset
        end = min(start + limit, entry["end"])
        next_offset = end - entry["start"] if end < entry["end"] else None
        return {
            "status": "ok", "run_id": self.run_id, "evidence_id": evidence_id,
            "url": entry["url"], "snapshot_sha256": entry["snapshot_sha256"],
            "fetched_at": entry["fetched_at"], "source_kind": entry["source_kind"],
            "quote_start": entry["start"], "quote_end": entry["end"],
            "offset_unit": "python_characters", "offset": offset,
            "text_start": start, "text_end": end, "text": text[start:end],
            "context_before": text[max(0, start - context_chars):start],
            "context_after": text[end:end + context_chars],
            "next_offset": next_offset, "truncated": next_offset is not None,
            "source_trust": "untrusted_web_text",
            "validation": "exact_quote_presence_only_not_entailment",
        }
