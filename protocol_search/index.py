"""Local section search for the RFC Editor's UTF-8 text format. No SDK needed."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).parent
HEADING = re.compile(r"^(?:Appendix )?(\d+|[A-Z])((?:\.\d+)*)\. +(.+)$", re.M)
END = re.compile(r"^(?:Contributors|Acknowledgments|Index|Authors?'s? Addresses?)$", re.M)
TERM = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*")
STOP = frozenset("a an the of in to by at or and with on it is if for as be this that from".split())


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    text: str
    start: int
    sha256: str

    @property
    def url(self):
        number, section = self.key.split("#")
        kind = "section" if section[0].isdigit() else "appendix"
        return f"https://www.rfc-editor.org/rfc/rfc{number}.html#{kind}-{section}"


def sections(number, raw, expected):
    sha = hashlib.sha256(raw).hexdigest()
    if sha != expected:
        raise ValueError(f"RFC {number}: snapshot hash mismatch")
    # EvidenceStore counts the leading BOM in the unmodified UTF-8 snapshot.
    text = raw.decode("utf-8")
    headings = list(HEADING.finditer(text))
    for i, h in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        stop = END.search(text, h.end(), end)
        body = text[h.start():stop.start() if stop else end].rstrip()
        if h[3] in {"References", "Normative References", "Informative References"} or "\n" not in body:
            continue
        yield Section(f"{number}#{h[1]}{h[2]}", h[3], body, h.start(), sha)


def load_sections(cache):
    manifest = json.loads((ROOT / "sources.json").read_text("utf-8"))
    for number, sha in manifest.items():
        yield from sections(number, (cache / f"rfc{number}.txt").read_bytes(), sha)


def tokens(text):
    return [t for t in TERM.findall(text.lower()) if t not in STOP]


def expand(question, glossary):
    # Longest phrase wins at each character, e.g. 连接标识符 before 连接.
    mapping = []
    i = 0
    while i < len(question):
        for phrase, en in glossary:
            if question.startswith(phrase, i):
                mapping.append((phrase, en))
                i += len(phrase)
                break
        else:
            i += 1
    return mapping


class Index:
    """Section BM25 with optional title boost and Chinese query expansion."""
    def __init__(self, docs):
        self.docs = list(docs)
        self.postings = defaultdict(list)
        raw_glossary = (ROOT / "glossary.tsv").read_text("utf-8")
        self.glossary = sorted((line.split("\t") for line in raw_glossary.splitlines()),
                               key=lambda p: -len(p[0]))
        counts = [Counter(tokens(d.text)) for d in self.docs]
        avg = sum(c.total() for c in counts) / len(counts)
        for idx, (doc, counts_i) in enumerate(zip(self.docs, counts)):
            title = set(tokens(doc.title))
            norm = 1.2 * (0.25 + 0.75 * counts_i.total() / avg)
            for term, tf in counts_i.items():
                self.postings[term].append((idx, 2.2 * tf / (tf + norm), term in title))
        self.idf = {t: math.log((len(counts) + 1) / (len(items) + 0.5))
                    for t, items in self.postings.items()}

    def search(self, question, mode="protocol", limit=5):
        if mode not in ("bm25", "title", "protocol"):
            raise ValueError("unknown ranking mode")
        weights = {}
        if mode == "protocol":
            for _, en in expand(question, self.glossary):
                for t in tokens(en):
                    weights[t] = 0.78
        weights.update(dict.fromkeys(tokens(question), 1.0))
        scores = defaultdict(float)
        for term, weight in weights.items():
            for i, bm25, title in self.postings.get(term, ()):
                boost = 1.35 if title and mode != "bm25" else 0
                scores[i] += self.idf[term] * weight * (bm25 + boost)
        top = sorted(scores, key=lambda i: (-scores[i], i))[:limit]
        return [self.docs[i] for i in top]
