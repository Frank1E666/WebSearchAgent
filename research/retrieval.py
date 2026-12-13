"""Fixed PageReader windows, document-frequency ranking and exact extractive cards."""
from collections import Counter
from dataclasses import dataclass
from math import log
from pathlib import Path
import re

from page_reader import PageReader, ReadConfig
from .sources import Document

STRATEGIES = ("legacy", "flat", "plan", "adaptive")
SOURCE_STRATEGIES = ("titles", "linked", "named_first")
CHUNK_UNITS = 3072
OVERLAP = 256
CARD_CHARS = 520
_STOP = set("of the in to as and on by for a an from with at is it do what are how does can this".split())


def terms(text):
    words = re.findall(r"[a-z][a-z0-9_]*|[0-9]+|[\u4e00-\u9fff]+", text.casefold())
    tokens = []
    for word in words:
        if word[0] >= "\u4e00":
            tokens.extend(word[i:i+2] for i in range(len(word)-1))
        elif word not in _STOP and len(word) > 1:
            tokens.append(word)
    return tokens


def split_goals(question, limit=5):
    parts = re.split(r"(?<=[?？;；])\s*|\n+", question.strip())
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) > limit:
        parts[limit-1:] = [" ".join(parts[limit-1:])]
    return parts


def title_pattern(title):
    """Match a name verbatim with whitespace flexibility and optional final disambiguator."""
    label = re.sub(r"\s+\([^()]+\)$", "", title).strip()
    if not any(len(t) > 2 or t[0] >= "\u4e00" for t in terms(label)):
        return None
    phrase = r"\s+".join(re.escape(w) for w in label.split())
    if re.search(r"[\u4e00-\u9fff]", label):
        return re.compile(phrase, re.I)
    return re.compile(r"(?<!\w)" + phrase + r"(?!\w)", re.I)


@dataclass(frozen=True)
class Chunk:
    doc: Document
    start: int
    end: int
    words: Counter

    @property
    def key(self):
        return self.doc.key, self.start

    @property
    def text(self):
        return self.doc.text[self.start:self.end]


def segments(text):
    """Return numbered contiguous choices, ending at text boundaries when possible."""
    breaks = [m.end() for m in re.finditer(r"\n\n+|[.?!。！？](?:\s+|$)|\n", text)]
    out, start = [], 0
    while start < len(text):
        end = min(start + CARD_CHARS, len(text))
        if end < len(text):
            end = max((i for i in breaks if start + CARD_CHARS // 2 < i <= end), default=end)
        if text[start:end].strip():
            out.append((start, end))
        start = end
    return out


class Index:
    def __init__(self, documents=()):
        self.documents = {}
        self.chunks = []
        self.df = Counter()
        self.lengths = {}
        self.names = {}
        self.total = 0
        self.reader = PageReader(lambda s: len(s.encode("utf-8")), None, Path("."),
                                 ReadConfig(max_input_units=CHUNK_UNITS, overlap_chars=OVERLAP))
        for doc in documents:
            self.add(doc)

    def add(self, doc):
        if doc.key in self.documents:
            raise ValueError("Duplicate document id")
        if any(d.url == doc.url or d.sha == doc.sha for d in self.documents.values()):
            return False
        self.documents[doc.key] = doc
        self.names[doc.key] = title_pattern(doc.title)
        for row in self.reader.split("", doc.text):
            start, end = row["start"], row["end"]
            text = doc.text[start:end]
            if not text.strip():
                continue
            words = Counter(terms(text))
            chunk = Chunk(doc, start, end, words)
            self.chunks.append(chunk)
            self.df.update(words.keys())
            self.lengths[chunk.key] = sum(words.values())
            self.total += self.lengths[chunk.key]
        return True

    def weights(self, query):
        return {word: log((len(self.chunks) + 1) / (self.df[word] + .5))
                for word in dict.fromkeys(terms(query)) if self.df[word]}

    def rank(self, query, seen, *, legacy=False, covered=(), bonus=None):
        candidates = [c for c in self.chunks if c.key not in seen]
        if legacy:
            # Reproduce page_reader.py's inner relevance function across the library.
            keywords = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]", query.lower()))
            def score(c):
                text = c.text.lower()
                return sum(term in text for term in keywords)
        else:
            weights = self.weights(query)
            if not weights and not bonus:
                return []
            mean = self.total / len(self.chunks) if self.total else 1

            def score(c):
                norm = 1.2 * (.25 + .75 * self.lengths[c.key] / mean)
                lexical = sum(idf * (0.45 if word in covered else 1) *
                              (c.words[word] * 2.2 / (c.words[word] + norm))
                              for word, idf in weights.items() if word in c.words)
                return lexical + (bonus.get(c.doc.key, 0) if bonus else 0)
        ranked = [(score(c), c) for c in candidates]
        return sorted(((n, c) for n, c in ranked if n > 0), key=lambda x: -x[0])

    def next_read(self, query, strategy, seen, history, covered=()):
        """All entry points use this selection, including the independent multi-hop test."""
        bonus, edges = {}, {}
        if strategy in SOURCE_STRATEGIES:
            query_terms = set(terms(query))
            documents_read = {c.doc.key for c in history}
            follow = strategy == "linked" or (strategy == "named_first" and not any(
                name and k not in documents_read and name.search(query) for k, name in self.names.items()))
            for key, pattern in self.names.items():
                if not pattern or key in documents_read:
                    continue
                title = set(terms(self.documents[key].title))
                # One full name is a stronger signal than a few shared title tokens.
                bonus[key] = 2 * len(query_terms & title) / len(title) if title else 0
                if pattern.search(query):
                    bonus[key] += 6
                elif follow:
                    for read in reversed(history):
                        if match := pattern.search(read.text):
                            bonus[key] += 6
                            edges[key] = {"source": read.doc.key, "target": key, "name": match.group(),
                                          "start": read.start + match.start(), "end": read.start + match.end()}
                            break
        ranked = self.rank(query, seen, legacy=strategy == "legacy",
                           covered=covered if strategy == "adaptive" else (), bonus=bonus)
        if not ranked:
            return None, None
        chunk = ranked[0][1]
        return chunk, edges.get(chunk.doc.key)

    def fixed_excerpt(self, query, chunk):
        """Initial non-overlapping extraction for frozen-window diagnostics."""
        weights = self.weights(query)
        text = chunk.text
        spans = segments(text)
        def value(span):
            words = set(terms(text[slice(*span)]))
            return sum(w for term, w in weights.items() if term in words)
        return max(spans, key=value)

    def excerpt(self, query, chunk, limit=CARD_CHARS):
        """Slide a fixed-size card around the highest concentration of query terms.

        A method name often precedes its explanation. Place an isolated match in
        the first quarter of a card; prefer nearby, distinct query terms.
        """
        text = chunk.text
        if len(text) <= limit:
            return 0, len(text)
        weights = self.weights(query)
        matches = [(m.start(), word) for m in
                   re.finditer(r"[a-zA-Z][a-zA-Z0-9_]*|[0-9]+|(?=([\u4e00-\u9fff]{2}))", text)
                   if (word := (m[0] or m[1]).casefold()) in weights]
        starts = [0, len(text)-limit]
        for pos, _ in matches:
            starts.append(max(0, min(pos-limit//4, len(text)-limit)))

        def value(start):
            best = {}
            for pos, word in matches:
                if start <= pos and pos+len(word) <= start+limit:
                    distance = abs(pos-start-limit//4)
                    best[word] = max(best.get(word, 0), weights[word] * (1-.4*distance/limit))
            return sum(best.values())

        start = max(dict.fromkeys(starts), key=value)
        return start, start + limit
