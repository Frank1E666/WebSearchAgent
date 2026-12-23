"""上下文管理：历史只追加，超过上限时一次性折叠旧轮次。

- 平时只在末尾追加消息，前缀不变，服务端的上下文缓存可以命中。
- 估算长度超过上限时，把旧轮次整体换成一份结构化进度：约束账本、证据、查过的词和读过的文档。
  证据按编号留在证据库里，折叠不会丢失原文，需要时用 recall 取回。
- 折叠由程序完成，不额外调用模型，也不会产生摘要幻觉。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


def estimate(text: str) -> int:
    """粗略估算 token 数：中文约 1.6 字一个，其他约 4 个字符一个。真实用量返回后会据此校正。"""
    cjk = len(re.findall(r"[\u3000-\u9fff\uff00-\uffef]", text))
    return int(cjk / 1.6 + (len(text) - cjk) / 4) + 4


@dataclass
class Turn:
    assistant: dict
    results: list[dict] = field(default_factory=list)  # {"role": "tool", ...} 或补充的 user 消息

    def messages(self) -> list[dict]:
        return [self.assistant, *self.results]


class Context:
    def __init__(self, system: str, task: str, limit: int, keep: int = 2):
        self.system, self.task, self.limit, self.keep = system, task, limit, keep
        self.state, self.turns, self.folded = "", [], 0
        self.scale = 1.0
        self._sent = 0

    def messages(self) -> list[dict]:
        user = f"{self.task}\n\n{self.state}" if self.state else self.task
        return [
            {"role": "system", "content": self.system},
            {"role": "user", "content": user},
            *(m for t in self.turns for m in t.messages()),
        ]

    def size(self) -> int:
        raw = sum(
            estimate(m.get("content") or "")
            + sum(estimate(json.dumps(c, ensure_ascii=False)) for c in m.get("tool_calls") or [])
            for m in self.messages()
        )
        self._sent = raw
        return int(raw * self.scale)

    def calibrate(self, actual: int) -> None:
        """用服务端返回的真实输入长度校正估算系数。"""
        if self._sent and actual:
            self.scale = 0.5 * self.scale + 0.5 * actual / self._sent

    def full(self) -> bool:
        return self.size() > self.limit and len(self.turns) > self.keep

    def fold(self, state: str) -> int:
        """保留最近几轮原文，其余轮次由 state 代替。返回折叠掉的轮数。"""
        n = max(0, len(self.turns) - self.keep)
        if n:
            self.turns, self.state = self.turns[n:], state
            self.folded += n
        return n
