"""计算策略代码的哈希，用来证明测试期间没有改动。"""

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def digest() -> str:
    h = hashlib.sha256()
    for p in sorted((ROOT / "websearch_agent").rglob("*.py")) + [
        ROOT / "evals" / "baseline.py",
        ROOT / "evals" / "data.py",
    ]:
        h.update(p.relative_to(ROOT).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


if __name__ == "__main__":
    print(digest())
