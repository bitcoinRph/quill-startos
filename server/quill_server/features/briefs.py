"""Briefs: what to know before a meeting, from the earlier meetings with the same people or on the same topic."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..errors import bad_request
from ..meetings import normalize_attendees
from ..state import AppState
from ..util import clock
from . import _prompts
from ._text import clip, search_terms, title_has_term
from .llm import llm_of

MAX_RELATED = 8
NOTES_PER_MEETING = 2500
# Words that every team's meetings carry: a title match on them says nothing.
GENERIC_TITLE_WORDS = frozenset(
    "call sync weekly daily monthly standup stand-up catch catchup check-in checkin review chat intro".split()
)

router = APIRouter(prefix="/api/v1/briefs", tags=["briefs"], dependencies=[Depends(require_auth)])


class BriefIn(BaseModel):
    title: str | None = Field(None, max_length=300)
    attendees: list[Any] | None = None
    meeting_id: str | None = None


class Briefs:
    def __init__(self, state: AppState) -> None:
        self.s = state

    # --- what the brief is about ---

    def subject(self, title: str | None, attendees: list[Any] | None, meeting_id: str | None) -> dict[str, Any]:
        """``{title, attendees: [{name, email}], exclude}`` from the request, filling gaps from ``meeting_id``."""
        exclude, started = None, None
        people = normalize_attendees(attendees)
        if meeting_id:
            row = self.s.meetings.require(meeting_id)
            exclude, started = row["id"], row["started_at"] or row["created_at"]
            title = title or row["title"]
            if not people:
                people = self._people_of(row)
        title = (title or "").strip()
        if not title and not people:
            raise bad_request("give a title, attendees or a meeting_id")
        return {"title": title, "attendees": people, "exclude": exclude, "before": started}

    def _people_of(self, row: dict[str, Any]) -> list[dict[str, str]]:
        people = self.s.features.get("people")
        if people is not None:
            return [{"name": n, "email": e} for n, e in people.candidates(row["id"])]
        return normalize_attendees(json.loads(row["attendees_json"]))

    # --- related meetings ---

    def related(self, subject: dict[str, Any], limit: int = MAX_RELATED) -> list[dict[str, Any]]:
        """Earlier ready meetings that share people with the subject or match its title; best first."""
        scores: dict[str, dict[str, Any]] = {}

        def entry(meeting_id: str) -> dict[str, Any]:
            return scores.setdefault(meeting_id, {"score": 0, "who": [], "title_hit": False, "terms": []})

        people_svc = self.s.features.get("people")
        if people_svc is not None:
            ids = {p["id"]: p["name"] for a in subject["attendees"] if (p := people_svc.find(a["name"], a["email"]))}
            if ids:
                marks = ",".join("?" * len(ids))
                for r in self.s.db.query(
                    f"SELECT meeting_id, person_id FROM meeting_people WHERE person_id IN ({marks})", tuple(ids)
                ):
                    e = entry(r["meeting_id"])
                    e["who"].append(ids[r["person_id"]])
                    e["score"] += 10

        terms = [t for t in search_terms(subject["title"], 6) if t not in GENERIC_TITLE_WORDS]
        titles = self.s.db.query("SELECT id, title FROM meetings WHERE status='ready'")
        exact = subject["title"].casefold()
        for r in titles:
            # A recurring meeting repeats its title: an identical one is a strong signal, generic words or not.
            if exact and r["title"].casefold() == exact:
                e = entry(r["id"])
                e["title_hit"] = True
                e["score"] += 5
        for term in terms:
            for r in titles:
                if title_has_term(r["title"], term):
                    e = entry(r["id"])
                    if not e["title_hit"]:
                        e["title_hit"] = True
                        e["score"] += 5
            # The transcript is searched per term: a meeting that discusses most of the title's words ranks higher.
            for r in self.s.db.query(
                "SELECT DISTINCT s.meeting_id FROM segments_fts f JOIN segments s ON s.id=f.rowid WHERE segments_fts MATCH ?",
                (f'"{term}"',),
            ):
                e = entry(r["meeting_id"])
                e["terms"].append(term)
                e["score"] += 1
        if len(terms) >= 2:  # one shared word out of several is noise
            scores = {k: v for k, v in scores.items() if v["who"] or v["title_hit"] or len(v["terms"]) >= 2}

        out = []
        for meeting_id, e in scores.items():
            if meeting_id == subject["exclude"]:
                continue
            row = self.s.meetings.row(meeting_id)
            if row is None or row["status"] != "ready":
                continue
            when = row["started_at"] or row["created_at"]
            if subject["before"] and when >= subject["before"]:
                continue
            out.append((e["score"], when, row, e))
        out.sort(key=lambda t: (t[0], t[1], t[2]["id"]), reverse=True)
        return [self._item(row, e, when) for _, when, row, e in out[:limit]]

    @staticmethod
    def _item(row: dict[str, Any], e: dict[str, Any], when: str) -> dict[str, Any]:
        why = []
        if e["who"]:
            why.append("with " + ", ".join(dict.fromkeys(e["who"])))
        if e["title_hit"]:
            why.append("similar title")
        elif e["terms"]:
            why.append("discusses " + ", ".join(e["terms"][:4]))
        return {"meeting_id": row["id"], "title": row["title"], "started_at": when, "why": "; ".join(why) or "related"}

    # --- material ---

    def notes_of(self, meeting_id: str, limit: int = NOTES_PER_MEETING) -> str:
        """The meeting's notes (AI, else the user's own), else the start of its transcript."""
        row = self.s.meetings.require(meeting_id)
        for text in (row["ai_notes_md"], row["user_notes_md"]):
            if text.strip():
                return clip(text, limit)
        lines = [f"[{clock(s['start_ms'])}] {s['speaker']}: {s['text']}" for s in self.s.meetings.segments(row["id"], limit=40, with_words=False)]
        return clip("\n".join(lines), limit)

    def open_actions(self, meeting_id: str) -> list[str]:
        actions = self.s.features.get("actions")
        if actions is None:
            return []
        items, _ = actions.search(done=False, meeting_id=meeting_id, limit=10)
        return [actions.line(i) for i in items]

    def material(self, related: list[dict[str, Any]]) -> str:
        blocks = []
        for r in related:
            block = [f"### {r['title']} ({r['started_at'][:10]}, {r['why']})", self.notes_of(r["meeting_id"])]
            open_items = self.open_actions(r["meeting_id"])
            if open_items:
                block.append("Open action items:\n" + "\n".join(f"- {i}" for i in open_items))
            blocks.append("\n".join(block))
        return "\n\n".join(blocks)

    # --- the brief ---

    async def brief(self, subject: dict[str, Any], related: list[dict[str, Any]]) -> str | None:
        """Markdown from the LLM; None when none is configured."""
        llm = llm_of(self.s)
        if not llm.configured:
            return None
        if not related:
            return "No earlier meetings with these people or on this topic."
        names = ", ".join(a["name"] or a["email"] for a in subject["attendees"]) or "unknown"
        user = _prompts.BRIEF_USER.format(
            title=subject["title"] or "(untitled)", attendees=names, material=self.material(related)
        )
        system = llm.system(_prompts.BRIEF_SYSTEM.format(today=date.today().isoformat()))
        return await llm.complete([{"role": "system", "content": system}, {"role": "user", "content": user}])


@router.post("")
async def create_brief(body: BriefIn, state: AppState = Depends(get_state)) -> dict[str, Any]:
    service: Briefs = state.features["briefs"]
    subject = service.subject(body.title, body.attendees, body.meeting_id)
    related = service.related(subject)
    return {"related": related, "brief_markdown": await service.brief(subject, related)}


def setup(state: AppState) -> None:
    service = Briefs(state)
    state.features["briefs"] = service

    def get_brief_context(title: str | None = None, attendees: list[str] | None = None) -> str:
        """Notes of earlier meetings with these attendees or on this title, compact, so you can write the brief yourself. Attendees are names or emails."""
        subject = service.subject(title, attendees, None)
        related = service.related(subject)
        if not related:
            return "no related meetings"
        return service.material(related)

    state.mcp_tools.append(("get_brief_context", get_brief_context))
