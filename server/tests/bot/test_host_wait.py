"""A guest can outlive the startup timeout without opening a second meeting."""

import asyncio

import pytest

from botkit import state, until
from quill_server.bot import session
from quill_server.bot.settings import BotSettings
from quill_server.config import Config


def test_host_limit():
    assert BotSettings.resolve(env={}).host_wait_minutes == 30
    config = Config.from_env({"QUILL_BOT_HOST_WAIT_MINUTES": "15"})
    assert BotSettings.resolve(config).host_wait_minutes == 15
    for invalid in ("0", "-1", "nan", "inf", "1441"):
        assert BotSettings.resolve(env={"QUILL_BOT_HOST_WAIT_MINUTES": invalid}).host_wait_minutes == 30


@pytest.mark.browser
@pytest.mark.parametrize("shutdown", [False, True])
async def test_cancel_host_wait(make, fake, shutdown):
    mgr = make()
    mid = await mgr.join(fake.url("closed-room"))
    await until(lambda: mgr.get(mid).get("waiting_for_host"), 4, "host wait")
    assert state(mgr, mid) == "starting"
    await asyncio.wait_for(mgr.shutdown() if shutdown else mgr.leave(mid), 5)
    assert state(mgr, mid) == "ended"
    assert not mgr.get(mid)["waiting_for_host"]
    assert mgr._sessions[mid]._page is None


@pytest.mark.browser
async def test_rejected_token_does_not_wait(make, fake):
    mgr = make()
    mid = await mgr.join(fake.url("closed-room", "?jwt=bad.token.example"))
    await until(lambda: state(mgr, mid) == "failed", 5, "token rejection")
    assert "rejected the token" in mgr.get(mid)["error"]


@pytest.mark.browser
async def test_calendar_guest_retries_in_one_meeting(make, fake, tmp_path, monkeypatch):
    from botkit import page_js
    from tests.conftest import FakeEngine, make_config
    from tests.test_calendar import Clock, Feed, add_feed, events, ics, vevent
    from quill_server.features.calendar import CalendarService
    from quill_server.state import AppState

    app = AppState.create(make_config(tmp_path, jitsi_domains=(fake.host,)), engine=FakeEngine())
    try:
        mgr = make(create_meeting=app.hub.create_meeting)
        clock, feed = Clock(), Feed()
        feed.body = ics(vevent("event", clock.now, location=fake.url("secure")))
        svc = CalendarService(app, clock=clock, client_factory=feed.client, get_bot=lambda: mgr)
        add_feed(svc)
        await svc.tick()
        mid = events(app)[0]["meeting_id"]
        assert mid
        await until(lambda: mgr.get(mid)["waiting_for_host"], 5, "waiting for host")
        monkeypatch.setattr(session, "START_TIMEOUT_S", 0)
        await asyncio.gather(svc.tick(), svc.tick())
        await asyncio.sleep(1.2)
        assert await page_js(mgr, mid, "window.__fake.calls.filter(x => x === 'join').length") >= 2
        await page_js(mgr, mid, "window.__fake.hostPresent = true")
        await until(lambda: state(mgr, mid) == "joined", 5, "admitted guest")
        await svc.tick()
        assert not mgr.get(mid)["waiting_for_host"]
        assert events(app)[0]["meeting_id"] == mid
        assert app.db.query("SELECT id FROM meetings") == [{"id": mid}]
        await mgr.leave(mid)
    finally:
        app.db.close()
