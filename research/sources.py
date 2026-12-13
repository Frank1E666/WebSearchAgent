"""Immutable local libraries. Only the explicit fetch command downloads public READMEs."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "research_v1"
DEFAULT_CACHE = ROOT / "artifacts" / "my-lab"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def public_url(url):
    if not isinstance(url, str) or not url.startswith("https://") or re.search(r'[\s\\<>"\x00-\x1f]', url):
        return False
    try:
        parsed = urlsplit(url)
        return bool(parsed.hostname and "." in parsed.hostname and parsed.username is None
                    and parsed.port in (443, None) and not parsed.fragment)
    except ValueError:
        return False


@dataclass(frozen=True)
class Document:
    key: str
    title: str
    url: str
    text: str
    retrieved_at: str = ""
    kind: str = "supplied_snapshot"

    def __post_init__(self):
        if not re.fullmatch(r"[\w.-]{1,96}", self.key) or not public_url(self.url):
            raise ValueError("Expected a short document id and a public HTTPS source URL")
        if not self.text.strip() or not self.title.strip():
            raise ValueError("Empty document or title")

    @property
    def sha(self):
        return digest(self.text.encode("utf-8"))


def _pinned(path, sha):
    raw = path.read_bytes()
    if digest(raw) != sha:
        raise ValueError(f"Document hash mismatch: {path.name}")
    return raw.decode("utf-8")


def load_library(name="python", cache=DEFAULT_CACHE):
    # No import of the evaluation loader. The retriever never sees rubric/answer files.
    if name == "python":
        parent = ROOT / "data" / "web_reading_dev_v2"
        return [Document(p["source_id"], p["title"], p["url"],
                         _pinned(parent / p["text_path"], p["text_sha256"]),
                         p["retrieved_at"], "python_docs_text")
                for p in read_json(parent / "sources.json")["sources"]]
    if name == "frameworks":
        return [Document(p["id"], p["title"], p["url"],
                         _pinned(Path(cache) / p["path"], p["sha256"]),
                         p["retrieved_at"], "github_pinned_readme")
                for p in read_json(DATA / "frameworks.json")]
    # Supplied content only. No fetching or dereferencing paths from JSON.
    return [Document(d["id"], d["title"], d["url"], d["text"], d.get("retrieved_at", ""))
            for d in read_json(Path(name))]


def fetch_library(cache=DEFAULT_CACHE):
    """Explicit public-file download, without credentials or a search API."""
    cache = Path(cache)
    cache.mkdir(exist_ok=True, parents=True)
    for doc in read_json(DATA / "frameworks.json"):
        url = doc["download"]
        if not re.fullmatch(r"https://raw\.githubusercontent\.com/[\w.-]+/[\w.-]+/[0-9a-f]{40}/README.md", url):
            raise ValueError("Expected a pinned GitHub README")
        target = cache / (doc["id"] + ".md")
        if not target.exists():
            with urlopen(url, timeout=20) as response:
                raw = response.read(2_000_000)
            if digest(raw) != doc["sha256"]:
                raise ValueError(f"Downloaded bytes do not match {doc['id']}")
            with target.open("xb") as stream:
                stream.write(raw)
        _pinned(target, doc["sha256"])
