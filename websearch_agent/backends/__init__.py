"""检索后端。Agent 只依赖 Backend 接口，联网搜索和本地语料可以互换。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..evidence import Document


@dataclass(frozen=True)
class Hit:
    doc: str
    title: str
    url: str
    snippet: str


class BackendError(RuntimeError):
    """kind 取 timeout、rate_limit、not_found、blocked、server，工具层据此决定重试还是换来源。"""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail[:200]}")
        self.kind, self.detail = kind, detail


class Backend(Protocol):
    async def search(self, query: str, limit: int) -> list[Hit]: ...

    async def fetch(self, doc: str) -> Document: ...
