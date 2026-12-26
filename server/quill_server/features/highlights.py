"""Highlights: moments a person marks during a meeting ("mark moment", the bot's ``/quill mark``)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth, require_auth_or_internal
from ..auth import Principal
from ..errors import bad_request, not_found
from ..state import AppState
from ..util import clock, iso, new_id, normalize_id

SCHEMA = """
CREATE TABLE highlights (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    at_ms INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX highlights_meeting ON highlights(meeting_id, at_ms);
"""

router = APIRouter(tags=["highlights"])


class HighlightIn(BaseModel):
    at_ms: int | None = Field(None, ge=0)
    text: str = Field("", max_length=2000)
    author: str | None = Field(None, max_length=80)


class Highlights:
    def __init__(self, state: AppState) -> None:
        self.s = state

    def for_meeting(self, meeting_id: str) -> list[dict[str, Any]]:
        return self.s.db.query(
            "SELECT id, meeting_id, at_ms, text, author, created_at FROM highlights WHERE meeting_id=? "
            "ORDER BY at_ms, created_at, id",
            (meeting_id,),
        )

    def add(self, meeting_id: str, at_ms: int | None, text: str, author: str) -> dict[str, Any]:
        row = self.s.meetings.require(meeting_id)
        if at_ms is None:
            session = self.s.hub.sessions.get(row["id"])
            at_ms = session.clock_ms() if session is not None else 0  # no live clock: the start of the recording
        item = {
            "id": new_id("hlt"), "meeting_id": row["id"], "at_ms": max(0, int(at_ms)),
            "text": text.strip(), "author": author.strip(), "created_at": iso(),
        }  # fmt: skip
        with self.s.db.transaction():
            self.s.db.execute(
                "INSERT INTO highlights(id, meeting_id, at_ms, text, author, created_at) VALUES (?,?,?,?,?,?)",
                (item["id"], item["meeting_id"], item["at_ms"], item["text"], item["author"], item["created_at"]),
            )
            self.s.meetings.inputs_changed(row['id'])
        self.s.bus.publish(row["id"], {"type": "highlight", "highlight": item})
        return item

    def delete(self, meeting_id: str, highlight_id: str) -> None:
        row = self.s.meetings.require(meeting_id)
        hid = normalize_id(highlight_id, "hlt")
        with self.s.db.transaction():
            gone = self.s.db.execute("DELETE FROM highlights WHERE id=? AND meeting_id=?", (hid, row["id"])).rowcount if hid else 0
            if not gone:
                raise not_found("highlight")
            self.s.meetings.inputs_changed(row['id'])

    def notes_section(self, meeting_id: str) -> str:
        """The marked moments as a notes-prompt section ("" when there are none)."""
        items = self.for_meeting(meeting_id)
        if not items:
            return ""
        return "## Moments the user marked\n" + "\n".join(self._prompt_line(h) for h in items)

    @staticmethod
    def _prompt_line(h: dict[str, Any]) -> str:
        """One mark as one prompt line.

        A mark typed in the call chat (`/quill mark`) carries a guest's own text and display name:
        with its line breaks it could write other sections of the prompt, and without its author it
        reads as the user's.
        """
        text = " ".join(h["text"].split()) or "(marked, no text)"
        who = " ".join(h["author"].split())
        by = "" if who in ("", "user", "agent") else f" (typed in the call chat by {who})"
        return f"- [{clock(h['at_ms'])}] {text}{by}"


def svc(state: AppState) -> Highlights:
    return state.features["highlights"]


@router.get("/api/v1/meetings/{meeting_id}/highlights", dependencies=[Depends(require_auth)])
def list_highlights(meeting_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    row = state.meetings.require(meeting_id)
    return {"highlights": svc(state).for_meeting(row["id"])}


# The bot posts ``/quill mark`` moments with its internal token: only this route accepts it.
@router.post("/api/v1/meetings/{meeting_id}/highlights", status_code=201)
def add_highlight(
    meeting_id: str,
    body: HighlightIn,
    principal: Principal = Depends(require_auth_or_internal),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    author = body.author if body.author is not None else ("bot" if principal.kind == "internal" else "user")
    return svc(state).add(meeting_id, body.at_ms, body.text, author)


@router.delete("/api/v1/meetings/{meeting_id}/highlights/{highlight_id}", status_code=204, dependencies=[Depends(require_auth)])
def delete_highlight(meeting_id: str, highlight_id: str, state: AppState = Depends(get_state)) -> Response:
    svc(state).delete(meeting_id, highlight_id)
    return Response(status_code=204)


def setup(state: AppState) -> None:
    state.db.apply("highlights_001", SCHEMA)
    service = Highlights(state)
    state.features["highlights"] = service
    state.notes.extra_context.append(service.notes_section)

    def add_highlight(meeting_id: str, text: str, at_ms: int | None = None) -> str:
        """Mark a moment in a meeting with a short note. `at_ms` is the time in the recording; it defaults to now for a live meeting."""
        if not text.strip():
            raise bad_request("text is required")
        item = service.add(meeting_id, at_ms, text, "agent")
        return f"ok {item['id']} at {clock(item['at_ms'])}"

    state.mcp_tools.append(("add_highlight", add_highlight))
