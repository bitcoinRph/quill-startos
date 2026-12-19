"""Calendar feeds: parsing, sync, the auto-join scheduler, routes and the MCP tool."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

import httpx
import pytest

from quill_server.bot.urls import BotError
from quill_server.features import calendar as cal
from quill_server.state import AppState
from quill_server.util import iso

from .conftest import FakeEngine, make_config, state_of

T0 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
ROOM = "https://meet.example.com/Standup"


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


class FakeBot:
    """The manager's ``join`` as the calendar calls it; records every call."""

    def __init__(self, state: AppState, fail: Exception | None = None) -> None:
        self.state, self.fail, self.joins = state, fail, []

    async def join(self, url, title, display_name, password) -> str:
        if self.fail is not None:
            raise self.fail
        self.joins.append((url, title))
        await asyncio.sleep(0)  # a real join awaits a browser: let a second tick try to overlap
        return await self.state.hub.create_meeting(title or "Jitsi call", "bot")


def stamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


def vevent(uid: str, start: datetime, minutes: int = 60, summary: str = "Standup", *lines: str, location: str = ROOM) -> str:
    body = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTART:{stamp(start)}",
        f"DTEND:{stamp(start + timedelta(minutes=minutes))}",
        f"SUMMARY:{summary}",
    ]
    if location:
        body.append(f"LOCATION:{location}")
    body += lines
    body.append("END:VEVENT")
    return "\r\n".join(body)


def ics(*events: str) -> str:
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//EN", *events, "END:VCALENDAR", ""])


class Feed:
    """A calendar server the tests can change between syncs."""

    def __init__(self) -> None:
        self.body: bytes | str = ics()
        self.status = 200
        self.requests: list[httpx.Request] = []
        self.handler: Callable[[httpx.Request], httpx.Response] | None = None

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.handler is not None:
            return self.handler(request)
        body = self.body.encode() if isinstance(self.body, str) else self.body
        return httpx.Response(self.status, content=body, headers={"content-type": "text/calendar"})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.respond), follow_redirects=False)


@pytest.fixture
def env(tmp_path: Path) -> Iterator[tuple[AppState, Clock, Feed, FakeBot, cal.CalendarService]]:
    state = AppState.create(make_config(tmp_path, jitsi_domains=("meet.example.com",)), engine=FakeEngine())
    clock, feed = Clock(), Feed()
    bot = FakeBot(state)
    svc = cal.CalendarService(state, clock=clock, client_factory=feed.client, get_bot=lambda: bot)
    yield state, clock, feed, bot, svc
    state.db.close()


def add_feed(svc: cal.CalendarService, auto_join: bool = True, url: str = "https://cal.example.org/a.ics") -> str:
    return svc.create_feed("Work", url, auto_join)["id"]


def events(state: AppState) -> list[dict]:
    return state.db.query("SELECT * FROM calendar_events ORDER BY starts_at, uid")


# --- the scheduler -----------------------------------------------------------


async def test_an_event_that_starts_now_joins_exactly_once_across_ticks_and_a_restart(env):
    state, clock, feed, bot, svc = env
    attendees = (
        "ATTENDEE;CN=Ann Lee:mailto:ann@example.org",
        "ATTENDEE:mailto:bob@example.org",
        "ATTENDEE;CUTYPE=ROOM;CN=Big room:mailto:room1@example.org",
    )
    feed.body = ics(vevent("e1", clock.now - timedelta(minutes=1), 60, "Weekly sync", *attendees))
    add_feed(svc)
    for _ in range(6):  # three minutes of 30 s ticks, with a feed re-sync in the first
        await svc.tick()
        clock.advance(seconds=30)
    assert bot.joins == [(ROOM, "Weekly sync")]
    (event,) = events(state)
    assert event["state"] == "joined" and event["meeting_id"]
    meeting = state.meetings.require(event["meeting_id"])
    assert meeting["title"] == "Weekly sync"
    assert meeting["calendar_url"] == ROOM
    assert json.loads(meeting["attendees_json"]) == [
        {"name": "Ann Lee", "email": "ann@example.org"},
        {"name": "", "email": "bob@example.org"},
    ]  # the room is not a person

    # A restart of the feature: a new service on the same database, and a re-sync past the 5-minute mark.
    clock.advance(minutes=6)
    again = cal.CalendarService(state, clock=clock, client_factory=feed.client, get_bot=lambda: bot)
    await again.start()
    await again.stop()
    for _ in range(3):
        await again.tick()
    assert len(bot.joins) == 1
    assert events(state)[0]["state"] == "joined"  # the sync did not reset it


async def test_two_ticks_at_the_same_time_join_once(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now))
    add_feed(svc)
    other = cal.CalendarService(state, clock=clock, client_factory=feed.client, get_bot=lambda: bot)
    await asyncio.gather(svc.tick(), other.tick(), svc.tick())
    assert len(bot.joins) == 1


async def test_the_join_window_is_ten_minutes(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(
        vevent("late", clock.now - timedelta(minutes=11), 120, "Eleven minutes old", location="https://meet.example.com/Late"),
        vevent("edge", clock.now - timedelta(minutes=10), 120, "Ten minutes old", location="https://meet.example.com/Edge"),
        vevent("soon", clock.now + timedelta(minutes=5), 60, "Not yet", location="https://meet.example.com/Soon"),
    )
    add_feed(svc)
    await svc.tick()
    assert [t for _, t in bot.joins] == ["Ten minutes old"]
    by_uid = {e["uid"]: e for e in events(state)}
    assert by_uid["late"]["state"] == "scheduled" and by_uid["soon"]["state"] == "scheduled"
    clock.advance(minutes=5)  # now the third one starts
    await svc.tick()
    assert [t for _, t in bot.joins] == ["Ten minutes old", "Not yet"]
    assert by_uid["late"]["meeting_id"] is None


async def test_a_host_that_is_not_allowed_gives_no_url_and_never_joins(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(
        vevent("a", clock.now, 60, "Elsewhere", location="https://evil.example.net/Room"),
        vevent("b", clock.now, 60, "Other port", location="https://meet.example.com:8443/Room"),
        vevent("c", clock.now, 60, "Plain http", location="http://meet.example.com/Room"),
        vevent("d", clock.now, 60, "No link", location="Room 4"),
    )
    add_feed(svc)
    await svc.tick()
    assert [e["url"] for e in events(state)] == [None] * 4
    assert bot.joins == []


async def test_links_are_found_in_location_url_description_and_x_properties(env):
    state, clock, feed, bot, svc = env
    soon = clock.now + timedelta(hours=1)
    feed.body = ics(
        vevent("loc", soon, 60, "A", location="https://meet.example.com/InLocation"),
        vevent("url", soon, 60, "B", "URL:https://meet.example.com/InUrl", location=""),
        vevent(
            "desc", soon, 60, "C",
            r"DESCRIPTION:Call us: https://evil.example.net/x and then\nhttps://meet.example.com/InDescription?a=1&amp;b=2.",
            location="",
        ),  # fmt: skip
        vevent("x", soon, 60, "D", "X-GOOGLE-CONFERENCE:https://meet.example.com/InX", location=""),
        vevent("first", soon, 60, "E", "URL:https://meet.example.com/Second", location="https://meet.example.com/First"),
    )
    add_feed(svc, auto_join=False)
    await svc.tick()
    urls = {e["uid"]: e["url"] for e in events(state)}
    assert urls == {
        "loc": "https://meet.example.com/InLocation",
        "url": "https://meet.example.com/InUrl",
        "desc": "https://meet.example.com/InDescription?a=1&b=2",  # entity decoded, trailing dot dropped
        "x": "https://meet.example.com/InX",
        "first": "https://meet.example.com/First",  # LOCATION comes first
    }


@pytest.mark.parametrize(
    "feed_on, override, joins",
    [(False, None, False), (True, None, True), (False, True, True), (True, False, False), (True, True, True)],
)
async def test_per_event_auto_join_overrides_the_feed(env, feed_on, override, joins):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now + timedelta(minutes=2)))
    add_feed(svc, auto_join=feed_on)
    await svc.tick()
    svc.set_event_auto_join(events(state)[0]["id"], override)
    clock.advance(minutes=3)
    await svc.tick()
    assert bool(bot.joins) is joins


async def test_changing_the_feed_setting_changes_events_that_follow_it(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now + timedelta(minutes=2)))
    feed_id = add_feed(svc, auto_join=False)
    await svc.tick()
    svc.update_feed(feed_id, None, None, True)
    clock.advance(minutes=3)
    await svc.tick()
    assert len(bot.joins) == 1


async def test_an_all_day_event_never_joins_even_when_forced(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(
        "\r\n".join(
            [
                "BEGIN:VEVENT", "UID:day", "DTSTART;VALUE=DATE:20261219", "DTEND;VALUE=DATE:20261220",
                "SUMMARY:Offsite", f"LOCATION:{ROOM}", "END:VEVENT",
            ]
        )  # fmt: skip
    )
    add_feed(svc)
    await svc.tick()
    (event,) = events(state)
    assert event["state"] == "all_day" and event["url"] == ROOM
    svc.set_event_auto_join(event["id"], True)
    await svc.tick()
    assert bot.joins == []


async def test_a_cancelled_event_does_not_join_and_can_come_back(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now + timedelta(minutes=2), 60, "Standup", "STATUS:CANCELLED"))
    add_feed(svc)
    await svc.tick()
    assert events(state)[0]["state"] == "cancelled"
    clock.advance(minutes=3)
    await svc.tick()
    assert bot.joins == []
    feed.body = ics(vevent("e1", clock.now - timedelta(minutes=3), 60, "Standup", "STATUS:CONFIRMED"))
    clock.advance(minutes=6)  # past the sync interval
    await svc.tick()
    assert len(bot.joins) == 1  # reinstated and still inside the window


async def test_recurring_events_with_zones_exceptions_and_exdates(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(
        "\r\n".join(
            [
                "BEGIN:VEVENT", "UID:daily",
                "DTSTART;TZID=Europe/Berlin:20261220T100000", "DTEND;TZID=Europe/Berlin:20261220T103000",
                "RRULE:FREQ=DAILY;COUNT=5", "EXDATE;TZID=Europe/Berlin:20261222T100000",
                "SUMMARY:Daily", f"LOCATION:{ROOM}", "END:VEVENT",
                # the 21st moved to the afternoon
                "BEGIN:VEVENT", "UID:daily", "RECURRENCE-ID;TZID=Europe/Berlin:20261221T100000",
                "DTSTART;TZID=Europe/Berlin:20261221T150000", "DTEND;TZID=Europe/Berlin:20261221T153000",
                "SUMMARY:Daily (moved)", f"LOCATION:{ROOM}", "END:VEVENT",
                # the 23rd cancelled
                "BEGIN:VEVENT", "UID:daily", "RECURRENCE-ID;TZID=Europe/Berlin:20261223T100000",
                "DTSTART;TZID=Europe/Berlin:20261223T100000", "STATUS:CANCELLED", "SUMMARY:Daily", "END:VEVENT",
            ]
        )  # fmt: skip
    )
    add_feed(svc)
    await svc.tick()
    rows = [(e["starts_at"], e["title"], e["state"]) for e in events(state)]
    assert rows == [
        ("2026-12-20T09:00:00Z", "Daily", "scheduled"),  # CET is UTC+1
        ("2026-12-21T14:00:00Z", "Daily (moved)", "scheduled"),
        ("2026-12-23T09:00:00Z", "Daily", "cancelled"),
        ("2026-12-24T09:00:00Z", "Daily", "scheduled"),
    ]  # the 22nd (EXDATE) is gone


async def test_a_moved_instance_that_already_joined_is_not_joined_again(env):
    state, clock, feed, bot, svc = env
    rule = ["RRULE:FREQ=DAILY;COUNT=3"]
    feed.body = ics(vevent("daily", clock.now, 60, "Daily", *rule))
    add_feed(svc)
    await svc.tick()
    assert len(bot.joins) == 1
    # The organizer moves today's instance by five minutes after the bot went in.
    moved = vevent(
        "daily", clock.now + timedelta(minutes=5), 60, "Daily",
        f"RECURRENCE-ID:{stamp(clock.now)}",
    )  # fmt: skip
    feed.body = ics(vevent("daily", clock.now, 60, "Daily", *rule), moved)
    clock.advance(minutes=6)
    await svc.tick()
    assert len(bot.joins) == 1


async def test_events_removed_from_the_feed_go_but_a_joined_one_stays(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(
        vevent("now", clock.now, 60, "Joined", location="https://meet.example.com/A"),
        vevent("later", clock.now + timedelta(days=2), 60, "Later", location="https://meet.example.com/B"),
    )
    add_feed(svc)
    await svc.tick()
    feed.body = ics()
    clock.advance(minutes=6)
    await svc.tick()
    assert [e["uid"] for e in events(state)] == ["now"]


async def test_a_deleted_meeting_leaves_the_event_but_not_the_link(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now))
    add_feed(svc)
    await svc.tick()
    state.meetings.delete(events(state)[0]["meeting_id"])
    (event,) = events(state)
    assert event["meeting_id"] is None and event["state"] == "joined"
    clock.advance(minutes=6)
    await svc.tick()
    assert len(bot.joins) == 1  # deleting the recording does not send the bot back in


async def test_deleting_a_feed_removes_its_events(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now + timedelta(hours=1)))
    feed_id = add_feed(svc)
    await svc.sync_feed(feed_id)
    assert len(events(state)) == 1
    svc.delete_feed(feed_id)
    assert events(state) == []


# --- join failures ------------------------------------------------------------


async def test_a_failed_join_is_retried_a_few_times_then_given_up(env):
    state, clock, feed, bot, svc = env
    bot.fail = BotError("launch_failed", "could not start the browser: no display")
    feed.body = ics(vevent("e1", clock.now))
    add_feed(svc)
    for _ in range(5):
        await svc.tick()
    (event,) = events(state)
    assert event["state"] == "failed" and event["attempts"] == cal.MAX_JOIN_ATTEMPTS
    assert "launch_failed" in event["error"]
    bot.fail = None
    await svc.tick()
    assert bot.joins == []  # failed is final until the event moves


async def test_a_join_that_cannot_work_is_not_retried(env):
    state, clock, feed, bot, svc = env
    bot.fail = BotError("already_joined", "a bot is already in that meeting")
    feed.body = ics(vevent("e1", clock.now))
    add_feed(svc)
    await svc.tick()
    (event,) = events(state)
    assert event["state"] == "failed" and event["attempts"] == 1


async def test_without_a_bot_the_event_waits_and_joins_once_there_is_one(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now))
    add_feed(svc)
    live: list = [None]
    svc.get_bot = lambda: live[0]
    await svc.tick()
    assert events(state)[0]["state"] == "scheduled" and "disabled" in events(state)[0]["error"]
    live[0] = bot
    await svc.tick()
    assert len(bot.joins) == 1


async def test_a_join_claim_left_by_a_crash_is_reopened_on_start(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(vevent("e1", clock.now))
    add_feed(svc, auto_join=False)
    await svc.tick()
    state.db.execute("UPDATE calendar_events SET state='joining'")
    await svc.start()
    await svc.stop()
    assert events(state)[0]["state"] == "scheduled"


# --- fetching ----------------------------------------------------------------


async def test_a_feed_error_is_stored_and_never_raised(env):
    state, clock, feed, bot, svc = env
    feed_id = add_feed(svc, url="https://cal.example.org/secret-token/a.ics")
    feed.status = 500
    out = await svc.sync_feed(feed_id)
    assert out["last_error"] == "the feed answered HTTP 500" and out["last_sync"] is None
    feed.handler = lambda r: (_ for _ in ()).throw(httpx.ConnectError("boom secret-token"))
    out = await svc.sync_feed(feed_id)
    assert out["last_error"] == "could not reach the feed (ConnectError)"
    feed.handler = None
    feed.status, feed.body = 200, "this is not a calendar"
    assert (await svc.sync_feed(feed_id))["last_error"] == "the feed is not a valid calendar"
    feed.body = ics()
    out = await svc.sync_feed(feed_id)
    assert out["last_error"] is None and out["last_sync"]
    await svc.tick()  # and the loop step is fine with all of that


async def test_a_broken_feed_does_not_stop_the_other_feeds_or_the_joins(env):
    state, clock, feed, bot, svc = env
    other = Feed()
    other.status = 500
    good_id = add_feed(svc, url="https://good.example.org/a.ics")
    bad_id = add_feed(svc, url="https://bad.example.org/a.ics")
    feed.handler = lambda r: (
        other.respond(r) if r.url.host == "bad.example.org" else httpx.Response(200, content=ics(vevent("e1", clock.now)).encode())
    )
    await svc.tick()
    assert svc.feed(bad_id)["last_error"] and svc.feed(good_id)["last_error"] is None
    assert len(bot.joins) == 1


async def test_webcal_is_fetched_over_https(env):
    state, clock, feed, bot, svc = env
    feed_id = add_feed(svc, url="webcal://cal.example.org/a.ics")
    await svc.sync_feed(feed_id)
    assert [str(r.url) for r in feed.requests] == ["https://cal.example.org/a.ics"]


async def test_a_redirect_to_another_scheme_is_refused(env):
    state, clock, feed, bot, svc = env
    feed_id = add_feed(svc)
    for target in ("file:///etc/passwd", "ftp://example.org/a.ics", "webcal://example.org/a.ics", "gopher://x/"):
        feed.handler = lambda r, t=target: httpx.Response(302, headers={"location": t})
        out = await svc.sync_feed(feed_id)
        assert out["last_error"] == "the feed redirected to a non-http(s) address; refused", target
    assert len(feed.requests) == 4  # never fetched the target


async def test_http_redirects_are_followed_a_few_times_only(env):
    state, clock, feed, bot, svc = env
    feed_id = add_feed(svc)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/final.ics":
            return httpx.Response(200, content=ics().encode())
        return httpx.Response(301, headers={"location": "/final.ics" if request.url.path == "/hop2" else "/hop2"})

    feed.handler = handler
    assert (await svc.sync_feed(feed_id))["last_error"] is None
    feed.handler = lambda r: httpx.Response(302, headers={"location": "/again"})
    assert (await svc.sync_feed(feed_id))["last_error"] == "the feed redirected too many times"


async def test_a_feed_over_five_megabytes_is_refused(env):
    state, clock, feed, bot, svc = env
    feed_id = add_feed(svc)
    feed.body = b"x" * (cal.MAX_FEED_BYTES + 1)  # honest content-length
    assert (await svc.sync_feed(feed_id))["last_error"] == "the feed is larger than 5 MB"

    def no_length(request: httpx.Request) -> httpx.Response:
        async def chunks():
            for _ in range(6):
                yield b"y" * (1024 * 1024)

        return httpx.Response(200, content=chunks())  # chunked: no content-length to check up front

    feed.handler = no_length
    assert (await svc.sync_feed(feed_id))["last_error"] == "the feed is larger than 5 MB"


async def test_a_feed_just_under_the_limit_is_read(env):
    state, clock, feed, bot, svc = env
    feed_id = add_feed(svc)
    padding = "\r\n".join(["COMMENT:" + "b" * 70] * 60000)  # about 4.3 MB of ignored lines
    feed.body = ics(vevent("e1", clock.now + timedelta(hours=1), 60, "Big", padding))
    assert len(feed.body) < cal.MAX_FEED_BYTES
    assert (await svc.sync_feed(feed_id))["last_error"] is None
    assert len(events(state)) == 1


async def test_a_failing_feed_is_retried_every_five_minutes_not_every_tick(env):
    state, clock, feed, bot, svc = env
    add_feed(svc)
    feed.status = 503
    for _ in range(8):  # four minutes
        await svc.tick()
        clock.advance(seconds=30)
    assert len(feed.requests) == 1
    clock.advance(minutes=2)
    await svc.tick()
    assert len(feed.requests) == 2


async def test_events_beyond_thirty_days_are_not_stored(env):
    state, clock, feed, bot, svc = env
    feed.body = ics(
        vevent("near", clock.now + timedelta(days=29), 60, "Near"),
        vevent("far", clock.now + timedelta(days=31), 60, "Far"),
        vevent("weekly", clock.now, 60, "Weekly", "RRULE:FREQ=WEEKLY"),  # no end: must be bounded
    )
    add_feed(svc, auto_join=False)
    await svc.tick()
    got = events(state)
    assert {e["uid"] for e in got} == {"near", "weekly"}
    assert sum(e["uid"] == "weekly" for e in got) == 5  # today, +7, +14, +21, +28


# --- routes ------------------------------------------------------------------


@pytest.fixture
def api(make_client):
    client = make_client(jitsi_domains=("meet.example.com",))
    feed = Feed()
    state_of(client).features["calendar"].client_factory = feed.client
    return client, feed


def future_ics(uid: str = "e1", hours: int = 3, summary: str = "Planning") -> str:
    return ics(vevent(uid, datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=hours), 60, summary))


def test_feed_routes_create_list_patch_sync_delete(api):
    client, feed = api
    feed.body = future_ics()
    created = client.post("/api/v1/calendar/feeds", json={"name": "Work", "url": "https://cal.example.org/a.ics"})
    assert created.status_code == 201
    body = created.json()
    assert body["auto_join"] is False and body["last_error"] is None and body["last_sync"]  # synced on create
    assert set(body) == {"id", "name", "url", "auto_join", "last_sync", "last_error"}
    fid = body["id"]
    assert client.get("/api/v1/calendar/feeds").json()["feeds"][0]["id"] == fid

    patched = client.patch(f"/api/v1/calendar/feeds/{fid}", json={"name": "Team", "auto_join": True}).json()
    assert patched["name"] == "Team" and patched["auto_join"] is True
    feed.status = 404
    synced = client.post(f"/api/v1/calendar/feeds/{fid}/sync").json()
    assert synced["last_error"] == "the feed answered HTTP 404"

    assert client.delete(f"/api/v1/calendar/feeds/{fid}").status_code == 204
    assert client.get("/api/v1/calendar/feeds").json() == {"feeds": []}
    assert client.get("/api/v1/calendar/events").json() == {"events": []}  # events went with it
    assert client.patch(f"/api/v1/calendar/feeds/{fid}", json={}).status_code == 404
    assert client.post(f"/api/v1/calendar/feeds/{fid}/sync").status_code == 404
    assert client.delete(f"/api/v1/calendar/feeds/{fid}").status_code == 404


def test_feed_validation_and_auth(api):
    client, feed = api
    for url in ("ftp://example.org/a.ics", "file:///etc/passwd", "not a url", "javascript:alert(1)", "https://"):
        r = client.post("/api/v1/calendar/feeds", json={"name": "x", "url": url})
        assert r.status_code == 422 and r.json()["error"]["code"] in ("invalid_url", "validation_error"), url
    assert client.post("/api/v1/calendar/feeds", json={"name": "", "url": "https://a/b.ics"}).status_code == 422
    r = client.post("/api/v1/calendar/feeds", json={"name": "w", "url": "webcal://cal.example.org/a.ics"})
    assert r.status_code == 201 and r.json()["url"] == "https://cal.example.org/a.ics"  # stored as it is fetched
    for method, path in (("get", "/feeds"), ("post", "/feeds"), ("get", "/events"), ("patch", "/events/evt_aaaaaaaaaaaaaa")):
        r = getattr(client, method)("/api/v1/calendar" + path, headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401, path


def test_a_bad_feed_is_created_with_its_error(api):
    client, feed = api
    feed.status = 500
    r = client.post("/api/v1/calendar/feeds", json={"name": "Down", "url": "https://cal.example.org/a.ics"})
    assert r.status_code == 201 and r.json()["last_error"] == "the feed answered HTTP 500"


def test_events_listing_window_and_per_event_auto_join(api):
    client, feed = api
    now = datetime.now(timezone.utc).replace(microsecond=0)
    feed.body = ics(
        vevent("soon", now + timedelta(hours=2), 60, "Soon", "ATTENDEE;CN=Ann:mailto:ann@example.org"),
        vevent("later", now + timedelta(days=3), 60, "Later"),
        vevent("far", now + timedelta(days=20), 60, "Far", location="Room 2"),
    )
    client.post("/api/v1/calendar/feeds", json={"name": "Work", "url": "https://cal.example.org/a.ics", "auto_join": True})

    default = client.get("/api/v1/calendar/events").json()["events"]  # now .. +7 days
    assert [e["title"] for e in default] == ["Soon", "Later"]
    soon = default[0]
    assert set(soon) >= {"id", "title", "starts_at", "ends_at", "url", "attendees", "auto_join", "meeting_id", "state"}
    assert soon["attendees"] == [{"name": "Ann", "email": "ann@example.org"}] and soon["url"] == ROOM
    assert soon["auto_join"] is None and soon["auto_join_effective"] is True and soon["state"] == "scheduled"

    wide = client.get("/api/v1/calendar/events", params={"from": iso(now), "to": iso(now + timedelta(days=30))})
    assert [e["title"] for e in wide.json()["events"]] == ["Soon", "Later", "Far"]
    assert wide.json()["events"][2]["url"] is None
    only = client.get("/api/v1/calendar/events", params={"from": iso(now + timedelta(days=2)), "to": iso(now + timedelta(days=4))})
    assert [e["title"] for e in only.json()["events"]] == ["Later"]
    assert client.get("/api/v1/calendar/events", params={"from": "garbage"}).status_code == 400
    assert client.get("/api/v1/calendar/events", params={"from": iso(now), "to": iso(now)}).status_code == 400

    eid = soon["id"]
    off = client.patch(f"/api/v1/calendar/events/{eid}", json={"auto_join": False}).json()
    assert off["auto_join"] is False and off["auto_join_effective"] is False
    on = client.patch(f"/api/v1/calendar/events/{eid}", json={"auto_join": True}).json()
    assert on["auto_join"] is True
    follow = client.patch(f"/api/v1/calendar/events/{eid}", json={"auto_join": None}).json()
    assert follow["auto_join"] is None and follow["auto_join_effective"] is True
    assert client.patch(f"/api/v1/calendar/events/{eid}", json={}).status_code == 422  # null must be explicit
    assert client.patch("/api/v1/calendar/events/evt_aaaaaaaaaaaaaa", json={"auto_join": True}).status_code == 404
    assert client.patch("/api/v1/calendar/events/bogus", json={"auto_join": True}).status_code == 404


def test_the_background_loop_starts_and_stops_with_the_app(api):
    client, _ = api
    assert state_of(client).features["calendar"]._task is not None


def test_mcp_tool_lists_upcoming_meetings(api):
    client, feed = api
    state = state_of(client)
    tool = dict(state.mcp_tools)["list_upcoming_meetings"]
    assert tool() == "no calendar feeds are configured"
    now = datetime.now(timezone.utc).replace(microsecond=0)
    feed.body = ics(
        vevent("a", now + timedelta(hours=2), 60, "Second"),
        vevent("b", now + timedelta(hours=1), 60, "First", location="Room 2"),
        vevent("c", now + timedelta(hours=3), 60, "Cancelled", "STATUS:CANCELLED"),
        vevent("past", now - timedelta(hours=3), 60, "Past"),
        "\r\n".join(
            ["BEGIN:VEVENT", "UID:day", f"DTSTART;VALUE=DATE:{(now + timedelta(days=1)):%Y%m%d}", "SUMMARY:All day", "END:VEVENT"]
        ),
    )
    client.post("/api/v1/calendar/feeds", json={"name": "Work", "url": "https://cal.example.org/a.ics", "auto_join": True})
    lines = tool().splitlines()
    assert len(lines) == 2  # no cancelled, past or all-day events
    first, second = (line.split(" | ") for line in lines)
    assert first[0].startswith("evt_") and first[2] == "First" and first[3] == "no link" and first[4] == "auto-join on"
    assert second[2] == "Second" and second[3] == ROOM and second[5] == "scheduled"
    assert len(tool(limit=1).splitlines()) == 1

    state.db.execute("DELETE FROM calendar_events")
    assert tool() == "no upcoming meetings"


async def test_the_mcp_tool_is_served_over_http(live_server):
    import httpx2
    from mcp.client import Client
    from mcp.client.streamable_http import streamable_http_client

    from .conftest import API_KEY

    base, state = live_server
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {API_KEY}"})
    async with http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert "list_upcoming_meetings" in tools and "join_meeting" in tools["list_upcoming_meetings"].description
            result = await client.call_tool("list_upcoming_meetings", {"limit": 3})
            assert not result.is_error and result.content[0].text == "no calendar feeds are configured"
