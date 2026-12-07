"""Reuse a task's inspected snapshot without claiming a new goal was evaluated."""
from copy import deepcopy
import json


class ReadReuse:
    def __init__(self):
        self.pages = {}

    def execute_visit(self, arguments, execute):
        requested = arguments["url"]
        urls = [requested] if isinstance(requested, str) else requested
        reused = [url for url in urls if url in self.pages]
        fresh = list(dict.fromkeys(url for url in urls if url not in self.pages))
        returned = {}
        raw = None
        if fresh:
            actual = {**arguments, "url": fresh[0] if len(fresh) == 1 else fresh}
            raw = execute(actual)
            payload = json.loads(raw)
            if payload.get("status") == "invalid_request":
                return raw, False
            pages = payload.get("pages", [payload])
            for page in pages:
                url = page.get("url")
                if url is None and len(fresh) == 1:
                    url = fresh[0]  # A failed read may omit the URL; never cache it.
                returned[url] = page
                if page.get("status") in {"partial", "complete"} and page.get("coverage", {}).get("processed_chunks"):
                    self.pages[url] = deepcopy(page)
        if not reused:
            return raw, False  # First read and its exact payload are unchanged.
        pages = [deepcopy(self.pages[url] if url in reused else returned[url]) for url in urls]
        result = pages[0] if isinstance(requested, str) else {"pages": pages}
        result["read_reuse"] = {
            "policy": "one_inspected_snapshot_per_url_per_task",
            "reused_urls": reused, "fresh_urls": fresh,
            "requested_goal": arguments["goal"],
            "new_reader_calls_for_reused_urls": 0,
            "note": "Reused the earlier evidence and coverage under its original goal. "
                    "No new extraction was performed for a changed goal. Unread text stays unread. "
                    "Answer the original question from returned evidence, or abstain if it is insufficient.",
        }
        return json.dumps(result, ensure_ascii=False), not fresh
