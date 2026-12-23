"""任务内的内存缓存：并行的几次尝试搜索相同的词或打开同一网页时，只真正请求一次。"""

from __future__ import annotations

import asyncio

from ..evidence import Document
from . import Backend, Hit


class MemoBackend:
    def __init__(self, inner: Backend):
        self.inner, self._jobs = inner, {}

    async def _once(self, key: tuple, start):
        if key not in self._jobs:
            self._jobs[key] = asyncio.ensure_future(start())
        job = self._jobs[key]
        try:
            return await asyncio.shield(job)  # 某一次尝试被取消时，不影响正在等同一结果的其他尝试
        except Exception:
            self._jobs.pop(key, None)  # 失败的请求不缓存，下次可以重试
            raise

    async def search(self, query: str, limit: int) -> list[Hit]:
        return await self._once(("search", query, limit), lambda: self.inner.search(query, limit))

    async def fetch(self, doc: str) -> Document:
        return await self._once(("fetch", doc), lambda: self.inner.fetch(doc))
