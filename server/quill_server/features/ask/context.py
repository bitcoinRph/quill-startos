"""What Ask Quill shows the model: deterministic retrieval within a fixed character budget, and citations.

Same question and same data give the same context, byte for byte, so retrieval is testable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from ...state import AppState
from ...util import clock
from .._prompts import NO_CONTEXT
from .._text import CLOCK_PATTERN, clip, or_query, parse_clock, search_terms, title_has_term

BUDGET = 24_000  # characters of context: the contract's rule
GAP = "[...]"
GAP_RESERVE = 400  # room for the gap markers a reduced transcript needs
MAX_LINE = 2000
EDGE = BUDGET // 10  # how much of the start and of the end of a long transcript is always kept
HIT_CONTEXT = 2  # segments kept on each side of a hit
HIT_LIMIT = 40
COVERAGE_WINDOWS = 12
LIBRARY_NOTES_MEETINGS = 3
LIBRARY_NOTES_CHARS = 2000
LIBRARY_PASSAGE_BUDGET = BUDGET - LIBRARY_NOTES_MEETINGS * LIBRARY_NOTES_CHARS - 1000  # headers and gaps use the rest
NOTES_CHARS = {"ai": 8000, "user": 4000, "highlights": 2000, "actions": 2000, "previous": 4000}


@dataclass
class ContextMeeting:
    id: str
    title: str


@dataclass
class Context:
    text: str
    meetings: list[ContextMeeting] = field(default_factory=list)
    reduced: bool = False  # the transcript did not fit and was cut down to passages


def segment_line(seg: dict[str, Any]) -> str:
    return clip(f"[{clock(seg['start_ms'])}] {seg['speaker']}: {seg['text']}", MAX_LINE)


def pick_passages(costs: Sequence[int], hits: Sequence[int], budget: int, edge: int = EDGE) -> list[int]:
    """Positions of the lines to keep, within ``budget`` characters (``costs`` are line lengths).

    In order: the start and the end of the transcript, the windows around each hit (best hit first;
    if a window does not fit, the hit line alone), then evenly spaced windows over what is left, so
    a question with no keywords still gets a spread of the meeting.
    """
    n = len(costs)
    chosen: set[int] = set()
    used = 0

    def take(positions: Sequence[int]) -> bool:
        nonlocal used
        new = [p for p in positions if p not in chosen]
        cost = sum(costs[p] for p in new)
        if used + cost > budget:
            return False
        chosen.update(new)
        used += cost
        return True

    for order in (range(n), range(n - 1, -1, -1)):
        spent = 0
        for p in order:
            if spent + costs[p] > edge:
                break
            spent += costs[p]
            take([p])
    for h in hits:
        if not take(range(max(0, h - HIT_CONTEXT), min(n, h + HIT_CONTEXT + 1))):
            take([h])
    step = max(1, n // COVERAGE_WINDOWS)
    for c in range(step // 2, n, step):
        take(range(max(0, c - 1), min(n, c + 2)))
    return sorted(chosen)


def join_with_gaps(lines: Sequence[str], positions: Sequence[int]) -> str:
    out: list[str] = []
    prev = None
    for p in positions:
        if prev is not None and p != prev + 1:
            out.append(GAP)
        out.append(lines[p])
        prev = p
    return "\n".join(out)


class ContextBuilder:
    def __init__(self, state: AppState) -> None:
        self.s = state

    # --- one meeting ---

    def transcript(self, meeting_id: str, question: str) -> tuple[str, bool]:
        """The transcript, or its start, its end and the passages that match ``question`` when it exceeds the budget."""
        segs = self.s.meetings.segments(meeting_id, with_words=False)
        lines = [segment_line(s) for s in segs]
        if sum(len(ln) + 1 for ln in lines) <= BUDGET:
            return "\n".join(lines), False
        position = {s["seq"]: i for i, s in enumerate(segs)}
        hits = [position[r["seq"]] for r in self._hits(meeting_id, question) if r["seq"] in position]
        chosen = pick_passages([len(ln) + 1 for ln in lines], hits, BUDGET - GAP_RESERVE)
        return join_with_gaps(lines, chosen), True

    def _hits(self, meeting_id: str, question: str) -> list[dict[str, Any]]:
        expr = or_query(search_terms(question))
        if expr is None:
            return []
        return self.s.db.query(
            "SELECT s.seq FROM segments_fts f JOIN segments s ON s.id=f.rowid "
            "WHERE segments_fts MATCH ? AND s.meeting_id=? ORDER BY f.rank, s.seq LIMIT ?",
            (expr, meeting_id, HIT_LIMIT),
        )

    def meeting(self, meeting_id: str, question: str, *, with_previous: bool = False) -> Context:
        """Notes, marked moments, tracked action items and transcript of one meeting (live or finished)."""
        row = self.s.meetings.require(meeting_id)
        attendees = ", ".join(a["name"] or a["email"] for a in self.s.meetings.view(row)["attendees"]) or "unknown"
        parts = [f"# Meeting: {row['title']} ({(row['started_at'] or row['created_at'])[:10]})\nAttendees: {attendees}"]
        if row["ai_notes_md"].strip():
            parts.append("## Notes\n" + clip(row["ai_notes_md"], NOTES_CHARS["ai"]))
        if row["user_notes_md"].strip():
            parts.append("## The user's own notes\n" + clip(row["user_notes_md"], NOTES_CHARS["user"]))
        for key, section in (("highlights", self._highlights(row["id"])), ("actions", self._actions(row["id"]))):
            if section:
                parts.append(clip(section, NOTES_CHARS[key]))
        if with_previous:
            parts.append(self._previous(row))
        text, reduced = self.transcript(row["id"], question)
        if text:
            note = (
                " (cut to the start, the end and the passages that match the question)" if reduced else ""
            )
            parts.append(f"## Transcript{note}\n{text}")
        else:
            parts.append("## Transcript\n(no transcript yet)")
        return Context("\n\n".join(parts), [ContextMeeting(row["id"], row["title"])], reduced)

    def _highlights(self, meeting_id: str) -> str:
        service = self.s.features.get("highlights")
        return service.notes_section(meeting_id) if service is not None else ""

    def _actions(self, meeting_id: str) -> str:
        service = self.s.features.get("actions")
        if service is None:
            return ""
        items, _ = service.search(meeting_id=meeting_id, limit=30)
        return "## Tracked action items\n" + "\n".join(service.line(i) for i in items) if items else ""

    def _previous(self, row: dict[str, Any]) -> str:
        """Notes of the most recent earlier related meeting, for "what changed since last time"."""
        briefs = self.s.features.get("briefs")
        if briefs is not None:
            subject = briefs.subject(None, None, row["id"])
            related = briefs.related(subject, limit=1)
            if related:
                r = related[0]
                return (
                    f"## Previous meeting: {r['title']} ({r['started_at'][:10]}, {r['why']})\n"
                    + clip(briefs.notes_of(r["meeting_id"]), NOTES_CHARS["previous"])
                )
        return "## Previous meeting\n(no earlier related meeting found)"

    # --- the whole library ---

    def library(self, question: str) -> Context:
        """The best matching passages across all meetings, with notes of the top meetings."""
        terms = search_terms(question)
        expr = or_query(terms)
        hits = (
            self.s.db.query(
                "SELECT s.meeting_id, s.seq FROM segments_fts f JOIN segments s ON s.id=f.rowid "
                "JOIN meetings m ON m.id=s.meeting_id WHERE segments_fts MATCH ? AND m.status IN ('ready','live') "
                "ORDER BY f.rank, s.meeting_id, s.seq LIMIT ?",
                (expr, HIT_LIMIT * 2),
            )
            if expr
            else []
        )
        chosen: dict[str, dict[int, dict[str, Any]]] = {}
        order: list[str] = []  # meetings by their best hit
        used = 0
        for h in hits:
            mid = h["meeting_id"]
            window = self.s.db.query(
                "SELECT seq, start_ms, speaker, text FROM segments WHERE meeting_id=? AND seq BETWEEN ? AND ? ORDER BY seq",
                (mid, h["seq"] - HIT_CONTEXT, h["seq"] + HIT_CONTEXT),
            )
            have = chosen.get(mid, {})
            new = [s for s in window if s["seq"] not in have]
            cost = sum(len(segment_line(s)) + 1 for s in new)
            if used + cost > LIBRARY_PASSAGE_BUDGET:
                new = [s for s in window if s["seq"] == h["seq"] and s["seq"] not in have]
                cost = sum(len(segment_line(s)) + 1 for s in new)
                if not new or used + cost > LIBRARY_PASSAGE_BUDGET:
                    continue
            used += cost
            if mid not in chosen:
                order.append(mid)
            chosen.setdefault(mid, {}).update({s["seq"]: s for s in new})
        for mid in self._title_matches(terms):
            if len(order) >= LIBRARY_NOTES_MEETINGS:
                break
            if mid not in order:
                order.append(mid)
        if not order:
            return Context(NO_CONTEXT)
        blocks, meetings = [], []
        for rank, mid in enumerate(order):
            row = self.s.meetings.require(mid)
            meetings.append(ContextMeeting(mid, row["title"]))
            block = [f"# Meeting: {row['title']} ({(row['started_at'] or row['created_at'])[:10]})"]
            notes = (row["ai_notes_md"] or row["user_notes_md"]).strip()
            if notes and rank < LIBRARY_NOTES_MEETINGS:
                block.append("## Notes\n" + clip(notes, LIBRARY_NOTES_CHARS))
            segs = sorted(chosen.get(mid, {}).values(), key=lambda s: (s["start_ms"], s["seq"]))
            if segs:
                lines = [segment_line(s) for s in segs]
                block.append("## Transcript passages\n" + join_with_gaps(lines, self._positions(segs)))
            blocks.append("\n".join(block))
        return Context("\n\n".join(blocks), meetings, reduced=True)

    @staticmethod
    def _positions(segs: list[dict[str, Any]]) -> list[int]:
        """Positions that are adjacent only when the segments are neighbours in the meeting (consecutive ``seq``)."""
        positions, pos, prev = [], 0, None
        for s in segs:
            if prev is not None and s["seq"] != prev + 1:
                pos += 1
            positions.append(pos)
            pos += 1
            prev = s["seq"]
        return positions

    def _title_matches(self, terms: list[str]) -> list[str]:
        rows = self.s.db.query(
            "SELECT id, title FROM meetings WHERE status='ready' ORDER BY COALESCE(started_at, created_at) DESC, id"
        )
        ids: list[str] = []
        for term in terms:
            ids += [r["id"] for r in rows if r["id"] not in ids and title_has_term(r["title"], term)][:3]
        return ids


# --- citations ---

_CITATION = re.compile(rf"\[([^\[\]\n]{{1,200}}?),\s*({CLOCK_PATTERN})\]")
_BARE = re.compile(rf"\[({CLOCK_PATTERN})\]")
_TRAILING_DATE = re.compile(r"\s*\((?:\d{4}-\d{2}-\d{2})\)\s*$")


def resolve_citations(answer: str, meetings: Sequence[ContextMeeting], *, one_meeting: bool = False) -> list[dict[str, Any]]:
    """``[Title, m:ss]`` in the answer as ``{meeting_id, title, start_ms}``.

    Only meetings that were in the context resolve, so a citation can never point at a meeting the
    model was not shown. A bare ``[m:ss]`` counts when the context held exactly one meeting.
    """
    by_title: dict[str, ContextMeeting] = {}
    for m in meetings:
        by_title.setdefault(m.title.casefold().strip(), m)
    found: list[tuple[int, ContextMeeting, int]] = []

    def match(label: str) -> ContextMeeting | None:
        key = _TRAILING_DATE.sub("", label).casefold().strip()
        if key in by_title:
            return by_title[key]
        if one_meeting and len(meetings) == 1:
            return meetings[0]
        contained = [t for t in by_title if t and (t in key or key in t) and len(key) >= 3]
        return by_title[max(contained, key=len)] if contained else None

    for m in _CITATION.finditer(answer):
        ms, meeting = parse_clock(m.group(2)), match(m.group(1))
        if meeting is not None and ms is not None:
            found.append((m.start(), meeting, ms))
    if one_meeting and len(meetings) == 1:
        for m in _BARE.finditer(answer):
            ms = parse_clock(m.group(1))
            if ms is not None:
                found.append((m.start(), meetings[0], ms))
    out, seen = [], set()
    for _, meeting, ms in sorted(found, key=lambda t: t[0]):
        if (meeting.id, ms) not in seen:
            seen.add((meeting.id, ms))
            out.append({"meeting_id": meeting.id, "title": meeting.title, "start_ms": ms})
    return out
