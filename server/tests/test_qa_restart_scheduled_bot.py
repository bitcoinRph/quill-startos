"""A bot meeting that had not started when the server restarted must not show `scheduled` for ever.

While the bot waits (for the host: up to 30 minutes; in the lobby: up to 10)
its meeting is `scheduled`. A restart in that time (an update, a reboot, a
crash) takes the bot with it. Nothing brought the meeting out of `scheduled`
afterwards: the web app showed "The meeting has not started yet" for good,
for a call that was never recorded.
"""

from __future__ import annotations

from .conftest import state_of


def test_bot_meeting_waiting_at_restart_is_marked_failed(make_client):
    before = make_client()
    waiting = before.post("/api/v1/meetings", json={"title": "Customer call", "source": "bot"}).json()
    own = before.post("/api/v1/meetings", json={"title": "My recording"}).json()  # a tab about to record
    assert waiting["status"] == "scheduled" and waiting["source"] == "bot"
    assert state_of(before).meetings.require(own["id"])["source"] != "bot"

    after = make_client()  # the server process is replaced; the bot (its child) is gone

    got = after.get(f"/api/v1/meetings/{waiting['id']}").json()
    assert got["status"] == "failed"
    assert "restart" in got["error"]
    # a meeting made for the browser recorder is not the bot's: it can still start
    assert after.get(f"/api/v1/meetings/{own['id']}").json()["status"] == "scheduled"
