"""`POST /api/v1/bot/{meeting_id}/pause` and `/resume`, and `paused` in the status list.

The routes run in the real app; the manager behind them is a stand-in that
records calls (the browser side is covered by test_bot_commands.py).
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from quill_server.bot.session import BotSession
from quill_server.bot.settings import BotSettings
from quill_server.bot.urls import BotError, parse_jitsi_url

class StubBot:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.paused = False
        self.error: BotError | None = None

    def _info(self, mid: str) -> dict[str, Any]:
        return {"meeting_id": mid, "state": "joined", "paused": self.paused, "reconnecting": False}

    async def pause(self, mid: str) -> dict[str, Any]:
        self.calls.append(("pause", mid))
        if self.error:
            raise self.error
        self.paused = True
        return self._info(mid)

    async def resume(self, mid: str) -> dict[str, Any]:
        self.calls.append(("resume", mid))
        if self.error:
            raise self.error
        self.paused = False
        return self._info(mid)

    def list(self) -> list[dict[str, Any]]:
        return [self._info("m1")]

    async def shutdown(self) -> None:
        pass


@pytest.fixture
def api(make_client):
    client: TestClient = make_client(jitsi_domains=("jitsi.test",))
    bot = StubBot()
    state = client.app.state.quill
    state.bot, state._bot_checked = bot, True
    meeting = client.post("/api/v1/meetings", json={"title": "Standup"}).json()["id"]
    return client, bot, meeting


def test_pause_and_resume_call_the_manager_and_return_its_state(api):
    client, bot, mid = api
    r = client.post(f"/api/v1/bot/{mid}/pause")
    assert r.status_code == 200 and r.json()["paused"] is True and r.json()["meeting_id"] == mid
    r = client.post(f"/api/v1/bot/{mid}/resume")
    assert r.status_code == 200 and r.json()["paused"] is False
    assert bot.calls == [("pause", mid), ("resume", mid)]


def test_the_status_list_carries_paused(api):
    client, bot, mid = api
    client.post(f"/api/v1/bot/{mid}/pause")
    body = client.get("/api/v1/bot").json()
    assert body["enabled"] is True and body["bots"][0]["paused"] is True


def test_unknown_meeting_is_404_and_nothing_is_called(api):
    client, bot, _ = api
    assert client.post("/api/v1/bot/mtg_nope/pause").status_code == 404
    assert client.post("/api/v1/bot/mtg_nope/resume").status_code == 404
    assert bot.calls == []


def test_a_bot_that_is_not_in_the_room_is_409_with_the_manager_code(api):
    client, bot, mid = api
    bot.error = BotError("not_active", "the bot is not in the meeting right now")
    r = client.post(f"/api/v1/bot/{mid}/pause")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_active"
    bot.error = BotError("not_found", "no bot for meeting x")  # a meeting without a bot
    r = client.post(f"/api/v1/bot/{mid}/resume")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_routes_need_the_same_auth_as_the_other_bot_routes(api):
    client, bot, mid = api
    bare = TestClient(client.app)
    assert bare.post(f"/api/v1/bot/{mid}/pause").status_code == 401
    assert bare.post(f"/api/v1/bot/{mid}/resume").status_code == 401
    assert bot.calls == []


def test_without_a_bot_the_routes_answer_503(make_client):
    client = make_client()  # QUILL_JITSI_DOMAINS empty
    mid = client.post("/api/v1/meetings", json={"title": "x"}).json()["id"]
    assert client.post(f"/api/v1/bot/{mid}/pause").status_code == 503
    assert client.post(f"/api/v1/bot/{mid}/resume").status_code == 503


def test_a_session_reports_paused_and_reconnecting_without_secrets():
    settings = BotSettings(internal_token="t", public_url="https://q.example")
    session = BotSession(
        settings=settings, target=_target(), title="t", display_name="Quill", password="hunter2",
    )
    session.meeting_id = "mtg 1"
    info = session.as_dict()
    assert info["paused"] is False and info["reconnecting"] is False
    assert "hunter2" not in str(info)
    assert session.meeting_link == "https://q.example/#/meeting/mtg%201"
    assert BotSession(settings=BotSettings(), target=_target(), title="t", display_name="Q", password=None).meeting_link is None


def _target():
    from quill_server.bot.urls import parse_allowlist

    return parse_jitsi_url("https://jitsi.test/room", parse_allowlist("jitsi.test"))
