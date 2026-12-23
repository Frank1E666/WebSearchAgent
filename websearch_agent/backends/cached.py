"""缓存与回放：把搜索结果和网页存到本地目录。

record 模式先查缓存再请求，节省搜索次数。replay 模式只读缓存，用来离线重现一次真实联网运行。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from ..evidence import Document
from . import Backend, BackendError, Hit


class CachedBackend:
    def __init__(self, inner: Backend | None, directory: str | Path, mode: str = "record"):
        if mode not in ("record", "replay"):
            raise ValueError("mode 只能是 record 或 replay")
        self.inner, self.dir, self.mode, self.hits, self.misses = inner, Path(directory), mode, 0, 0
        self.dir.mkdir(parents=True, exist_ok=True)
        if inner is not None and hasattr(inner, "hint"):
            self.hint = inner.hint

    def _path(self, *key) -> Path:
        return self.dir / (hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:32] + ".json")

    async def _get(self, key: tuple, load, dump):
        path = self._path(*key)
        if path.exists():
            self.hits += 1
            return load(json.loads(path.read_text(encoding="utf-8"))["value"])
        if self.mode == "replay" or self.inner is None:
            raise BackendError("not_found", "回放目录里没有这条记录")
        self.misses += 1
        value = await (self.inner.search(*key[1:]) if key[0] == "search" else self.inner.fetch(key[1]))
        path.write_text(json.dumps({"key": key, "value": dump(value)}, ensure_ascii=False), encoding="utf-8")
        return value

    async def search(self, query: str, limit: int) -> list[Hit]:
        return await self._get(
            ("search", query, limit), lambda v: [Hit(**x) for x in v], lambda v: [asdict(x) for x in v]
        )

    async def fetch(self, doc: str) -> Document:
        return await self._get(("fetch", doc), lambda v: Document(**v), asdict)
