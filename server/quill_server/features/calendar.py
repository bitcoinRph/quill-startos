"""Calendar feeds with auto-join (docs/quill-0.2.md section 5.1).

A feed is an ICS URL. Every 5 minutes (and on demand) it is fetched and its
events from 12 hours ago to 30 days ahead are stored. When an event with an
allowed Jitsi link starts, and auto-join is on for the feed or the event, the
bot joins once.

The scheduler is one method, ``CalendarService.tick(now)``: tests call it with
a fake clock and a fake bot manager, the background loop calls it every 30 s.

Times: stored as UTC. A floating time (no zone in the feed) is read as UTC,
because the server has no way to know where the organizer was.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx
import icalendar
import recurring_ical_events
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..bot.urls import AllowedHost, BotError, parse_allowlist, parse_jitsi_url
from ..errors import ApiError, bad_request, not_found
from ..state import AppState
from ..util import iso, new_id, normalize_id, parse_iso, utcnow

log = logging.getLogger("quill.calendar")

SYNC_INTERVAL = timedelta(minutes=5)
TICK_SECONDS = 30.0
FIRST_TICK_DELAY_S = 2.0
LOOKBACK = timedelta(hours=12)
HORIZON = timedelta(days=30)
JOIN_GRACE = timedelta(minutes=10)
KEEP_PAST = timedelta(days=7)
MAX_FEED_BYTES = 5 * 1024 * 1024
FETCH_TIMEOUT_S = 15.0
SYNC_DEADLINE_S = 60.0
MAX_REDIRECTS = 5
MAX_EVENTS = 2000
MAX_ATTENDEES = 100
MAX_FEEDS = 50
MAX_JOIN_ATTEMPTS = 3
# A join that can never succeed on retry: stop at once instead of using the attempts.
FINAL_JOIN_CODES = {"already_joined", "host_not_allowed", "invalid_url", "bot_disabled", "misconfigured"}
REDIRECT_STATUS = {301, 302, 303, 307, 308}

SCHEMA = """
CREATE TABLE calendar_feeds (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    auto_join INTEGER NOT NULL DEFAULT 0,
    last_sync TEXT,            -- last successful sync
    last_error TEXT,           -- why the last attempt failed (never holds the feed URL)
    last_attempt TEXT,         -- so a failing feed is retried every 5 minutes, not every tick
    created_at TEXT NOT NULL
);

-- state: scheduled | joining | joined | failed | cancelled | all_day
-- ``occurrence`` is the original start of a recurring instance ('' for a single event), so a
-- moved instance stays the same row and the bot never joins it twice.
CREATE TABLE calendar_events (
    id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL REFERENCES calendar_feeds(id) ON DELETE CASCADE,
    uid TEXT NOT NULL,
    occurrence TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    url TEXT,
    attendees_json TEXT NOT NULL DEFAULT '[]',
    auto_join INTEGER,         -- NULL follows the feed
    meeting_id TEXT REFERENCES meetings(id) ON DELETE SET NULL,
    state TEXT NOT NULL DEFAULT 'scheduled',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    UNIQUE (feed_id, uid, occurrence)
);
CREATE INDEX calendar_events_start ON calendar_events(starts_at);
"""

_URL_RE = re.compile(r"""https?://[^\s<>"'\\]+""", re.IGNORECASE)
_TRAILING = ".,;:!?)]}"
_LINK_PROPS = ("LOCATION", "URL", "DESCRIPTION", "X-ALT-DESC")


class FeedError(Exception):
    """A feed that cannot be read. The message is safe to store and show: it never holds the URL."""


# --- feed address -------------------------------------------------------------


def normalize_feed_url(url: str) -> str:
    """``webcal://`` is https; anything but http(s) is refused."""
    url = (url or "").strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://") :]
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise FeedError("the feed address is not valid") from None
    if parts.scheme not in ("http", "https") or not host or len(url) > 2000:
        raise FeedError("the feed address must be an http(s) or webcal URL")
    return url


async def fetch_feed(client: httpx.AsyncClient, url: str) -> bytes:
    """GET with a size limit, following redirects by hand so that none can leave http(s)."""
    for _ in range(MAX_REDIRECTS + 1):
        async with client.stream("GET", url, headers={"accept": "text/calendar, */*;q=0.5"}) as resp:
            if resp.status_code in REDIRECT_STATUS:
                location = resp.headers.get("location")
                if not location:
                    raise FeedError("the feed redirected without a location")
                url = urljoin(url, location)
                if urlsplit(url).scheme not in ("http", "https"):
                    raise FeedError("the feed redirected to a non-http(s) address; refused")
                continue
            if resp.status_code != 200:
                raise FeedError(f"the feed answered HTTP {resp.status_code}")
            declared = resp.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_FEED_BYTES:
                raise FeedError("the feed is larger than 5 MB")
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_FEED_BYTES:
                    raise FeedError("the feed is larger than 5 MB")
            return bytes(body)
    raise FeedError("the feed redirected too many times")


# --- parsing ------------------------------------------------------------------


def _utc(value: date | datetime) -> datetime:
    """A moment in UTC; a plain date is midnight UTC; a floating time is read as UTC."""
    if not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _texts(prop: Any) -> list[str]:
    items = prop if isinstance(prop, list) else [prop]
    return [str(p) for p in items if p is not None]


def find_meeting_link(component: icalendar.Event, allowed: tuple[AllowedHost, ...]) -> str | None:
    """The first link in the event whose host the operator allowed.

    Looks in LOCATION, URL, DESCRIPTION and every ``X-`` property (Google and
    Microsoft put conference links there). Validation is the bot's own parser,
    so a link is kept only if the bot would join it.
    """
    if not allowed:
        return None
    names = [n for n in _LINK_PROPS if n in component]
    names += [n for n in component.keys() if str(n).upper().startswith("X-") and str(n).upper() not in names]
    for name in names:
        for text in _texts(component.get(name)):
            for match in _URL_RE.findall(html.unescape(text)):
                candidate = match.rstrip(_TRAILING)
                try:
                    parse_jitsi_url(candidate, allowed)
                except BotError:
                    continue
                return candidate
    return None


def _attendees(component: icalendar.Event) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    raw = component.get("ATTENDEE")
    for item in raw if isinstance(raw, list) else ([raw] if raw is not None else []):
        params = getattr(item, "params", {})
        if str(params.get("CUTYPE", "")).upper() in ("RESOURCE", "ROOM"):
            continue
        address = str(item).strip()
        email = address[7:] if address.lower().startswith("mailto:") else address
        email = email if "@" in email else ""
        name = str(params.get("CN", "")).strip()
        key = (email or name).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"name": name[:200], "email": email[:200]})
        if len(out) >= MAX_ATTENDEES:
            break
    return out


def _series_uids(calendar: icalendar.Calendar) -> set[str]:
    """UIDs that are recurring or have overridden instances; everything else is a single event."""
    uids: set[str] = set()
    for component in calendar.walk("VEVENT"):
        if any(p in component for p in ("RRULE", "RDATE", "RECURRENCE-ID")):
            uids.add(str(component.get("UID", "")))
    return uids


def parse_feed(
    data: bytes, window_start: datetime, window_end: datetime, allowed: tuple[AllowedHost, ...]
) -> list[dict[str, Any]]:
    """Events in the window as dicts ready to store. Raises FeedError for data that is not a calendar."""
    try:
        calendar = icalendar.Calendar.from_ical(data)
        occurrences = recurring_ical_events.of(calendar, skip_bad_series=True).between(window_start, window_end)
    except Exception as exc:
        log.info("calendar feed rejected: %s", type(exc).__name__)
        raise FeedError("the feed is not a valid calendar") from None
    series = _series_uids(calendar)
    events: list[dict[str, Any]] = []
    for component in occurrences:
        if len(events) >= MAX_EVENTS:
            break
        try:
            start_raw = component["DTSTART"].dt
            end_raw = component.end
            uid = str(component.get("UID", "")).strip()
            if not uid:
                continue
            all_day = not isinstance(start_raw, datetime)
            start, end = _utc(start_raw), _utc(end_raw)
            recurrence = component.get("RECURRENCE-ID")
            origin = _utc(recurrence.dt if recurrence is not None else start_raw)
            if str(component.get("STATUS", "")).upper() == "CANCELLED":
                state = "cancelled"
            else:
                state = "all_day" if all_day else "scheduled"
            events.append(
                {
                    "uid": uid[:500],
                    "occurrence": iso(origin) if uid in series else "",
                    "title": str(component.get("SUMMARY", "")).strip()[:300],
                    "starts_at": iso(start),
                    "ends_at": iso(max(start, end)),
                    "url": find_meeting_link(component, allowed),
                    "attendees": _attendees(component),
                    "state": state,
                }
            )
        except Exception:  # one odd event must not hide the rest of the feed
            log.info("skipped an unreadable calendar event")
    return events


# --- service ------------------------------------------------------------------


def _event_view(row: dict[str, Any]) -> dict[str, Any]:
    """``row`` comes from a query that also selects the feed's ``auto_join`` as ``feed_auto``."""
    override = None if row["auto_join"] is None else bool(row["auto_join"])
    effective = override if override is not None else bool(row["feed_auto"])
    return {
        "id": row["id"],
        "feed_id": row["feed_id"],
        "title": row["title"],
        "starts_at": row["starts_at"],
        "ends_at": row["ends_at"],
        "url": row["url"],
        "attendees": json.loads(row["attendees_json"]),
        "auto_join": override,
        "auto_join_effective": effective,
        "meeting_id": row["meeting_id"],
        "state": row["state"],
    }


def _feed_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "url": row["url"],
        "auto_join": bool(row["auto_join"]),
        "last_sync": row["last_sync"],
        "last_error": row["last_error"],
    }


class CalendarService:
    def __init__(
        self,
        state: AppState,
        *,
        clock: Callable[[], datetime] = utcnow,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        get_bot: Callable[[], Any] | None = None,
    ) -> None:
        self.state = state
        self.db = state.db
        self.clock = clock
        self.client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=FETCH_TIMEOUT_S, follow_redirects=False)
        )
        self.get_bot = get_bot or state.get_bot
        self._locks: dict[str, asyncio.Lock] = {}
        self._tick_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None

    # --- feeds ---

    def feeds(self) -> list[dict[str, Any]]:
        return [_feed_view(r) for r in self.db.query("SELECT * FROM calendar_feeds ORDER BY created_at, id")]

    def feed_row(self, feed_id: str) -> dict[str, Any]:
        cid = normalize_id(feed_id, "cal")
        row = self.db.one("SELECT * FROM calendar_feeds WHERE id=?", (cid,)) if cid else None
        if row is None:
            raise not_found("calendar feed")
        return row

    def feed(self, feed_id: str) -> dict[str, Any]:
        return _feed_view(self.feed_row(feed_id))

    @staticmethod
    def check_url(url: str) -> str:
        try:
            return normalize_feed_url(url)
        except FeedError as exc:
            raise ApiError(422, "invalid_url", str(exc)) from None

    def create_feed(self, name: str, url: str, auto_join: bool) -> dict[str, Any]:
        if self.db.scalar("SELECT COUNT(*) FROM calendar_feeds") >= MAX_FEEDS:
            raise ApiError(409, "limit_reached", f"at most {MAX_FEEDS} calendar feeds")
        feed_id = new_id("cal")
        self.db.execute(
            "INSERT INTO calendar_feeds(id, name, url, auto_join, created_at) VALUES (?,?,?,?,?)",
            (feed_id, name.strip(), self.check_url(url), int(auto_join), iso(self.clock())),
        )
        return self.feed_row(feed_id)

    def update_feed(self, feed_id: str, name: str | None, url: str | None, auto_join: bool | None) -> dict[str, Any]:
        row = self.feed_row(feed_id)
        sets: dict[str, Any] = {}
        if name is not None:
            sets["name"] = name.strip()
        if url is not None:
            sets["url"] = self.check_url(url)
            sets["last_error"] = None
        if auto_join is not None:
            sets["auto_join"] = int(auto_join)
        if sets:
            cols = ", ".join(f"{k}=?" for k in sets)
            self.db.execute(f"UPDATE calendar_feeds SET {cols} WHERE id=?", (*sets.values(), row["id"]))
        return self.feed_row(row["id"])

    def delete_feed(self, feed_id: str) -> None:
        row = self.feed_row(feed_id)
        self.db.execute("DELETE FROM calendar_feeds WHERE id=?", (row["id"],))  # events cascade
        self._locks.pop(row["id"], None)

    # --- sync ---

    async def sync_feed(self, feed_id: str, now: datetime | None = None) -> dict[str, Any]:
        """Fetch and store one feed. Errors go to ``last_error``; they are never raised."""
        row = self.feed_row(feed_id)
        lock = self._locks.setdefault(row["id"], asyncio.Lock())
        async with lock:
            now = now or self.clock()
            error: str | None = None
            events: list[dict[str, Any]] = []
            try:
                async with asyncio.timeout(SYNC_DEADLINE_S):
                    events = await self._read(row["url"], now)
            except FeedError as exc:
                error = str(exc)
            except httpx.HTTPError as exc:
                error = f"could not reach the feed ({type(exc).__name__})"
            except TimeoutError:
                error = "the feed took too long to answer"
            except Exception:
                log.exception("calendar sync failed")
                error = "unexpected error while reading the feed"
            if error is None:
                self._store(row["id"], events, now)
            self.db.execute(
                "UPDATE calendar_feeds SET last_attempt=?, last_error=?, "
                "last_sync=CASE WHEN ? IS NULL THEN ? ELSE last_sync END WHERE id=?",
                (iso(now), error, error, iso(now), row["id"]),
            )
            return self.feed(row["id"])

    async def _read(self, url: str, now: datetime) -> list[dict[str, Any]]:
        allowed = parse_allowlist(self.state.config.jitsi_domains)
        async with self.client_factory() as client:
            data = await fetch_feed(client, normalize_feed_url(url))
        # Recurrence expansion is CPU work: keep it off the event loop.
        return await asyncio.to_thread(parse_feed, data, now - LOOKBACK, now + HORIZON, allowed)

    def _store(self, feed_id: str, events: list[dict[str, Any]], now: datetime) -> None:
        window_start, window_end = iso(now - LOOKBACK), iso(now + HORIZON)
        seen: set[tuple[str, str]] = set()
        with self.db.transaction():
            for ev in events:
                seen.add((ev["uid"], ev["occurrence"]))
                self._upsert(feed_id, ev)
            # Gone from the feed: drop what never ran. A joined event keeps its row (and its meeting link).
            stale = self.db.query(
                "SELECT id, uid, occurrence FROM calendar_events WHERE feed_id=? AND starts_at>=? AND starts_at<? "
                "AND meeting_id IS NULL AND state IN ('scheduled','cancelled','all_day','failed')",
                (feed_id, window_start, window_end),
            )
            for row in stale:
                if (row["uid"], row["occurrence"]) not in seen:
                    self.db.execute("DELETE FROM calendar_events WHERE id=?", (row["id"],))
            self.db.execute(
                "DELETE FROM calendar_events WHERE feed_id=? AND meeting_id IS NULL AND ends_at<?",
                (feed_id, iso(now - KEEP_PAST)),
            )

    def _upsert(self, feed_id: str, ev: dict[str, Any]) -> None:
        existing = self.db.one(
            "SELECT * FROM calendar_events WHERE feed_id=? AND uid=? AND occurrence=?",
            (feed_id, ev["uid"], ev["occurrence"]),
        )
        values = (ev["title"], ev["starts_at"], ev["ends_at"], ev["url"], json.dumps(ev["attendees"]))
        if existing is None:
            self.db.execute(
                "INSERT INTO calendar_events(id, feed_id, uid, occurrence, title, starts_at, ends_at, url, "
                "attendees_json, state) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (new_id("evt"), feed_id, ev["uid"], ev["occurrence"], *values, ev["state"]),
            )
            return
        state, attempts = existing["state"], existing["attempts"]
        if state in ("joining", "joined"):
            pass  # the bot already went; a later cancellation or move does not undo that
        elif ev["state"] == "cancelled":
            state = "cancelled"
        elif state in ("cancelled", "all_day") or ev["state"] == "all_day":
            state, attempts = ev["state"], 0
        elif state == "failed" and existing["starts_at"] != ev["starts_at"]:
            state, attempts = "scheduled", 0  # moved: a new start deserves a new try
        self.db.execute(
            "UPDATE calendar_events SET title=?, starts_at=?, ends_at=?, url=?, attendees_json=?, state=?, "
            "attempts=? WHERE id=?",
            (*values, state, attempts, existing["id"]),
        )

    async def sync_due(self, now: datetime) -> None:
        cutoff = iso(now - SYNC_INTERVAL)
        due = self.db.query(
            "SELECT id FROM calendar_feeds WHERE last_attempt IS NULL OR last_attempt<=? ORDER BY created_at, id",
            (cutoff,),
        )
        for row in due:
            try:
                await self.sync_feed(row["id"], now)
            except ApiError:
                continue  # deleted while we were syncing others

    # --- auto-join ---

    async def join_due(self, now: datetime) -> None:
        """Send the bot to every event that has just started and has auto-join on."""
        rows = self.db.query(
            "SELECT e.*, f.auto_join AS feed_auto FROM calendar_events e JOIN calendar_feeds f ON f.id=e.feed_id "
            "WHERE e.state='scheduled' AND e.url IS NOT NULL AND e.starts_at<=? AND e.starts_at>=? "
            "ORDER BY e.starts_at, e.id",
            (iso(now), iso(now - JOIN_GRACE)),
        )
        for row in rows:
            effective = row["auto_join"] if row["auto_join"] is not None else row["feed_auto"]
            if effective:
                await self._join(row)

    async def _join(self, row: dict[str, Any]) -> None:
        # The claim is what makes a join happen once, even with two ticks at the same time.
        claimed = self.db.execute(
            "UPDATE calendar_events SET state='joining' WHERE id=? AND state='scheduled'", (row["id"],)
        )
        if claimed.rowcount != 1:
            return
        bot = self.get_bot()
        if bot is None:
            self._release(row["id"], "scheduled", row["attempts"], "the Jitsi bot is disabled or not installed")
            return
        try:
            meeting_id = await bot.join(row["url"], row["title"] or None, None, None)
        except Exception as exc:
            code = getattr(exc, "code", None)
            message = f"{code}: {getattr(exc, 'message', None) or exc}" if code else f"{type(exc).__name__}: {exc}"
            attempts = row["attempts"] + 1
            final = code in FINAL_JOIN_CODES or attempts >= MAX_JOIN_ATTEMPTS
            log.warning("calendar auto-join of %s failed: %s", row["id"], message)
            self._release(row["id"], "failed" if final else "scheduled", attempts, message[:300])
            return
        self.db.execute(
            "UPDATE calendar_events SET state='joined', meeting_id=?, attempts=attempts+1, error=NULL WHERE id=?",
            (meeting_id, row["id"]),
        )
        self._decorate_meeting(meeting_id, row)

    def _release(self, event_id: str, state: str, attempts: int, error: str) -> None:
        self.db.execute(
            "UPDATE calendar_events SET state=?, attempts=?, error=? WHERE id=?", (state, attempts, error, event_id)
        )

    def _decorate_meeting(self, meeting_id: str, row: dict[str, Any]) -> None:
        """The bot made the meeting with a title only; add the attendees and the link back to the calendar."""
        try:
            link = urlsplit(row["url"])._replace(query="", fragment="").geturl()  # a JWT stays out of the meeting
            self.state.meetings.update(meeting_id, attendees=json.loads(row["attendees_json"]), calendar_url=link)
        except Exception:
            log.exception("could not add the calendar event to meeting %s", meeting_id)

    # --- loop ---

    async def tick(self, now: datetime | None = None) -> None:
        """One scheduler step: sync the feeds that are due, then join what has started."""
        async with self._tick_lock:
            now = now or self.clock()
            try:
                await self.sync_due(now)
            except Exception:
                log.exception("calendar sync step failed")
            await self.join_due(now)

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_TICK_DELAY_S)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("calendar tick failed")
            await asyncio.sleep(TICK_SECONDS)

    async def start(self) -> None:
        # The process that held a 'joining' claim is gone, and its bot with it.
        self.db.execute("UPDATE calendar_events SET state='scheduled' WHERE state='joining' AND meeting_id IS NULL")
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # --- events ---

    def events(self, start: datetime, end: datetime, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT e.*, f.auto_join AS feed_auto FROM calendar_events e JOIN calendar_feeds f ON f.id=e.feed_id "
            "WHERE e.starts_at<? AND e.ends_at>=? ORDER BY e.starts_at, e.id LIMIT ?",
            (iso(end), iso(start), limit),
        )
        return [_event_view(r) for r in rows]

    def event_row(self, event_id: str) -> dict[str, Any]:
        eid = normalize_id(event_id, "evt")
        row = (
            self.db.one(
                "SELECT e.*, f.auto_join AS feed_auto FROM calendar_events e JOIN calendar_feeds f ON f.id=e.feed_id "
                "WHERE e.id=?",
                (eid,),
            )
            if eid
            else None
        )
        if row is None:
            raise not_found("calendar event")
        return row

    def set_event_auto_join(self, event_id: str, value: bool | None) -> dict[str, Any]:
        row = self.event_row(event_id)
        self.db.execute(
            "UPDATE calendar_events SET auto_join=? WHERE id=?", (None if value is None else int(value), row["id"])
        )
        return _event_view(self.event_row(row["id"]))

    def upcoming(self, limit: int) -> list[dict[str, Any]]:
        """Timed events that have not ended, soonest first. All-day and cancelled events are left out."""
        rows = self.db.query(
            "SELECT e.*, f.auto_join AS feed_auto FROM calendar_events e JOIN calendar_feeds f ON f.id=e.feed_id "
            "WHERE e.ends_at>=? AND e.state NOT IN ('cancelled','all_day') ORDER BY e.starts_at, e.id LIMIT ?",
            (iso(self.clock()), limit),
        )
        return [_event_view(r) for r in rows]


# --- routes -------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/calendar", tags=["calendar"], dependencies=[Depends(require_auth)])


def service(state: AppState) -> CalendarService:
    return state.features["calendar"]


class FeedBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2000)
    auto_join: bool = False


class FeedPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    auto_join: bool | None = None


class EventPatch(BaseModel):
    auto_join: bool | None  # required: null means "follow the feed"


@router.get("/feeds")
def list_feeds(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"feeds": service(state).feeds()}


@router.post("/feeds", status_code=201)
async def create_feed(body: FeedBody, state: AppState = Depends(get_state)) -> dict[str, Any]:
    svc = service(state)
    feed = svc.create_feed(body.name, body.url, body.auto_join)
    return await svc.sync_feed(feed["id"])  # a bad feed is created with its error shown, not refused


@router.patch("/feeds/{feed_id}")
async def patch_feed(feed_id: str, body: FeedPatch, state: AppState = Depends(get_state)) -> dict[str, Any]:
    svc = service(state)
    svc.update_feed(feed_id, body.name, body.url, body.auto_join)
    return await svc.sync_feed(feed_id) if body.url is not None else svc.feed(feed_id)


@router.delete("/feeds/{feed_id}", status_code=204)
def delete_feed(feed_id: str, state: AppState = Depends(get_state)) -> Response:
    service(state).delete_feed(feed_id)
    return Response(status_code=204)


@router.post("/feeds/{feed_id}/sync")
async def sync_feed(feed_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return await service(state).sync_feed(feed_id)


@router.get("/events")
def list_events(
    from_: str | None = Query(None, alias="from"),
    to: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    svc = service(state)
    now = svc.clock()
    try:
        start = parse_iso(from_) if from_ else now
        end = parse_iso(to) if to else start + timedelta(days=7)
    except ValueError:
        raise bad_request("from and to must be ISO dates or times") from None
    if end <= start:
        raise bad_request("to must be after from")
    return {"events": svc.events(start, end, limit)}


@router.patch("/events/{event_id}")
def patch_event(event_id: str, body: EventPatch, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return service(state).set_event_auto_join(event_id, body.auto_join)


# --- MCP ----------------------------------------------------------------------


def upcoming_tool(svc: CalendarService) -> Callable[..., str]:
    def list_upcoming_meetings(limit: int = 10) -> str:
        """Upcoming calendar events, soonest first, one per line: event id | start (UTC) | title | join link or "no link" | auto-join on/off | state. Use the link with join_meeting."""
        if not svc.feeds():
            return "no calendar feeds are configured"
        events = svc.upcoming(max(1, min(limit, 50)))
        if not events:
            return "no upcoming meetings"
        return "\n".join(
            f"{e['id']} | {e['starts_at'].replace('T', ' ').removesuffix('Z')} UTC | {e['title'] or '(no title)'} | "
            f"{e['url'] or 'no link'} | auto-join {'on' if e['auto_join_effective'] else 'off'} | {e['state']}"
            for e in events
        )

    return list_upcoming_meetings


def setup(state: AppState) -> None:
    state.db.apply("calendar_001", SCHEMA)
    svc = CalendarService(state)
    state.features["calendar"] = svc
    state.mcp_tools.append(("list_upcoming_meetings", upcoming_tool(svc)))


async def start(state: AppState) -> None:
    await state.features["calendar"].start()


async def stop(state: AppState) -> None:
    await state.features["calendar"].stop()
