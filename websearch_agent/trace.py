"""链路追踪：每次运行写一份 JSONL，记录规划、每次模型请求、工具调用、压缩和核验。

字段命名参照 OpenTelemetry 的 GenAI 约定。on_event 用来把同样的事件实时推给前端。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


class Tracer:
    def __init__(self, path: Path | None = None, on_event: Callable[[dict], None] | None = None):
        self.trace_id, self.path, self.on_event = uuid.uuid4().hex, path, on_event
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def event(self, name: str, **attrs) -> dict:
        row = {
            "trace_id": self.trace_id,
            "span_id": uuid.uuid4().hex[:16],
            "name": name,
            "time": round(time.time(), 3),
            **attrs,
        }
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        if self.on_event:
            self.on_event(row)
        return row

    @contextmanager
    def span(self, name: str, **attrs) -> Iterator[dict]:
        """记录一段操作的耗时和结果。代码块可以往 extra 里补充属性，抛出异常时记为 error。"""
        start, extra = time.monotonic(), {}
        try:
            yield extra
        except BaseException as error:
            self.event(
                name,
                **attrs,
                **extra,
                status="error",
                error=f"{type(error).__name__}: {error}"[:300],
                ms=round((time.monotonic() - start) * 1000),
            )
            raise
        status = extra.pop("status", "ok")
        self.event(name, **attrs, **extra, status=status, ms=round((time.monotonic() - start) * 1000))
