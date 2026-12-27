"""Deterministic repairs for a fresh draft. Never run these over a person's edits."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from ..util import clock
from ._text import parse_clock

_PLACEHOLDERS = {"someone", "somebody", "unassigned", "team", "everyone", "tbd"}
_OWNER = re.compile(r"^\*\*([^*:]+?)\*\*\s*:\s*(.*)$|^\*\*([^*:]+?):\*\*\s*(.*)$")
_CHECK = re.compile(r"^(\s*[-*+]\s+)\[([ xX])\]\s+(.*)$")
_TIME = r"\d+:\d+(?::\d+)?"
_LINKS = re.compile(rf"\[\s*({_TIME}(?:\s*,\s*{_TIME})*)\s*\]")
_DATE = re.compile(r"\(\s*due:?\s*(\d{4}-\d\d-\d\d)\s*\)|(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)", re.I)


def split_owner(body: str) -> tuple[str | None, str]:
    match = _OWNER.match(body)
    if match:
        name = (match[1] or match[3]).strip()
        task = (match[2] if match[1] else match[4]).strip()
        return (None if name.casefold() in _PLACEHOLDERS else name), task
    name, colon, task = body.partition(":")
    if colon and name.strip().casefold() in _PLACEHOLDERS:
        return None, task.strip()
    return None, body


def source_dates(*sources: str) -> set[str]:
    return {m[1] or m[2] for source in sources for m in _DATE.finditer(source)}


def remove_unsupported_dates(text: str, dates: set[str], warn: Callable[[str, str], None] | None = None,
                             *, derive_due: bool = False) -> str:
    def date(match):
        value = match[1] or match[2]
        if value in dates and not (derive_due and match[1]):
            return match[0]
        if warn:
            warn("date_removed", value)
        return "" if match[1] else "[check date]"

    return _DATE.sub(date, text)


def repair(reply: str, times: Iterable[int], marks: Iterable[int], *, dates: set[str] | None = None,
           people: Iterable[str] = (), derive_due: bool = False
           ) -> tuple[str, list[dict[str, Any]]]:
    """Times are whole seconds, like the prompt. Keep duplicates: two speakers can start together."""
    starts = Counter(times)
    starts.update(marks)
    names = {alias.casefold() for p in people if p.strip() for alias in (p.strip(), p.split()[0])}
    names -= _PLACEHOLDERS | {"note", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
    moved_indent = None
    warnings = []
    lines, questions = [], []

    def warn(kind, detail, **extra):
        warnings.append({"kind": kind, "line": number, "detail": detail, **extra})

    def links(match):
        fixed = []
        for raw in match[1].split(","):
            raw = raw.strip()
            ms = parse_clock(raw)
            if ms is None:
                warn("unknown_time", raw)
                continue
            sec = ms // 1000
            if sec not in starts:
                nearby = [t for t in range(sec - 2, sec + 3) if t in starts]
                if len(nearby) != 1 or starts[nearby[0]] != 1:
                    warn("unknown_time", raw)
                    continue
                sec = nearby[0]
                warn("time_moved", raw, to=clock(sec * 1000, True))
            fixed.append(f"[{clock(sec * 1000, True)}]")
        return " ".join(fixed)

    for number, original in enumerate(reply.splitlines(), 1):
        line = remove_unsupported_dates(_LINKS.sub(links, original), dates or set(), warn,
                                        derive_due=derive_due and bool(_LINKS.search(original)))
        if line != original:
            line = re.sub(r"(?<=\S) +(?=[.,;!?])|(?<=\S) +(?= )", "", line).rstrip()
        indent = len(original) - len(original.lstrip())
        if moved_indent is not None:
            if not line.strip() or indent > moved_indent:
                questions.append((number, line[moved_indent:]))
                continue
            moved_indent = None
        task = _CHECK.match(line)
        if task:
            owner, words = split_owner(task[3])
            name, colon, rest = task[3].partition(":")
            if not owner and colon and name.strip().casefold() in names:
                owner, words = name.strip(), rest.strip()
                line = f"{task[1]}[ ] **{owner}**: {words}"
            if not owner:
                moved_indent = indent
                questions.append((number, "- " + words))
                warn("no_owner", words)
                continue
            if task[2] != " ":
                warn("task_reopened", words)
                line = re.sub(r"\[[xX]\]", "[ ]", line, count=1)
        lines.append((number, line))
    if questions:
        index = next((i for i, (_, line) in enumerate(lines) if line.strip().casefold() == "## open questions"), None)
        if index is None:
            if lines and lines[-1][1]:
                lines.append((0, ""))
            lines.extend([(0, "## Open questions"), *questions])
        else:
            lines[index + 1:index + 1] = questions
    text = "\n".join(line for _, line in lines)
    leading = len(text) - len(text.lstrip())
    offset = text.count('\n', 0, leading)
    positions = {old: i - offset for i, (old, _) in enumerate(lines, 1)}
    text = text.strip()
    last = text.count('\n') + 1
    for issue in warnings:
        issue['line'] = max(1, min(last, positions[issue['line']]))
    return text, warnings


def remaining_repairs(previous: str, edited: str, warnings: list[dict]) -> list[dict]:
    """Keep repair history on intact lines. Content warnings are always recomputed."""
    old, new = previous.split('\n'), edited.split('\n')
    positions = defaultdict(list)
    for number, line in enumerate(new, 1):
        positions[line].append(number)
    kept = []
    for issue in warnings:
        if issue['kind'] not in {'time_moved', 'unknown_time', 'date_removed', 'task_reopened', 'no_owner'}:
            continue
        i = issue['line'] - 1
        matches = positions.get(old[i], [])
        if len(matches) == 1:
            kept.append({**issue, 'line': matches[0]})
        elif i < len(new) and (old[i] == new[i] or (issue['kind'] == 'unknown_time' and
                              new[i].startswith(old[i]) and not _LINKS.search(new[i]))):
            kept.append(issue)
    return kept
