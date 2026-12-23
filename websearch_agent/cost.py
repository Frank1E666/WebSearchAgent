"""模型价格、用量记账和费用上限。

费用按阿里云百炼 2026-12-22 公布的单价估算，单位是元每百万 token。分档按单次请求的输入长度决定。
命中上下文缓存的输入按输入单价的 20% 计。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# 模型名 -> [(输入上限, 输入单价, 输出单价), ...]
PRICES: dict[str, list[tuple[int, float, float]]] = {
    "qwen3.7-flash": [(32_000, 0.2, 0.8), (256_000, 0.6, 2.4), (1_000_000, 1.2, 4.8)],
    "qwen3.5-flash": [(128_000, 0.2, 2.0), (256_000, 0.8, 8.0), (1_000_000, 1.2, 12.0)],
    "qwen3.8-flash": [(1_000_000, 0.8, 2.7)],
    "qwen3.5-plus": [(128_000, 0.8, 4.8), (256_000, 2.0, 12.0), (1_000_000, 4.0, 24.0)],
    "qwen4-max": [(1_000_000, 10.0, 30.0)],
}
CACHE_DISCOUNT = 0.2


class BudgetExceeded(RuntimeError):
    """费用达到上限，不再发出新的付费请求。"""


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(*(a + b for a, b in zip(self.astuple(), other.astuple(), strict=True)))

    def astuple(self) -> tuple[int, int, int, int]:
        return self.input_tokens, self.output_tokens, self.cached_tokens, self.reasoning_tokens


def price(model: str, usage: Usage) -> float:
    """返回一次请求的费用，单位元。没有登记价格的模型直接报错，避免漏记。"""
    if model not in PRICES:
        raise KeyError(f"没有登记 {model} 的价格")
    tiers = PRICES[model]
    _, pin, pout = next((t for t in tiers if usage.input_tokens <= t[0]), tiers[-1])
    fresh = usage.input_tokens - usage.cached_tokens
    return (fresh * pin + usage.cached_tokens * pin * CACHE_DISCOUNT + usage.output_tokens * pout) / 1e6


class CostLedger:
    """追加写的费用流水。多个进程可以共用同一个文件，每次检查前都会读入别的进程新写的记录，合计达到上限就拒绝新请求。"""

    def __init__(self, path: str | Path | None = None, limit_yuan: float | None = None):
        self.path = Path(path) if path else None
        self.limit, self.total, self._offset = limit_yuan, 0.0, 0
        self._lock = threading.Lock()
        self._sync()

    def _sync(self) -> None:
        if not self.path or not self.path.exists():
            return
        with self.path.open("rb") as f:
            f.seek(self._offset)
            data = f.read()
        data = data[: data.rfind(b"\n") + 1]  # 末尾没写完的一行留到下次
        self._offset += len(data)
        self.total += sum(json.loads(line)["yuan"] for line in data.splitlines())

    def check(self) -> None:
        with self._lock:
            self._sync()
        if self.limit is not None and self.total >= self.limit:
            raise BudgetExceeded(f"累计费用 {self.total:.2f} 元，已达到上限 {self.limit:.2f} 元")

    def add(self, model: str, usage: Usage, **tags) -> float:
        yuan = price(model, usage)
        with self._lock:
            if not self.path:
                self.total += yuan
                return yuan
            self.path.parent.mkdir(parents=True, exist_ok=True)
            row = dict(t=round(time.time(), 1), model=model, yuan=round(yuan, 6), usage=usage.astuple(), **tags)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            self._sync()
        return yuan
