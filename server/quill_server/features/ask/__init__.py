"""Ask Quill: questions answered from your meetings, as a stream, in threads; recipes; the follow-up email."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ...api.deps import get_state, require_auth, signed_in
from ...errors import ApiError, bad_request, conflict, not_found
from ...meetings import decode_cursor, encode_cursor
from ...state import AppState
from ...util import iso, new_id, normalize_id
from .. import _prompts, notecheck
from .._note_repair import remove_unsupported_dates, source_dates
from ..llm import llm_of
from . import recipes
from .context import Context, ContextBuilder, resolve_citations

log = logging.getLogger("quill.ask")

SCHEMA = """
CREATE TABLE ask_threads (
    id TEXT PRIMARY KEY,
    meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ask_threads_meeting ON ask_threads(meeting_id, updated_at);
CREATE TABLE ask_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES ask_threads(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX ask_messages_thread ON ask_messages(thread_id, created_at);
CREATE TABLE recipes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'any',
    builtin INTEGER NOT NULL DEFAULT 0
);
"""

HISTORY_MESSAGES = 8
THREAD_TITLE_CHARS = 60
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class AskIn(BaseModel):
    question: str = Field("", max_length=4000)
    meeting_id: str | None = None
    thread_id: str | None = None
    recipe_id: str | None = None


@dataclass
class Turn:
    thread_id: str | None  # None: a new thread, created when the answer starts
    title: str
    meeting_id: str | None
    question: str
    with_previous: bool


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def split_email(reply: str, fallback_subject: str) -> tuple[str, str]:
    """``Subject: ...`` line and the body below it; the whole reply is the body when it has no subject line."""
    lines = reply.strip().splitlines()
    for i, line in enumerate(lines[:3]):
        m = re.match(r"^\s*[*_#]*\s*subject\s*[*_]*\s*:\s*[*_]*\s*(.+?)\s*[*_]*\s*$", line, re.IGNORECASE)
        if m:
            body = "\n".join(lines[i + 1 :]).strip()
            return m.group(1).strip(), body or reply.strip()
    return fallback_subject, reply.strip()


class Ask:
    def __init__(self, state: AppState) -> None:
        self.s = state
        self.context = ContextBuilder(state)

    # --- threads ---

    def thread(self, thread_id: str) -> dict[str, Any]:
        tid = normalize_id(thread_id, "ask")
        row = self.s.db.one("SELECT * FROM ask_threads WHERE id=?", (tid,)) if tid else None
        if row is None:
            raise not_found("thread")
        return row

    def messages(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self.s.db.query(
            "SELECT id, role, content, citations_json, created_at FROM ask_messages WHERE thread_id=? "
            "ORDER BY created_at, rowid",
            (thread_id,),
        )
        return [
            {"id": r["id"], "role": r["role"], "content": r["content"],
             "citations": json.loads(r["citations_json"]), "created_at": r["created_at"]}
            for r in rows
        ]  # fmt: skip

    def _add_message(self, thread_id: str, role: str, content: str, citations: list[dict[str, Any]] | None = None) -> str:
        mid, now = new_id("msg"), iso()
        self.s.db.execute(
            "INSERT INTO ask_messages(id, thread_id, role, content, citations_json, created_at) VALUES (?,?,?,?,?,?)",
            (mid, thread_id, role, content, json.dumps(citations or []), now),
        )
        self.s.db.execute("UPDATE ask_threads SET updated_at=? WHERE id=?", (now, thread_id))
        return mid

    def list_threads(self, meeting_id: str | None, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        where, params = ["1=1"], []
        if meeting_id:
            where.append("meeting_id=?")
            params.append(self.s.meetings.require(meeting_id)["id"])
        if cursor:
            updated, last_rowid = decode_cursor(cursor, 2)
            where.append("(updated_at < ? OR (updated_at = ? AND rowid < ?))")
            params += [updated, updated, last_rowid]
        # rowid breaks ties inside one second: threads are created in order, ids carry none
        rows = self.s.db.query(
            f"SELECT rowid AS rid, * FROM ask_threads WHERE {' AND '.join(where)} ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (*params, limit + 1),
        )
        more = len(rows) > limit
        rows = rows[:limit]
        nxt = encode_cursor(rows[-1]["updated_at"], rows[-1]["rid"]) if more and rows else None
        for r in rows:
            r.pop("rid")
        return rows, nxt

    def delete_thread(self, thread_id: str) -> None:
        row = self.thread(thread_id)
        self.s.db.execute("DELETE FROM ask_threads WHERE id=?", (row["id"],))

    def _new_thread(self, turn: Turn) -> str:
        now, tid = iso(), new_id("ask")
        self.s.db.execute(
            "INSERT INTO ask_threads(id, meeting_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (tid, turn.meeting_id, turn.title, now, now),
        )
        return tid

    # --- asking ---

    def begin(self, body: AskIn) -> Turn:
        """Validate the request. Everything that can fail before the stream starts fails here, as JSON."""
        llm_of(self.s).require()
        thread = self.thread(body.thread_id) if body.thread_id else None
        meeting_id = body.meeting_id or (thread["meeting_id"] if thread else None)
        if body.meeting_id and thread and thread["meeting_id"] != self.s.meetings.require(body.meeting_id)["id"]:
            raise bad_request("that thread belongs to a different meeting", "thread_mismatch")
        if meeting_id:
            meeting_id = self.s.meetings.require(meeting_id)["id"]
        recipe = recipes.get_recipe(self.s, body.recipe_id) if body.recipe_id else None
        if recipe and recipe["scope"] == "meeting" and not meeting_id:
            raise bad_request(f"the recipe '{recipe['name']}' needs a meeting", "recipe_scope")
        if recipe and recipe["scope"] == "library" and meeting_id:
            raise bad_request(f"the recipe '{recipe['name']}' works across all meetings, not one", "recipe_scope")
        extra = body.question.strip()
        question = f"{recipe['prompt']}\n\n{extra}".strip() if recipe else extra
        if not question:
            raise bad_request("question or recipe_id is required")
        title = (recipe["name"] if recipe and not extra else extra or question)[:THREAD_TITLE_CHARS]
        with_previous = bool(recipe) and recipe["id"] == recipes.builtin_id(_prompts.WHAT_CHANGED)
        return Turn(thread["id"] if thread else None, title, meeting_id, question, with_previous)

    def build_context(self, turn: Turn) -> Context:
        if turn.meeting_id:
            return self.context.meeting(turn.meeting_id, turn.question, with_previous=turn.with_previous)
        return self.context.library(turn.question)

    async def answer(self, turn: Turn) -> AsyncIterator[str]:
        """The SSE body: ``delta`` events, then ``done``; or one ``error`` event. Nothing half-finished stays in the thread."""
        llm = llm_of(self.s)
        new_thread = turn.thread_id is None
        thread_id = turn.thread_id or self._new_thread(turn)
        history = self.messages(thread_id)[-HISTORY_MESSAGES:]
        user_message = self._add_message(thread_id, "user", turn.question)
        completed = False
        try:
            context = self.build_context(turn)
            system = llm.system(_prompts.ASK_SYSTEM.format(today=date.today().isoformat()))
            messages = [
                {"role": "system", "content": system},
                *({"role": m["role"], "content": m["content"]} for m in history),
                {"role": "user", "content": _prompts.ASK_USER.format(context=context.text, question=turn.question)},
            ]
            parts: list[str] = []
            async for delta in llm.stream(messages):
                parts.append(delta)
                yield sse("delta", {"text": delta})
            answer = "".join(parts).strip()
            if not answer:
                raise ApiError(502, "llm_failed", "the LLM returned no text")
            citations = resolve_citations(answer, context.meetings, one_meeting=bool(turn.meeting_id))
            message_id = self._add_message(thread_id, "assistant", answer, citations)
            completed = True
            yield sse("done", {"thread_id": thread_id, "message_id": message_id, "citations": citations})
        except ApiError as exc:
            yield sse("error", {"code": exc.code, "message": exc.message})
        except Exception:
            log.exception("ask failed")
            yield sse("error", {"code": "internal_error", "message": "the answer failed; see the server log"})
        finally:
            if not completed:  # failed or the client left: no question without an answer
                self.s.db.execute("DELETE FROM ask_messages WHERE id=?", (user_message,))
                if new_thread:
                    self.s.db.execute(
                        "DELETE FROM ask_threads WHERE id=? AND NOT EXISTS (SELECT 1 FROM ask_messages WHERE thread_id=?)",
                        (thread_id, thread_id),
                    )

    # --- follow-up email ---

    async def follow_up(self, meeting_id: str, *, review=False) -> dict[str, Any]:
        llm = llm_of(self.s)
        llm.require()
        row = self.s.meetings.require(meeting_id)
        if not (row["ai_notes_md"].strip() or row["user_notes_md"].strip() or self.s.meetings.segment_count(row["id"])):
            raise conflict("the meeting has no notes or transcript to write from", "empty_transcript")
        context = self.context.meeting(row["id"], "decisions action items next steps follow up")
        own = '\n'.join([row['title'], row['ai_notes_md'], row['user_notes_md'], *self.s.notes.extra_sections(row['id'])])
        segments = self.s.meetings.segments(row['id'], with_words=False)
        dates = source_dates(own, *(s['text'] for s in segments))
        reply = await llm.complete(
            [
                {"role": "system", "content": llm.system(_prompts.FOLLOW_UP_SYSTEM)},
                {"role": "user", "content": f"<context>\n{context.text}\n</context>\n\n{_prompts.FOLLOW_UP_QUESTION}"},
            ],
            temperature=0.4,
        )
        subject, body = split_email(reply, f"Follow-up: {row['title']}")
        mail: dict[str, Any] = {'subject': remove_unsupported_dates(subject, dates),
                                'body_markdown': remove_unsupported_dates(body, dates)}
        if review:
            # Email doesn't use citations. Line 1 is the subject. Check before
            # the existing ISO repair so that a removed date is still explained.
            day = self.s.meetings.meeting_day(row)
            _, hints, _ = notecheck.preview(subject + '\n' + body, segments, day, [], own, email=True)
            if hints['warnings']:
                mail['warnings'] = hints['warnings']
        return mail


router = APIRouter(tags=["ask"])
router.include_router(recipes.router)
authed = APIRouter(dependencies=[Depends(require_auth)])


def svc(state: AppState) -> Ask:
    return state.features["ask"]


@authed.post("/api/v1/ask")
async def ask(body: AskIn, state: AppState = Depends(get_state)) -> StreamingResponse:
    service = svc(state)
    turn = service.begin(body)  # raises 409 no_llm and the other request errors before any stream starts
    return StreamingResponse(service.answer(turn), media_type="text/event-stream", headers=SSE_HEADERS)


@authed.get("/api/v1/ask/threads")
def list_threads(
    meeting_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    rows, nxt = svc(state).list_threads(meeting_id, limit, cursor)
    return {"threads": rows, "next_cursor": nxt}


@authed.get("/api/v1/ask/threads/{thread_id}")
def get_thread(thread_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    service = svc(state)
    thread = service.thread(thread_id)
    return {**thread, "messages": service.messages(thread["id"])}


@authed.delete("/api/v1/ask/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, state: AppState = Depends(get_state)) -> Response:
    svc(state).delete_thread(thread_id)
    return Response(status_code=204)


@authed.post("/api/v1/meetings/{meeting_id}/follow-up")
async def follow_up(meeting_id: str, request: Request, response: Response,
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    response.headers['Cache-Control'] = 'no-store'
    return await svc(state).follow_up(meeting_id, review=signed_in(request))


router.include_router(authed)


def setup(state: AppState) -> None:
    state.db.apply("ask_001", SCHEMA)
    recipes.seed(state)
    state.features["ask"] = Ask(state)
