"""Text helpers shared by the intelligence features (not a feature itself: the leading underscore hides it)."""

from __future__ import annotations

import re

STOPWORDS = frozenset(
    """
    a about above after again all also am an and any are as at be because been before being below between both but
    by can could did do does doing down during each few for from further had has have having he her here hers him
    his how i if in into is it its just me more most my no nor not of off on once only or other our out over own
    same she should so some such than that the their them then there these they this those through to too under
    until up very was we were what when where which while who whom why will with would you your yours
    meeting meetings said say says tell told talk talked talking discuss discussed discussing mention mentioned
    please give show list summarize summary
    """.split()
)

_WORD = re.compile(r"[\w'’-]+", re.UNICODE)
_CLOCK = re.compile(r"(\d{1,3}):([0-5]\d)(?::([0-5]\d))?")
CLOCK_PATTERN = r"\d{1,3}:[0-5]\d(?::[0-5]\d)?"


def parse_clock(text: str) -> int | None:
    """``m:ss`` or ``h:mm:ss`` to milliseconds; None when the text is not a clock time."""
    m = _CLOCK.fullmatch(text.strip())
    if not m:
        return None
    a, b, c = m.group(1), m.group(2), m.group(3)
    seconds = int(a) * 3600 + int(b) * 60 + int(c) if c is not None else int(a) * 60 + int(b)
    return seconds * 1000


def search_terms(text: str, limit: int = 12) -> list[str]:
    """Distinct content words of free text, in order: what a question is about."""
    seen: list[str] = []
    for token in _WORD.findall(text.casefold()):
        token = token.strip("'’-")
        if len(token) < 3 or token in STOPWORDS or token in seen:
            continue
        seen.append(token)
        if len(seen) >= limit:
            break
    return seen


def title_has_term(title: str, term: str) -> bool:
    """Whole-word match (longer terms also match as prefixes: ``renewal`` for ``renewals``), never inside a word."""
    return any(w == term or (len(term) >= 5 and w.startswith(term)) for w in _WORD.findall(title.casefold()))


def or_query(terms: list[str]) -> str | None:
    """FTS5 expression matching any term. Longer words match as prefixes so ``budgets`` finds ``budget``."""
    if not terms:
        return None
    parts = []
    for t in terms:
        quoted = '"' + t.replace('"', '""') + '"'
        parts.append(quoted + ("*" if len(t) >= 5 else ""))
    return " OR ".join(parts)


def clip(text: str, limit: int) -> str:
    """Cut at a line or word boundary near ``limit`` and mark the cut."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    boundary = max(cut.rfind("\n"), cut.rfind(" "))
    return (cut[:boundary] if boundary > limit * 0.6 else cut).rstrip() + " ..."


def like_pattern(text: str) -> str:
    """A ``LIKE ? ESCAPE '\\'`` pattern that contains ``text`` literally."""
    return "%" + text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
