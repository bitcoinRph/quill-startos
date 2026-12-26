"""Deterministic repairs for a fresh draft. Never run these over a person's edits."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from ..util import clock
from ._text import parse_clock

_PLACEHOLDERS = {"someone", "somebody", "unassigned", "team", "everyone", "tbd"}
_OWNER = re.compile(r"^\*\*([^*:]+?)\*\*\s*:\s*(.*)$|^\*\*([^*:]+?):\*\*\s*(.*)$")
_CHECK = re.compile(r"^(\s*[-*+]\s+)\[([ xX])\]\s+(.*)$")
_TIME = r"\d+:\d+(?::\d+)?"
_LINKS = re.compile(rf"\[\s*({_TIME}(?:\s*,\s*{_TIME})*)\s*\]")
_DATE = re.compile(r"\(\s*due:?\s*(\d{4}-\d\d-\d\d)\s*\)|\b(\d{4}-\d\d-\d\d)\b", re.I)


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


def repair(reply: str, times: Iterable[int], marks: Iterable[int], *, years: set[str] | None = None
           ) -> tuple[str, list[dict[str, Any]]]:
    """Times are whole seconds, like the prompt. Keep duplicates: two speakers can start together."""
    starts = Counter(times)
    starts.update(marks)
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

    def date(match):
        value = match[1] or match[2]
        if years and value[:4] in years:
            return match[0]
        warn("date_removed", value)
        return "" if match[1] else value[5:]

    for number, original in enumerate(reply.splitlines(), 1):
        line = _DATE.sub(date, _LINKS.sub(links, original))
        if line != original:
            line = re.sub(r"(?<=\S) +(?=[.,;!?])|(?<=\S) +(?= )", "", line).rstrip()
        task = _CHECK.match(line)
        if task:
            owner, words = split_owner(task[3])
            if not owner:
                questions.append("- " + words)
                warn("no_owner", words)
                continue
            if task[2] != " ":
                warn("task_reopened", words)
                line = f"{task[1]}[ ] {task[3]}"
        lines.append(line)
    if questions:
        index = next((i for i, line in enumerate(lines) if line.strip().casefold() == "## open questions"), None)
        if index is None:
            if lines and lines[-1]:
                lines.append("")
            lines.extend(["## Open questions", *questions])
        else:
            lines[index + 1:index + 1] = questions
    return "\n".join(lines).strip(), warnings
