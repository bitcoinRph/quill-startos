"""Share links (docs/quill-0.2.md section 5.2).

A link gives read-only access to one meeting's AI notes and, if the owner
chose, its transcript. The token is shown once; only its SHA-256 is stored.

The public endpoint answers with the fields the contract lists and nothing
else: no audio, no user notes, no attendees, no ids. Revoked, expired and
unknown tokens give the same 404, so a caller cannot tell them apart.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..auth import LoginLimiter
from ..errors import ApiError, not_found
from ..state import AppState
from ..util import iso, new_id, normalize_id, parse_iso, utcnow

SCHEMA = """
CREATE TABLE shares (
    id TEXT PRIMARY KEY,
    token_sha256 TEXT NOT NULL UNIQUE,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    include_transcript INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX shares_meeting ON shares(meeting_id);
"""

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")
# Per client address and minute. Every request counts: the token cannot be guessed, but the page can be scraped.
PUBLIC_REQUESTS = 30
PUBLIC_WINDOW_S = 60.0


class RequestLimiter(LoginLimiter):
    """The sign-in limiter, counting requests, and forgetting addresses it has not seen for a window.

    Without the sweep a scan from many addresses would grow the table for as long as the server runs.
    """

    SWEEP_ABOVE = 5000

    def fail(self, who: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if len(self._failures) > self.SWEEP_ABOVE:
            for key in [k for k, q in self._failures.items() if not q or now - q[-1] > self.window_s]:
                del self._failures[key]
        super().fail(who, now)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Shares:
    def __init__(self, state: AppState) -> None:
        self.state = state
        self.db = state.db
        self.limiter = RequestLimiter(PUBLIC_REQUESTS, PUBLIC_WINDOW_S)

    @staticmethod
    def view(row: dict[str, Any]) -> dict[str, Any]:
        now = iso()
        active = row["revoked_at"] is None and (row["expires_at"] is None or row["expires_at"] > now)
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "include_transcript": bool(row["include_transcript"]),
            "expires_at": row["expires_at"],
            "created_at": row["created_at"],
            "revoked_at": row["revoked_at"],
            "active": active,
        }

    def create(self, meeting_id: str, include_transcript: bool, expires_in_days: int | None) -> tuple[dict[str, Any], str]:
        row = self.state.meetings.require(meeting_id)
        token = secrets.token_urlsafe(24)  # 32 url-safe characters
        now = utcnow()
        share_id = new_id("shr")
        self.db.execute(
            "INSERT INTO shares(id, token_sha256, meeting_id, include_transcript, expires_at, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                share_id, hash_token(token), row["id"], int(include_transcript),
                iso(now + timedelta(days=expires_in_days)) if expires_in_days else None, iso(now),
            ),
        )  # fmt: skip
        return self.view(self.db.one("SELECT * FROM shares WHERE id=?", (share_id,))), token  # type: ignore[arg-type]

    def of_meeting(self, meeting_id: str) -> list[dict[str, Any]]:
        row = self.state.meetings.require(meeting_id)
        rows = self.db.query("SELECT * FROM shares WHERE meeting_id=? ORDER BY created_at DESC, id", (row["id"],))
        return [self.view(r) for r in rows]

    def revoke(self, share_id: str) -> None:
        sid = normalize_id(share_id, "shr")
        row = self.db.one("SELECT * FROM shares WHERE id=?", (sid,)) if sid else None
        if row is None:
            raise not_found("share")
        self.db.execute("UPDATE shares SET revoked_at=COALESCE(revoked_at, ?) WHERE id=?", (iso(), row["id"]))

    def resolve(self, token: str) -> dict[str, Any] | None:
        """The live share for a token, or None for a malformed, unknown, revoked or expired one."""
        if not TOKEN_RE.match(token):
            return None
        digest = hash_token(token)
        row = self.db.one("SELECT * FROM shares WHERE token_sha256=?", (digest,))
        if row is None or not hmac.compare_digest(row["token_sha256"], digest):
            return None
        if row["revoked_at"] is not None:
            return None
        if row["expires_at"] is not None and parse_iso(row["expires_at"]) <= utcnow():
            return None
        return row

    def public_view(self, share: dict[str, Any]) -> dict[str, Any]:
        meetings = self.state.meetings
        meeting = meetings.require(share["meeting_id"])
        out: dict[str, Any] = {
            "title": meeting["title"],
            "started_at": meeting["started_at"],
            "duration_ms": meeting["duration_ms"],
            "speakers": meetings.speakers(meeting["id"]),
            "notes_md": meeting["ai_notes_md"],
        }
        if share["include_transcript"]:
            out["transcript"] = [
                {"speaker": s["speaker"], "start_ms": s["start_ms"], "end_ms": s["end_ms"], "text": s["text"]}
                for s in meetings.segments(meeting["id"], with_words=False)
            ]
        return out


def shares_of(state: AppState) -> Shares:
    return state.features["shares"]


class CreateShare(BaseModel):
    include_transcript: bool = False
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


router = APIRouter(tags=["shares"])
authed = [Depends(require_auth)]


@router.get("/api/v1/meetings/{meeting_id}/shares", dependencies=authed)
def list_shares(meeting_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"shares": shares_of(state).of_meeting(meeting_id)}


@router.post("/api/v1/meetings/{meeting_id}/shares", status_code=201, dependencies=authed)
def create_share(
    meeting_id: str, body: CreateShare, request: Request, state: AppState = Depends(get_state)
) -> dict[str, Any]:
    share, token = shares_of(state).create(meeting_id, body.include_transcript, body.expires_in_days)
    base = state.config.public_url or str(request.base_url).rstrip("/")
    return {**share, "url": f"{base}/#/s/{token}", "token": token}


@router.delete("/api/v1/shares/{share_id}", status_code=204, dependencies=authed)
def revoke_share(share_id: str, state: AppState = Depends(get_state)) -> Response:
    shares_of(state).revoke(share_id)
    return Response(status_code=204)


@router.get("/api/v1/public/shares/{token}")
def public_share(token: str, request: Request, response: Response, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """No sign-in. Rate limited per client address; a bad token is a plain 404."""
    svc = shares_of(state)
    who = request.client.host if request.client else "unknown"
    if svc.limiter.blocked(who):
        raise ApiError(429, "too_many_requests", "too many requests; try again in a minute")
    svc.limiter.fail(who)  # the limiter counts events; here every request is one
    share = svc.resolve(token)
    if share is None:
        raise not_found("share")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    return svc.public_view(share)


def setup(state: AppState) -> None:
    state.db.apply("shares_001", SCHEMA)
    state.features["shares"] = Shares(state)
