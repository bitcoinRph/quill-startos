"""Reconnect after a dropped connection or conference, and no reconnect after a kick.

The fake Jitsi drops the XMPP connection or fails the conference on request,
and can refuse or stall the next connection attempts. Delays are shortened
through `BotSettings.reconnect_delays` (the real ones are 5, 15 and 45 s).
"""

from __future__ import annotations

import asyncio
import time

import pytest

from botkit import page_js, state, until
from test_bot_commands import meeting_with_alice, ready, say

pytestmark = pytest.mark.browser


async def calls(mgr, mid):
    return await page_js(mgr, mid, "__fake.calls")


async def connects(mgr, mid) -> int:
    return (await calls(mgr, mid)).count("connect")


def wire(rec, mid, *kinds):
    return [(k, t) for k, t, _ in rec.wire[mid] if k in kinds]


async def test_a_dropped_connection_is_rejoined_into_the_same_meeting(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (1.0, 1.0, 1.0)})
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 20, 15, "audio flowing")
    first_frames = rec.frame_count(mid)

    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: mgr.get(mid)["reconnecting"], 10, "reconnecting flag")
    assert state(mgr, mid) == "joined"  # still the same bot and meeting; only the flag says it is out of the room
    await until(lambda: rec.types(mid).count("track_end") == 1, 10, "tracks closed")
    assert await connects(mgr, mid) == 1  # waiting out the delay
    await until(lambda: not mgr.get(mid)["reconnecting"], 20, "rejoined")

    assert await connects(mgr, mid) == 2
    assert state(mgr, mid) == "joined" and mgr.get(mid)["meeting_id"] == mid
    # One meeting: the live socket never closed and no stop was sent; Alice got a new segment.
    assert rec.sockets_open == 1 and "stop" not in rec.types(mid) and rec.stops == []
    assert len(rec.meetings) == 1
    await until(lambda: rec.frame_count(mid) > first_frames + 20, 15, "audio after rejoin")
    assert wire(rec, mid, "track", "track_end") == [("track", "aaaa1111"), ("track_end", "aaaa1111"), ("track", "aaaa1111")]
    snap = await page_js(mgr, mid, "window.QuillBot.snapshot()")
    assert snap["attempt"] == 0 and snap["reconnecting"] is False
    # The old connection was closed, and the bot is chatting through the new conference.
    assert (await calls(mgr, mid)).count("leave") == 1 and (await calls(mgr, mid)).count("disconnect") == 1
    await mgr.leave(mid)
    assert mgr.get(mid)["state"] == "ended" and rec.types(mid)[-1] == "stop"


async def test_a_conference_failure_is_rejoined_too(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 10, 15, "audio flowing")
    await page_js(mgr, mid, "__fake.dropConference()")  # ICE failed
    await until(lambda: rec.types(mid).count("track") >= 2, 20, "rejoined and re-registered")
    assert state(mgr, mid) == "joined" and "stop" not in rec.types(mid)
    assert await connects(mgr, mid) == 2


async def test_it_gives_up_after_three_tries_and_says_why(make, fake, quill_double):
    delays = (0.4, 0.6, 0.8)
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": delays})
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 10, 15, "audio flowing")
    await page_js(mgr, mid, "__fake.connectFailures = 99")
    started = time.monotonic()
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: state(mgr, mid) == "ended", 30, "gave up")
    info = mgr.get(mid)
    # The reason names what first went wrong, how many tries failed and how the last one failed.
    assert info["reason"].startswith("reconnect_failed: connection_lost (after 3 tries; last error: connection failed:"), info
    assert time.monotonic() - started >= sum(delays)
    assert info["reconnecting"] is False
    # The meeting finalizes exactly as before: a stop on the live socket.
    assert rec.types(mid)[-1] == "stop" and rec.stops == []
    assert wire(rec, mid, "track_end") == [("track_end", "aaaa1111")]


async def test_the_delays_are_honoured_between_tries(make, fake, quill_double):
    delays = (0.5, 1.0, 1.5)
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": delays})
    await page_js(mgr, mid, "__fake.connectFailures = 99")
    await until(lambda: len(fake.connect_times) == 1, 5, "first connect")
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: state(mgr, mid) == "ended", 30, "gave up")
    times = fake.connect_times
    assert len(times) == 4  # the first join and three tries, no more
    for gap, delay in zip((times[i + 1] - times[i] for i in range(3)), delays):
        assert delay <= gap < delay + 4, (gap, delay)


async def test_a_good_try_after_bad_ones_resets_the_count(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (0.3, 0.3, 0.3)})
    rec = quill_double.rec
    await page_js(mgr, mid, "__fake.connectFailures = 2")  # tries 1 and 2 fail, try 3 works
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: rec.types(mid).count("track") >= 2, 30, "rejoined on the third try")
    assert await connects(mgr, mid) == 4
    assert state(mgr, mid) == "joined" and (await page_js(mgr, mid, "window.QuillBot.snapshot()"))["attempt"] == 0
    # A later outage gets a full set of tries again.
    await page_js(mgr, mid, "__fake.connectFailures = 2")
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: rec.types(mid).count("track") >= 3, 30, "rejoined again")
    assert await connects(mgr, mid) == 7 and state(mgr, mid) == "joined"


async def test_a_try_that_never_answers_counts_as_failed(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (0.2, 0.2, 0.2), "rejoin_timeout_s": 1.0})
    rec = quill_double.rec
    await page_js(mgr, mid, "__fake.connectStalls = 1")
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: rec.types(mid).count("track") >= 2, 30, "rejoined after the stalled try")
    assert await connects(mgr, mid) == 3 and state(mgr, mid) == "joined"


@pytest.mark.parametrize("how", ["kick", "destroy"])
async def test_a_kick_or_a_normal_end_never_reconnects(make, fake, quill_double, how):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (0.2, 0.2, 0.2)})
    rec = quill_double.rec
    await page_js(mgr, mid, "__fake.kick()" if how == "kick" else "__fake.destroy()")
    await until(lambda: state(mgr, mid) == "ended", 20, "ended")
    await asyncio.sleep(1.0)  # longer than every delay: a rejoin would have started by now
    info = mgr.get(mid)
    assert info["reason"] == ("kicked" if how == "kick" else "conference_ended"), info
    assert rec.types(mid)[-1] == "stop" and rec.stops == []
    assert len([t for t in rec.texts[mid] if t["type"] == "track"]) == 1  # nothing registered again
    assert rec.sockets_open == 0


async def test_time_limit_never_reconnects(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (0.2, 0.2, 0.2)})
    await page_js(mgr, mid, "__fake.dropConference('conference.time_limit')")
    await until(lambda: state(mgr, mid) == "ended", 20, "ended")
    assert mgr.get(mid)["reason"] == "time_limit"


async def test_leaving_while_waiting_to_rejoin_ends_at_once(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (30.0, 30.0, 30.0)})
    rec = quill_double.rec
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: mgr.get(mid)["reconnecting"], 10, "reconnecting")
    started = time.monotonic()
    info = await mgr.leave(mid)
    assert time.monotonic() - started < 10
    assert info["state"] == "ended" and info["reason"] == "leave"
    assert rec.types(mid)[-1] == "stop" and rec.sockets_open == 0


async def test_a_pause_is_kept_across_a_rejoin(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (0.3, 0.3, 0.3)})
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 10, 15, "audio flowing")
    await mgr.pause(mid)
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: len(fake.connect_times) == 2, 20, "second connect")
    await until(lambda: not mgr.get(mid)["reconnecting"], 20, "rejoined")
    await ready(mgr, mid)
    frozen = rec.frame_count(mid)
    await asyncio.sleep(1.5)
    assert rec.frame_count(mid) == frozen and mgr.get(mid)["paused"] is True  # still paused: nothing sent
    assert rec.types(mid).count("track") == 1  # and nothing registered either
    await mgr.resume(mid)
    await until(lambda: rec.frame_count(mid) > frozen + 20, 15, "audio after resume")
    assert rec.types(mid).count("track") == 2


async def test_commands_work_again_after_a_rejoin(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"reconnect_delays": (0.3, 0.3, 0.3)})
    await page_js(mgr, mid, "__fake.dropConnection()")
    await until(lambda: quill_double.rec.types(mid).count("track") >= 2, 20, "rejoined")
    await ready(mgr, mid)
    await say(mgr, mid, "aaaa1111", "/quill pause")
    await until(lambda: mgr.get(mid)["paused"], 10, "paused through the new conference")
