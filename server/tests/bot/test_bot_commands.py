"""Chat commands, notices, pause and resume, through the real page and a fake Jitsi.

Real: Chromium, the bot page, its scripts, the WebSocket to the double and the
WebRTC remote audio. Fake: the Jitsi server and the Quill server core (the
double records the live socket and the highlight requests).
"""

from __future__ import annotations

import asyncio

import pytest

from botkit import TOKEN, joined, page_js, state, until
from quill_server.bot.urls import BotError

pytestmark = pytest.mark.browser

HELP_TEXT = "Quill commands: /quill help, stop, pause, resume, mark <text>, link (or use !quill)."
NOTICE = "Quill Notetaker is recording and transcribing this meeting."
NOTICE_WITH_COMMANDS = NOTICE + " Commands: /quill help, stop, pause, resume, mark <text>, link."
PUBLIC = "https://quill.example"
GAP = 2.2  # the bot answers at most once per 2 s


def link(mid: str) -> str:
    return f"{PUBLIC}/#/meeting/{mid}"


async def ready(mgr, mid):
    """Wait until the page obeys chat (it ignores the replay window right after joining)."""
    await until(lambda: state(mgr, mid) == "joined", 20, "joined")
    for _ in range(100):
        if (await page_js(mgr, mid, "window.QuillBot.snapshot()"))["commandsArmed"]:
            return
        await asyncio.sleep(0.1)
    raise AssertionError("the page never started obeying chat")


async def say(mgr, mid, who, text, ts=None):
    await page_js(mgr, mid, "([w, t, ts]) => __fake.chat(w, t, ts)", [who, text, ts])


async def sent(mgr, mid):
    return await page_js(mgr, mid, "__fake.messages")


async def replies(mgr, mid):
    """What the bot said, minus the join notice."""
    return (await sent(mgr, mid))[1:]


async def until_replies(mgr, mid, count, what="replies"):
    for _ in range(100):
        got = await replies(mgr, mid)
        if len(got) >= count:
            return got
        await asyncio.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}: {await sent(mgr, mid)}")


async def meeting_with_alice(make, fake, room="room1", settings=None):
    mgr = make(settings=settings or {})
    mid = await joined(mgr, fake, room)
    await page_js(mgr, mid, "__fake.addParticipant('aaaa1111', 'Alice', 440)")
    await ready(mgr, mid)
    return mgr, mid


# ---- notices -----------------------------------------------------------------


async def test_join_notice_names_the_commands_in_one_line(make, fake):
    mgr = make()
    mid = await joined(mgr, fake)
    for _ in range(50):
        lines = await sent(mgr, mid)
        if lines:
            break
        await asyncio.sleep(0.1)
    assert lines == [NOTICE_WITH_COMMANDS]
    assert "\n" not in lines[0] and len(lines[0]) < 160


async def test_commands_off_means_no_reaction_and_no_mention(make, fake, quill_double):
    mgr = make(settings={"participant_commands": False})
    mid = await joined(mgr, fake)
    await page_js(mgr, mid, "__fake.addParticipant('aaaa1111', 'Alice', 440)")
    for _ in range(50):
        if await sent(mgr, mid):
            break
        await asyncio.sleep(0.1)
    assert await sent(mgr, mid) == [NOTICE]
    await asyncio.sleep(2.3)  # past the replay window, so a command would run
    for text in ("/quill stop", "!quill pause", "/quill help", "/quill mark x", "/quill link"):
        await say(mgr, mid, "aaaa1111", text)
    await asyncio.sleep(1.0)
    snap = await page_js(mgr, mid, "window.QuillBot.snapshot()")
    assert state(mgr, mid) == "joined" and not snap["paused"]
    assert snap["chat"] == {"handled": 0, "replies": 0, "dropped": 0}
    assert len(await sent(mgr, mid)) == 1
    assert quill_double.rec.highlights == []


async def test_the_setting_comes_from_the_server_config_extra():
    from quill_server.bot.settings import BotSettings
    from quill_server.config import Config

    on = BotSettings.resolve(Config(extras={}), env={})
    off = BotSettings.resolve(Config(extras={"BOT_PARTICIPANT_COMMANDS": "false"}), env={})
    assert on.participant_commands is True and off.participant_commands is False
    assert BotSettings.resolve(None, env={"QUILL_BOT_PARTICIPANT_COMMANDS": "no"}).participant_commands is False
    assert BotSettings.resolve(None, env={}).participant_commands is True
    assert BotSettings.resolve(Config(public_url="https://q.example"), env={}).public_url == "https://q.example"
    assert BotSettings.resolve(None, env={"QUILL_PUBLIC_URL": "https://q.example/"}).public_url == "https://q.example"
    assert BotSettings.resolve(None, env={}).reconnect_delays == (5.0, 15.0, 45.0)


# ---- help, unknown, case ------------------------------------------------------


async def test_help_unknown_and_case_insensitive_words(make, fake):
    mgr, mid = await meeting_with_alice(make, fake)
    await say(mgr, mid, "aaaa1111", "/QUILL Help")
    assert (await until_replies(mgr, mid, 1))[-1] == HELP_TEXT
    await asyncio.sleep(GAP)
    await say(mgr, mid, "aaaa1111", "!quill dance")  # unknown subcommand: the help text
    assert (await until_replies(mgr, mid, 2))[-1] == HELP_TEXT
    await asyncio.sleep(GAP)
    await say(mgr, mid, "aaaa1111", "/quill")  # bare prefix
    assert (await until_replies(mgr, mid, 3))[-1] == HELP_TEXT
    assert state(mgr, mid) == "joined"


async def test_a_sentence_that_mentions_a_command_does_nothing(make, fake):
    mgr, mid = await meeting_with_alice(make, fake)
    for text in ("please /quill stop", "quill stop", "/quillstop", "/quill stop talking now"):
        await say(mgr, mid, "aaaa1111", text)
    await asyncio.sleep(0.8)
    assert state(mgr, mid) == "joined"
    # "/quill stop talking now" is an unknown subcommand: one help reply, nothing stopped
    assert await replies(mgr, mid) == [HELP_TEXT]


async def test_own_echo_history_and_replayed_chat_are_ignored(make, fake):
    # The `history` room replays "/quill stop" (with a delay stamp) and "!quill pause" (no stamp) after the join.
    mgr = make()
    mid = await joined(mgr, fake, "history-room")
    await ready(mgr, mid)
    await asyncio.sleep(0.5)
    snap = await page_js(mgr, mid, "window.QuillBot.snapshot()")
    assert state(mgr, mid) == "joined" and not snap["paused"], snap
    assert snap["chat"]["handled"] == 0
    await page_js(mgr, mid, "__fake.addParticipant('aaaa1111', 'Alice', 440)")
    old = "2020-01-01T00:00:00.000Z"
    await say(mgr, mid, "aaaa1111", "/quill stop", old)  # a stamped line from before the join
    await say(mgr, mid, "aaaa1111", "/quill pause", 1_000_000)  # numeric stamp from long ago
    await asyncio.sleep(0.6)
    assert state(mgr, mid) == "joined" and not (await page_js(mgr, mid, "window.QuillBot.snapshot()"))["paused"]
    # A live line works; so does one the server stamped with the present time.
    now = await page_js(mgr, mid, "new Date().toISOString()")
    await say(mgr, mid, "aaaa1111", "/quill pause", now)
    await until(lambda: mgr.get(mid)["paused"], 10, "paused by a live line")
    # The bot's own lines come back from the room and are never read as commands: the loop below
    # would otherwise produce an unbounded run of replies.
    await asyncio.sleep(GAP)
    await say(mgr, mid, "aaaa1111", "/quill pause")
    await until_replies(mgr, mid, 2)
    await asyncio.sleep(1.0)
    assert len(await replies(mgr, mid)) == 2
    assert not any(m.lower().startswith(("/quill", "!quill")) for m in await sent(mgr, mid))


# ---- rate limit ---------------------------------------------------------------


async def test_a_flood_gets_one_reply_but_actions_still_run(make, fake):
    mgr, mid = await meeting_with_alice(make, fake)
    before = len(await sent(mgr, mid))
    await page_js(
        mgr, mid,
        "() => { for (let i = 0; i < 30; i++) __fake.chat('aaaa1111', '/quill help'); __fake.chat('aaaa1111', '/quill pause'); }",
    )
    await asyncio.sleep(1.0)
    snap = await page_js(mgr, mid, "window.QuillBot.snapshot()")
    assert len(await sent(mgr, mid)) - before == 1, await sent(mgr, mid)
    assert snap["chat"]["replies"] == 1 and snap["chat"]["dropped"] == 30
    assert snap["paused"] is True  # the pause ran although its confirmation was dropped
    await asyncio.sleep(GAP)
    await say(mgr, mid, "aaaa1111", "/quill help")
    assert len(await until_replies(mgr, mid, 2)) == 2  # answers again once the gap has passed


# ---- stop ---------------------------------------------------------------------


async def test_stop_confirms_posts_the_link_and_finalizes_like_a_leave(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake, settings={"public_url": PUBLIC})
    rec = quill_double.rec
    await until(lambda: "track" in rec.types(mid), 10, "track")
    await say(mgr, mid, "aaaa1111", "/quill stop")
    await until(lambda: state(mgr, mid) == "ended", 30, "ended")
    info = mgr.get(mid)
    assert info["reason"] == "chat_stop" and info["error"] is None
    assert rec.types(mid)[-2:] == ["track_end", "stop"]  # the same flush-then-stop the leave path sends
    assert rec.stops == []  # no REST fallback was needed
    assert fake.said[1:] == ["Stopping now. The notes will be ready shortly.", f"Quill has left. Notes will be at {link(mid)}"]
    assert mgr._sessions[mid]._page is None  # Chromium is closed


async def test_leave_posts_the_link_before_it_goes_and_only_when_a_public_url_is_set(make, fake, quill_double):
    mgr = make(settings={"public_url": PUBLIC})
    mid = await joined(mgr, fake)
    await ready(mgr, mid)
    await mgr.leave(mid)
    assert fake.said[-1] == f"Quill has left. Notes will be at {link(mid)}"
    assert len([m for m in fake.said if "Notes will be at" in m]) == 1  # one line, once

    fake.said.clear()
    mgr2 = make(settings={"public_url": ""})
    mid2 = await joined(mgr2, fake, "room2")
    await ready(mgr2, mid2)
    await mgr2.leave(mid2)
    assert not any("Notes" in m for m in fake.said)


async def test_a_kick_posts_nothing_on_the_way_out(make, fake, quill_double):
    mgr = make(settings={"public_url": PUBLIC})
    mid = await joined(mgr, fake)
    await ready(mgr, mid)
    await page_js(mgr, mid, "__fake.kick()")
    await until(lambda: state(mgr, mid) == "ended", 20, "ended")
    assert mgr.get(mid)["reason"] == "kicked"
    assert not any("Notes" in m for m in fake.said)


# ---- link ---------------------------------------------------------------------


async def test_link_command(make, fake):
    mgr, mid = await meeting_with_alice(make, fake, settings={"public_url": PUBLIC})
    await say(mgr, mid, "aaaa1111", "!quill LINK")
    assert (await until_replies(mgr, mid, 1))[-1] == f"Notes will be at {link(mid)}"


async def test_link_command_without_a_public_url_says_so(make, fake):
    mgr, mid = await meeting_with_alice(make, fake)
    await say(mgr, mid, "aaaa1111", "/quill link")
    assert "No public URL" in (await until_replies(mgr, mid, 1))[-1]


# ---- mark ---------------------------------------------------------------------


async def test_mark_posts_a_highlight_with_the_internal_token(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    await say(mgr, mid, "aaaa1111", "/quill MARK   Decision:  ship on Friday ")
    await until(lambda: quill_double.rec.highlights, 10, "highlight request")
    (req,) = quill_double.rec.highlights
    assert req == {
        "meeting": mid,
        "authorization": f"Bearer {TOKEN}",
        "body": {"text": "Decision: ship on Friday", "author": "Alice"},
    }
    assert (await until_replies(mgr, mid, 1))[-1] == 'Marked: "Decision: ship on Friday"'


async def test_mark_without_text_explains_usage_and_posts_nothing(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    await say(mgr, mid, "aaaa1111", "/quill mark")
    assert (await until_replies(mgr, mid, 1))[-1] == "Usage: /quill mark <text>"
    assert quill_double.rec.highlights == []


async def test_mark_when_the_endpoint_is_missing_replies_and_carries_on(make, fake, quill_double):
    quill_double.rec.highlight_status = 404
    mgr, mid = await meeting_with_alice(make, fake)
    await say(mgr, mid, "aaaa1111", "/quill mark something")
    assert "not available" in (await until_replies(mgr, mid, 1))[-1]
    assert len(quill_double.rec.highlights) == 1
    assert state(mgr, mid) == "joined"
    await asyncio.sleep(GAP)
    quill_double.rec.highlight_status = 500
    await say(mgr, mid, "aaaa1111", "/quill mark again")
    assert "Could not save" in (await until_replies(mgr, mid, 2))[-1]
    assert state(mgr, mid) == "joined"
    await asyncio.sleep(GAP)
    await say(mgr, mid, "aaaa1111", "/quill help")  # still alive and answering
    assert (await until_replies(mgr, mid, 3))[-1] == HELP_TEXT


async def test_mark_author_falls_back_to_the_chat_nick(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    await say(mgr, mid, "zzzz9999", "/quill mark from a stranger")  # no such participant: the nick (its id here)
    await until(lambda: quill_double.rec.highlights, 10, "highlight request")
    assert quill_double.rec.highlights[0]["body"]["author"] == "zzzz9999"


# ---- pause and resume -----------------------------------------------------------


async def test_pause_sends_no_audio_and_resume_starts_a_new_segment(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 20, 15, "audio flowing")
    assert mgr.get(mid)["paused"] is False

    await say(mgr, mid, "aaaa1111", "/quill pause")
    await until(lambda: mgr.get(mid)["paused"], 10, "paused")
    assert "Paused" in (await until_replies(mgr, mid, 1))[-1]
    await until(lambda: rec.types(mid).count("track_end") == 1, 10, "track_end on pause")
    await asyncio.sleep(0.3)
    frozen = rec.frame_count(mid)
    await asyncio.sleep(2.0)
    assert rec.frame_count(mid) == frozen  # nothing leaves the page while paused
    snap = await page_js(mgr, mid, "window.QuillBot.snapshot()")
    assert snap["paused"] and snap["wsOpen"] and [t["id"] for t in snap["tracks"]] == ["aaaa1111"]  # still open in Jitsi
    assert rec.sockets_open == 1 and "stop" not in rec.types(mid)  # the meeting stays live

    await asyncio.sleep(GAP)
    await say(mgr, mid, "aaaa1111", "!quill resume")
    await until(lambda: not mgr.get(mid)["paused"], 10, "resumed")
    assert "Resumed" in (await until_replies(mgr, mid, 2))[-1]
    await until(lambda: rec.frame_count(mid) > frozen + 20, 15, "audio after resume")
    # The track registered again, before its first new frame, under the same id and name.
    registrations = [(k, t) for k, t, _ in rec.wire[mid] if k in {"track", "track_end"}]
    assert registrations == [("track", "aaaa1111"), ("track_end", "aaaa1111"), ("track", "aaaa1111")]


async def test_no_frame_travels_between_pause_and_resume(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 20, 15, "audio flowing")
    await mgr.pause(mid)
    await asyncio.sleep(1.5)
    await mgr.resume(mid)
    await until(lambda: [k for k, _, _ in rec.wire[mid]].count("track") == 2, 10, "re-registered")
    await until(lambda: rec.frame_count(mid) > 40, 15, "audio after resume")
    wire = rec.wire[mid]
    end = next(i for i, (k, _, _) in enumerate(wire) if k == "track_end")
    again = next(i for i, (k, _, _) in enumerate(wire) if i > end and k == "track")
    assert all(k != "frame" for k, _, _ in wire[end + 1 : again]), "audio left the page while paused"
    assert wire[end][2] <= wire[again][2]
    assert wire[again][2] - wire[end][2] >= 1.4  # the pause really lasted


async def test_pause_and_resume_on_the_manager(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    info = await mgr.pause(mid)
    assert info["paused"] is True and info["meeting_id"] == mid and info["state"] == "joined"
    assert (await mgr.pause(mid))["paused"] is True  # repeating is harmless
    assert mgr.get(mid)["paused"] is True and mgr.list()[0]["paused"] is True
    assert (await mgr.resume(mid))["paused"] is False
    assert (await mgr.resume(mid))["paused"] is False
    # chat and the API share one flag
    await asyncio.sleep(0.3)
    await say(mgr, mid, "aaaa1111", "/quill pause")
    await until(lambda: mgr.get(mid)["paused"], 10, "paused from chat")
    assert (await mgr.resume(mid))["paused"] is False


async def test_pause_errors(make, fake):
    mgr = make()
    with pytest.raises(BotError) as err:
        await mgr.pause("nope")
    assert err.value.code == "not_found"
    with pytest.raises(BotError) as err:
        await mgr.resume("nope")
    assert err.value.code == "not_found"
    mid = await joined(mgr, fake, "lobby-hold-room")  # in the lobby, not in the meeting
    assert state(mgr, mid) == "lobby"
    with pytest.raises(BotError) as err:
        await mgr.pause(mid)
    assert err.value.code == "not_active"
    await mgr.leave(mid)
    with pytest.raises(BotError) as err:
        await mgr.pause(mid)
    assert err.value.code == "not_active"


async def test_participants_who_join_or_speak_while_paused_are_not_sent(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 10, 15, "audio flowing")
    await mgr.pause(mid)
    await page_js(mgr, mid, "__fake.addParticipant('bbbb2222', 'Bob', 880)")
    await asyncio.sleep(2.0)  # past the name wait
    assert "bbbb2222" not in [t.get("track_id") for t in rec.texts[mid] if t["type"] == "track"]
    assert rec.frame_count(mid, "bbbb2222") == 0
    await mgr.resume(mid)
    await until(lambda: rec.frame_count(mid, "bbbb2222") > 5 and rec.frame_count(mid, "aaaa1111") > 40, 15, "both flow")
    names = {t["track_id"]: t["speaker"] for t in rec.texts[mid] if t["type"] == "track"}
    assert names == {"aaaa1111": "Alice", "bbbb2222": "Bob"}


async def test_a_pause_survives_a_participant_leaving_and_the_meeting_ends_normally(make, fake, quill_double):
    mgr, mid = await meeting_with_alice(make, fake)
    rec = quill_double.rec
    await until(lambda: rec.frame_count(mid) > 10, 15, "audio flowing")
    await mgr.pause(mid)
    await page_js(mgr, mid, "__fake.removeParticipant('aaaa1111')")
    await asyncio.sleep(0.5)
    await mgr.leave(mid)  # leaving while paused finalizes like any other leave
    assert mgr.get(mid)["state"] == "ended"
    assert rec.types(mid)[-1] == "stop"
