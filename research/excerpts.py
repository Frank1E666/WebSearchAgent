"""Allocate an extractive character budget after retrieval. Never read labels or split metadata."""
from bisect import bisect_right
from collections import defaultdict
import re

from .retrieval import CARD_CHARS, terms, title_pattern

POLICIES = {
    "sliding": "原滑窗", "lead": "固定前缀", "lead_share": "前缀借额", "transfer": "滑窗借额",
    "boundary": "按句连续", "dynamic": "按句调配", "multi": "跨窗多片段",
    "equal_multi": "均分多片段", "blocks": "定长块调配", "matched": "逐题等额",
    "local": "长文保留邻文", "old_multi": "原分句多片段",
}

# Coordinates always address the original string. No inserted ellipses or normalization.
_END = r"""[。！？]+[”’」』]*|[.!?]+["')’”\]]*(?=\s|$%s)|\n+"""
_BREAK = re.compile(_END % "|[A-Z][a-z]")
_SPACED = re.compile(_END % "")
_ABBR = re.compile(r"\b(?:Mr|Mrs|Dr|Prof|St|Jr|Sr|Ms|vs|etc|[A-Z]|[A-Za-z]\.[A-Za-z])\.$")


def intervals(text, blocks=False, *, spaced_only=False):
    if blocks:
        ends = range(96, len(text), 96)
    else:
        pattern = _SPACED if spaced_only else _BREAK
        ends = (m.end() for m in pattern.finditer(text)
                if m[0] != "." or not _ABBR.search(text[max(0, m.end()-8):m.end()]))
    start = 0
    for end in (*ends, len(text)):
        value = text[start:end]
        if value.strip():
            yield end - len(value.lstrip()), start + len(value.rstrip())
        start = end


def _frontier(options):
    """Keep only a strictly better utility as cost increases within a DP state."""
    best = -float("inf")
    for size, score, spans in sorted(options, key=lambda item: (item[0], -item[1], item[2])):
        if score > best:
            yield size, score, spans
            best = score


def _menu(units, budget, parts):
    # Group by number of spans and whether the last unit was kept. Only in the
    # latter case can the next unit extend the last quote, paying intervening whitespace.
    states = {(0, False): [(0, 0, ())]}
    for a, b, value in units:
        next_states = defaultdict(list)
        for (count, extend), choices in states.items():
            next_states[count, False].extend(choices)
            if not extend and count == parts:
                continue
            dest = next_states[count + int(not extend), True]
            for used, score, spans in choices:
                cost = b - (spans[-1][1] if extend else a)
                if used + cost > budget:
                    break
                if extend:
                    new = (*spans[:-1], (spans[-1][0], b))
                else:
                    new = (*spans, (a, b))
                dest.append((used + cost, score + value - (0.35 if count and not extend else 0), new))
        states = {k: list(_frontier(v)) for k, v in next_states.items() if v}
    return list(_frontier(entry for (n, _), choices in states.items() if n for entry in choices))


def _joint(left, right, budget):
    # Both menus are Pareto frontiers, sorted by length and increasing utility.
    lengths = [n for n, _, _ in right]
    best = None
    for n, score, spans in left:
        j = bisect_right(lengths, budget - n) - 1
        if j < 0:
            break
        cost, value, other = right[j]
        key = (score + value, -len(spans)-len(other), -n-cost)
        if best is None or key > best[0]:
            best = key, (spans, other)
    return best[1]


class Pair:
    """One or two (query, Chunk) pairs. Caches are scoped to this reading only."""

    def __init__(self, index, reads):
        if not 1 <= len(reads) <= 2:
            raise ValueError("Select excerpts for one or two windows at a time")
        self.index = index
        self.reads = reads
        self.sizes = [len(c.text) for _, c in reads]
        self.units = {}
        self.menus = {}

    def _units(self, pos, split):
        query, chunk = self.reads[pos]
        weights = self.index.weights(query)
        peer = self.reads[1-pos][1] if len(self.reads) == 2 else None
        name = title_pattern(peer.doc.title) if peer and peer.doc.key != chunk.doc.key else None
        text = chunk.text
        for i, (a, b) in enumerate(intervals(text, split == "blocks", spaced_only=split == "spaced")):
            sentence = text[a:b]
            lexical = sum(weights.get(t, 0) for t in dict.fromkeys(terms(sentence)))
            # Introductory context helps identify an entity. A literal reference
            # to the other selected source can explain why these sources are linked.
            lead = 3.0 / (i+1) if chunk.start == 0 else 0
            bridge = 3.0 if name and name.search(sentence) else 0
            yield a, b, 0.25 + lexical + lead + bridge

    def _sliding(self, pos, size):
        query, chunk = self.reads[pos]
        a, b = self.index.excerpt(query, chunk, size)
        return ((a, b),)

    def _choices(self, pos, limit, capacity, parts, split):
        key = pos, split
        if key not in self.units:
            self.units[key] = list(self._units(pos, split))
        cache_key = key, capacity, parts, limit
        if cache_key not in self.menus:
            options = _menu(self.units[key], capacity, parts)
            # An unbroken line may exceed the entire budget. Guarantee one
            # excerpt per window even if no complete sentence fits its share.
            if not options or options[0][0] > limit:
                options.insert(0, (limit, 0, self._sliding(pos, limit)))
            self.menus[cache_key] = options
        return self.menus[cache_key]

    def select(self, policy, limit=CARD_CHARS, *, parts=None):
        if policy not in POLICIES or limit < 1:
            raise ValueError("Invalid excerpt policy or character budget")
        sizes = self.sizes
        caps = [min(n, limit) for n in sizes]
        if policy in ("transfer", "lead_share") and len(sizes) == 2:
            caps = [min(n, 2*limit-caps[1-i]) for i, n in enumerate(sizes)]
        if policy in ("lead", "lead_share"):
            return tuple(((0, n),) for n in caps)
        if policy in ("sliding", "transfer") or (policy == "local" and max(sizes) > 2*limit):
            return tuple(self._sliding(i, n) for i, n in enumerate(caps))
        if parts is None:
            parts = 1 if policy in ("boundary", "dynamic") else 2
        if parts not in (1, 2, 3):
            raise ValueError("Use one, two or three fragments")
        fixed = policy in ("boundary", "equal_multi") or len(sizes) == 1
        budget = sum(caps) if policy == "matched" else len(sizes)*limit
        capacity = limit if fixed else budget
        split = {"blocks": "blocks", "old_multi": "spaced"}.get(policy, "sentences")
        menus = [self._choices(i, limit, capacity, parts, split)
                 for i in range(len(sizes))]
        if fixed:
            return tuple(m[-1][2] for m in menus)
        return _joint(*menus, budget)


def select_excerpts(index, reads, policy):
    """Pair adjacent reads. A last unpaired window gets its own fixed share."""
    for i in range(0, len(reads), 2):
        yield from Pair(index, reads[i:i+2]).select(policy)
