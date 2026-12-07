"""Task-local Visit progress from checked source ranges and evidence spans."""
import json
from pathlib import Path


def merge_ranges(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


class VisitProgress:
    def __init__(self, log_path: Path, repeat_limit=2):
        self.log_path = Path(log_path)
        self.repeat_limit = repeat_limit
        self.seen = {}
        self.streak = 0
        self.sequence = 0

    def observe(self, raw_result):
        """Stop after consecutive successful reads yield no new source data.

        Goals and summaries are not progress. Unknown/failed tool results are
        audited but never counted as successfully checked text.
        """
        self.sequence += 1
        try:
            payload = json.loads(raw_result)
        except json.JSONDecodeError:
            payload = None
        pages = payload.get("pages", [payload]) if isinstance(payload, dict) else []
        page_events = []
        measured_all = bool(pages)
        made_progress = False
        for page in pages:
            if not isinstance(page, dict):
                measured_all = False
                continue
            ranges = page.get("coverage", {}).get("checked_ranges", [])
            identity = (page.get("url"), page.get("snapshot_sha256"))
            # Coverage is emitted by PageReader, not supplied by the model.
            if (page.get("status") not in {"partial", "complete"}
                    or not all(isinstance(x, str) and x for x in identity)
                    or not ranges):
                measured_all = False
                page_events.append({"url": identity[0], "status": "unmeasured"})
                continue
            new_source = identity not in self.seen
            previous = self.seen.setdefault(identity, {"ranges": [], "evidence": set()})
            joined = merge_ranges(previous["ranges"] + ranges)
            added_chars = (sum(end - start for start, end in joined)
                           - sum(end - start for start, end in previous["ranges"]))
            evidence = {(e["start"], e["end"]) for e in page.get("evidence", [])}
            added_evidence = len(evidence - previous["evidence"])
            previous["ranges"] = joined
            previous["evidence"].update(evidence)
            made_progress |= new_source or added_chars > 0 or added_evidence > 0
            page_events.append({"url": identity[0], "snapshot_sha256": identity[1],
                                "checked_ranges": ranges, "new_source_version": new_source,
                                "new_checked_characters": added_chars,
                                "new_evidence_spans": added_evidence})
        if made_progress or not measured_all:
            self.streak = 0
        else:
            self.streak += 1
        should_stop = self.streak >= self.repeat_limit
        event = {"sequence": self.sequence, "pages": page_events,
                 "decision": "progress" if made_progress else "no_progress" if measured_all else "unmeasured",
                 "consecutive_no_progress": self.streak, "repeat_limit": self.repeat_limit,
                 "stop_reason": "no_progress" if should_stop else None}
        with self.log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(event, ensure_ascii=False) + "\n")
        return should_stop
