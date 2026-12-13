"""A narrow, deterministic two-source reader. Only the question and visible cards enter."""
from dataclasses import dataclass
import re
import string
import unicodedata


@dataclass(frozen=True)
class Comparison:
    kind: str
    latest: bool
    names: tuple[str, str]


@dataclass(frozen=True)
class Card:
    title: str
    text: str


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    stripped = "".join(c for c in text if c not in string.punctuation)
    return " ".join(re.sub(r"\b(a|an|the)\b", " ", stripped).split())


_PREFIX = re.compile(
    r"^(?:(who was born|who died|which (?:film|movie) (?:came out|was released)) "
    r"(first|earlier|later|last|more recently)|who (?:is|was) (older|younger))"
    r"[\s,:]+(.+?)\s*\?$", re.I)


def parse(question):
    match = _PREFIX.fullmatch(question.strip())
    if not match:
        return None
    subject, order, age, choices = match.groups()
    names = [s.strip(' ,"“”') for s in re.split(r"\s+or\s+", choices, flags=re.I)]
    if len(names) != 2 or not all(map(normalize, names)) or normalize(names[0]) == normalize(names[1]):
        return None
    kind = ("birth" if age or subject.lower() == "who was born"
            else "death" if subject.lower() == "who died" else "release")
    return Comparison(kind, (age or order).lower() in ("younger", "later", "last", "more recently"),
                      tuple(names))


_YEAR = r"\b([12][0-9]{3})\b"
_LIFE = re.compile(r"\([^()]{0,50}?" + _YEAR + r"\s*[-–—]\s*[^()]{0,36}?" + _YEAR + r"\s*\)")
_EVENT = {
    "birth": re.compile(r"\bborn\b[^\d.!?()]{0,25}(?:\d{1,2}\D{1,18})?" + _YEAR, re.I),
    "death": re.compile(r"\bdied\b[^\d.!?()]{0,25}(?:\d{1,2}\D{1,18})?" + _YEAR, re.I),
    "release": re.compile(r"\b(?:(?:is|was) (?:an? )?|(?:first )?released (?:in |on )?)"
                          + _YEAR + r"(?=[^.!?\n]{0,85}\b(?:film|movie)\b)", re.I),
}


def _date(text, kind):
    if kind != "release":
        life = _LIFE.search(text)
        if life:
            return life.span(1 if kind == "birth" else 2)
    match = _EVENT[kind].search(text)
    if match:
        return match.span(1)


def _find(name, kind, cards):
    key = normalize(name)
    exact = [i for i, c in enumerate(cards) if normalize(c.title) == key]
    candidates = exact or [i for i, c in enumerate(cards)
                           if normalize(re.sub(r"\s*\([^()]+\)$", "", c.title)) == key]
    if not candidates:
        return "missing_title"
    if len({cards[i].title for i in candidates}) != 1:
        return "ambiguous_title"
    for i in candidates:
        span = _date(cards[i].text, kind)
        if span:
            return i, *span
    return "missing_date"


def answer(task, cards):
    """Each reference is a card index and half-open year offsets within that card."""
    refs, years = [], []
    for name in task.names:
        ref = _find(name, task.kind, cards)
        if isinstance(ref, str):
            return {"abstain": ref}
        i, a, b = ref
        refs.append(list(ref))
        years.append(int(cards[i].text[a:b]))
    if years[0] == years[1]:
        return {"abstain": "same_year"}
    if cards[refs[0][0]].title == cards[refs[1][0]].title:
        return {"abstain": "ambiguous_title"}
    return {"pick": int((years[0] < years[1]) == task.latest), "refs": refs}
