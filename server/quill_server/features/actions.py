"""Action items: parsed from the notes' "Action items" section, plus the ones people add.

Format (the notes templates ask for it, and agents should write it):
``- [ ] **Owner**: task (due YYYY-MM-DD) [h:mm:ss]``. Owner, due date and time are optional.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..errors import ApiError, bad_request, not_found
from ..meetings import decode_cursor, encode_cursor
from ..state import AppState
from ..util import clock, iso, new_id, normalize_id
from ._text import CLOCK_PATTERN, parse_clock

SCHEMA = """
CREATE TABLE action_items (
    id TEXT PRIMARY KEY,
    meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    owner TEXT,
    due TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    source_ms INTEGER,
    origin TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX action_items_meeting ON action_items(meeting_id);
CREATE INDEX action_items_open ON action_items(done, due);
"""

SECTION_NAMES = ("action items", "action item", "next steps", "follow-ups", "follow ups", "followups", "todos", "to-dos")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BOLD_LINE = re.compile(r"^\s*\*\*([^*]+?)\*\*\s*:?\s*$")
_CHECKBOX = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+(.*\S)\s*$")
_TIME_TAIL = re.compile(rf"(?:\s*\[({CLOCK_PATTERN})\])+\.?\s*$")
_DUE = re.compile(r"\(\s*due:?\s*(\d{4}-\d{2}-\d{2})\s*\)", re.IGNORECASE)
_OWNER = re.compile(r"^\*\*([^*:]+?)\*\*\s*:\s*(.*)$|^\*\*([^*:]+?):\*\*\s*(.*)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

ParsedItem = dict[str, Any]


def _section_level(line: str) -> tuple[int, str] | None:
    """(level, normalized title) of a heading line; a bold-only line counts as the deepest level."""
    m = _HEADING.match(line)
    if m:
        return len(m.group(1)), m.group(2)
    m = _BOLD_LINE.match(line)
    return (7, m.group(1)) if m else None


def _is_action_section(title: str) -> bool:
    norm = re.sub(r"[^a-z0-9\- ]", "", title.lower()).strip()
    return any(norm == name or norm.startswith(name + " ") for name in SECTION_NAMES)


def _valid_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def parse_item(body: str, done: bool) -> ParsedItem | None:
    """One checklist line (after the checkbox) to ``{text, owner, due, done, source_ms}``."""
    text = body.strip()
    due = None
    m = _DUE.search(text)
    if m and _valid_date(m.group(1)):
        due = m.group(1)
        text = (text[: m.start()] + text[m.end() :]).strip()
    source_ms = None
    tail = _TIME_TAIL.search(text)
    if tail:
        source_ms = parse_clock(re.findall(CLOCK_PATTERN, tail.group(0))[0])
        text = text[: tail.start()].rstrip()
    owner = None
    m = _OWNER.match(text)
    if m:
        owner = (m.group(1) or m.group(3)).strip()
        text = (m.group(2) if m.group(1) else m.group(4)).strip()
    text = " ".join(text.split())
    if not re.sub(r"[\s*:_-]+", "", text):  # an owner and nothing to do
        return None
    return {"text": text, "owner": owner or None, "due": due, "done": done, "source_ms": source_ms}


def parse_action_items(markdown: str) -> list[ParsedItem]:
    """Checklist lines inside "Action items" (and the like) sections, in order. No section: no items."""
    items: list[ParsedItem] = []
    level: int | None = None  # level of the action section we are in
    for line in markdown.splitlines():
        head = _section_level(line)
        if head is not None:
            if level is not None and head[0] <= level:
                level = None
            if level is None and _is_action_section(head[1]):
                level = head[0]
            continue
        if level is None:
            continue
        m = _CHECKBOX.match(line)
        if m:
            item = parse_item(m.group(2), m.group(1).lower() == "x")
            if item:
                items.append(item)
    return items


def text_key(text: str) -> str:
    return " ".join(text.casefold().split())


def _norm_due(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if not _DATE.match(value) or not _valid_date(value):
        raise ApiError(422, "validation_error", "due must be a date as YYYY-MM-DD")
    return value


def _norm_owner(value: str | None) -> str | None:
    return (value or "").strip()[:120] or None


class ActionIn(BaseModel):
    meeting_id: str | None = None
    text: str = Field(..., min_length=1, max_length=1000)
    owner: str | None = None
    due: str | None = None


class ActionPatch(BaseModel):
    done: bool | None = None
    text: str | None = Field(None, max_length=1000)
    owner: str | None = None
    due: str | None = None


class Actions:
    def __init__(self, state: AppState) -> None:
        self.s = state

    # --- views ---

    _SELECT = (
        "SELECT a.*, m.title AS meeting_title FROM action_items a LEFT JOIN meetings m ON m.id = a.meeting_id"
    )

    @staticmethod
    def view(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "meeting_id": row["meeting_id"], "meeting_title": row["meeting_title"],
            "text": row["text"], "owner": row["owner"], "due": row["due"], "done": bool(row["done"]),
            "source_ms": row["source_ms"], "origin": row["origin"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }  # fmt: skip

    def get(self, action_id: str) -> dict[str, Any]:
        aid = normalize_id(action_id, "act")
        row = self.s.db.one(f"{self._SELECT} WHERE a.id=?", (aid,)) if aid else None
        if row is None:
            raise not_found("action item")
        return row

    def search(
        self, *, done: bool | None = None, owner: str | None = None, meeting_id: str | None = None,
        limit: int = 50, cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
        where, params = ["1=1"], []
        if done is not None:
            where.append("a.done=?")
            params.append(int(done))
        if owner:
            where.append("LOWER(a.owner)=?")
            params.append(owner.strip().casefold())
        if meeting_id:
            where.append("a.meeting_id=?")
            params.append(self.s.meetings.require(meeting_id)["id"])
        offset = decode_cursor(cursor, 1)[0] if cursor else 0
        if not isinstance(offset, int) or offset < 0:
            raise bad_request("invalid cursor", "bad_cursor")
        rows = self.s.db.query(
            f"{self._SELECT} WHERE {' AND '.join(where)} "
            "ORDER BY a.done, a.due IS NULL, a.due, a.rowid LIMIT ? OFFSET ?",
            (*params, limit + 1, offset),
        )
        more = len(rows) > limit
        return [self.view(r) for r in rows[:limit]], (encode_cursor(offset + limit) if more else None)

    def open_for_owner(self, owner_keys: set[str], limit: int = 30) -> list[dict[str, Any]]:
        """Open items whose owner (case-insensitive) is one of ``owner_keys``."""
        if not owner_keys:
            return []
        marks = ",".join("?" * len(owner_keys))
        rows = self.s.db.query(
            f"{self._SELECT} WHERE a.done=0 AND LOWER(a.owner) IN ({marks}) "
            "ORDER BY a.due IS NULL, a.due, a.rowid LIMIT ?",
            (*sorted(owner_keys), limit),
        )
        return [self.view(r) for r in rows]

    # --- changes ---

    def create(self, meeting_id: str | None, text: str, owner: str | None, due: str | None) -> dict[str, Any]:
        text = " ".join(text.split())
        if not text:
            raise bad_request("text is required")
        mid = self.s.meetings.require(meeting_id)["id"] if meeting_id else None
        due, now, aid = _norm_due(due), iso(), new_id("act")
        self.s.db.execute(
            "INSERT INTO action_items(id, meeting_id, text, owner, due, done, source_ms, origin, created_at, updated_at) "
            "VALUES (?,?,?,?,?,0,NULL,'user',?,?)",
            (aid, mid, text, _norm_owner(owner), due, now, now),
        )
        return self.view(self.get(aid))

    def update(self, action_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """``fields`` holds only what the caller sent; ``owner`` and ``due`` can be sent as null to clear them."""
        row = self.get(action_id)
        sets: dict[str, Any] = {}
        if fields.get("done") is not None:
            sets["done"] = int(bool(fields["done"]))
        if fields.get("text") is not None:
            text = " ".join(str(fields["text"]).split())
            if not text:
                raise bad_request("text cannot be empty")
            if text != row["text"]:
                # An edited item is the user's now: the next notes parse must not overwrite or drop it.
                sets.update(text=text, origin="user")
        if "owner" in fields:
            sets["owner"] = _norm_owner(fields["owner"])
        if "due" in fields:
            sets["due"] = _norm_due(fields["due"])
        if sets:
            sets["updated_at"] = iso()
            self.s.db.execute(
                f"UPDATE action_items SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), row["id"])
            )
        return self.view(self.get(row["id"]))

    def delete(self, action_id: str) -> None:
        row = self.get(action_id)
        self.s.db.execute("DELETE FROM action_items WHERE id=?", (row["id"],))

    # --- notes ---

    def sync_from_notes(self, meeting_id: str, markdown: str) -> None:
        """Make the meeting's ``notes`` items match the notes. Keeps ``done`` of an unchanged text and every ``user`` item."""
        parsed = parse_action_items(markdown)
        now = iso()
        with self.s.db.transaction():
            rows = self.s.db.query(
                "SELECT * FROM action_items WHERE meeting_id=? ORDER BY created_at, id", (meeting_id,)
            )
            user_keys = {text_key(r["text"]) for r in rows if r["origin"] == "user"}
            old: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                if r["origin"] == "notes":
                    old.setdefault(text_key(r["text"]), []).append(r)
            kept: set[str] = set()
            for item in parsed:
                key = text_key(item["text"])
                if key in user_keys:
                    continue  # the user already tracks it
                match = old.get(key, []).pop(0) if old.get(key) else None
                if match is None:
                    self.s.db.execute(
                        "INSERT INTO action_items(id, meeting_id, text, owner, due, done, source_ms, origin, created_at, "
                        "updated_at) VALUES (?,?,?,?,?,?,?,'notes',?,?)",
                        (new_id("act"), meeting_id, item["text"], item["owner"], item["due"], int(item["done"]),
                         item["source_ms"], now, now),
                    )  # fmt: skip
                    continue
                kept.add(match["id"])
                self.s.db.execute(
                    "UPDATE action_items SET owner=?, due=?, source_ms=?, done=?, updated_at=? WHERE id=?",
                    (item["owner"], item["due"], item["source_ms"], int(bool(match["done"]) or item["done"]), now, match["id"]),
                )
            stale = [r["id"] for r in rows if r["origin"] == "notes" and r["id"] not in kept]
            for aid in stale:
                self.s.db.execute("DELETE FROM action_items WHERE id=?", (aid,))

    def on_notes_ready(self, meeting_id: str, **_: Any) -> None:
        row = self.s.meetings.row(meeting_id)
        if row is not None:
            self.sync_from_notes(row["id"], row["ai_notes_md"] or "")

    # --- text for agents ---

    @staticmethod
    def line(item: dict[str, Any]) -> str:
        where = f"{item['meeting_title']} ({item['meeting_id']})" if item["meeting_id"] else "no meeting"
        at = f" @{clock(item['source_ms'])}" if item["source_ms"] is not None else ""
        return (
            f"{item['id']} | {'[x]' if item['done'] else '[ ]'} | {item['owner'] or '-'} | {item['due'] or '-'} | "
            f"{item['text']} | {where}{at}"
        )


router = APIRouter(prefix="/api/v1/actions", tags=["actions"], dependencies=[Depends(require_auth)])


def svc(state: AppState) -> Actions:
    return state.features["actions"]


@router.get("")
def list_actions(
    done: bool | None = None,
    owner: str | None = None,
    meeting_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    items, nxt = svc(state).search(done=done, owner=owner, meeting_id=meeting_id, limit=limit, cursor=cursor)
    return {"actions": items, "next_cursor": nxt}


@router.post("", status_code=201)
def create_action(body: ActionIn, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return svc(state).create(body.meeting_id, body.text, body.owner, body.due)


@router.patch("/{action_id}")
def patch_action(action_id: str, body: ActionPatch, state: AppState = Depends(get_state)) -> dict[str, Any]:
    fields = {k: getattr(body, k) for k in body.model_fields_set}
    return svc(state).update(action_id, fields)


@router.delete("/{action_id}", status_code=204)
def delete_action(action_id: str, state: AppState = Depends(get_state)) -> Response:
    svc(state).delete(action_id)
    return Response(status_code=204)


def setup(state: AppState) -> None:
    state.db.apply("actions_001", SCHEMA)
    service = Actions(state)
    state.features["actions"] = service
    state.hooks.on("notes.ready", service.on_notes_ready)

    def list_action_items(done: bool | None = False, owner: str | None = None, limit: int = 30) -> str:
        """Action items across meetings, one per line: id | [ ] | owner | due | text | meeting. `done=false` lists open items, `true` finished ones, null both."""
        items, nxt = service.search(done=done, owner=owner, limit=max(1, min(limit, 100)))
        lines = [service.line(i) for i in items]
        if not lines:
            return "no action items"
        return "\n".join([*lines, f"cursor={nxt}"] if nxt else lines)

    def update_action_item(action_id: str, done: bool | None = None, owner: str | None = None, due: str | None = None) -> str:
        """Mark an action item done or open, or change its owner or due date (YYYY-MM-DD). An empty owner or due clears it."""
        fields: dict[str, Any] = {}
        if done is not None:
            fields["done"] = done
        if owner is not None:
            fields["owner"] = owner
        if due is not None:
            fields["due"] = due
        if not fields:
            raise bad_request("pass done, owner or due")
        return "ok " + service.line(service.update(action_id, fields))

    state.mcp_tools.append(("list_action_items", list_action_items))
    state.mcp_tools.append(("update_action_item", update_action_item))
