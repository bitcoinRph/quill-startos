"""Highlights: marked moments, the bot's internal token, live events and the notes prompt."""

from __future__ import annotations

import json

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from quill_server.features.highlights import Highlights
from quill_server.mcp_server import tool_errors

from .conftest import API_KEY, seed_meeting, state_of
from .llm_fake import LLM, FakeLlm

INTERNAL = {"Authorization": "Bearer internal-token"}
NOBODY = {"Authorization": "Bearer nope"}


def url(mid, hid=None):
    return f"/api/v1/meetings/{mid}/highlights" + (f"/{hid}" if hid else "")


def test_add_list_and_delete(client):
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    first = client.post(url(mid), json={"at_ms": 90_000, "text": " Pricing objection ", "author": "Dana"})
    assert first.status_code == 201
    h = first.json()
    assert h["id"].startswith("hlt_") and len(h["id"]) == 18 and h["meeting_id"] == mid
    assert (h["at_ms"], h["text"], h["author"]) == (90_000, "Pricing objection", "Dana")
    early = client.post(url(mid), json={"at_ms": 5_000}).json()  # text is optional: a bare mark
    assert early["text"] == "" and early["author"] == "user"
    assert [x["id"] for x in client.get(url(mid)).json()["highlights"]] == [early["id"], h["id"]]  # by time

    assert client.delete(url(mid, h["id"])).status_code == 204
    assert client.delete(url(mid, h["id"])).status_code == 404
    assert [x["id"] for x in client.get(url(mid)).json()["highlights"]] == [early["id"]]
    other = seed_meeting(client, [("Ann", 0, 1000, "x")])
    assert client.delete(url(other, early["id"])).status_code == 404  # not that meeting's highlight

    assert client.post(url(mid), json={"at_ms": -1}).status_code == 422
    assert client.post(url(mid), json={"text": "x" * 2001}).status_code == 422
    assert client.post(url("not_aaaaaaaaaaaaaa"), json={}).status_code == 404
    assert client.get(url("not_aaaaaaaaaaaaaa")).status_code == 404


def test_at_ms_defaults_to_the_live_clock(client):
    state = state_of(client)
    mid = client.post("/api/v1/meetings", json={"title": "Live"}).json()["id"]
    assert client.post(url(mid), json={"text": "no session yet"}).json()["at_ms"] == 0
    session = state.hub.session(mid)
    session.clock_ms = lambda: 12_345
    assert client.post(url(mid), json={"text": "now"}).json()["at_ms"] == 12_345
    assert client.post(url(mid), json={"text": "explicit", "at_ms": 7}).json()["at_ms"] == 7


def test_only_the_post_route_accepts_the_bots_internal_token(client):
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    anon = {"Authorization": ""}
    posted = client.post(url(mid), json={"at_ms": 1000, "text": "from chat"}, headers=INTERNAL)
    assert posted.status_code == 201 and posted.json()["author"] == "bot"
    assert client.post(url(mid), json={}, headers=NOBODY).status_code == 401
    assert client.post(url(mid), json={}, headers=anon).status_code == 401
    assert client.get(url(mid), headers=INTERNAL).status_code == 401
    assert client.delete(url(mid, posted.json()["id"]), headers=INTERNAL).status_code == 401
    assert client.get(url(mid), headers=NOBODY).status_code == 401
    assert client.get(url(mid)).json()["highlights"][0]["text"] == "from chat"


def test_websocket_listeners_get_the_highlight(client):
    mid = client.post("/api/v1/meetings", json={"title": "Live"}).json()["id"]
    with client.websocket_connect(f"/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
        assert ws.receive_json()["type"] == "ready"
        made = client.post(url(mid), json={"at_ms": 4000, "text": "decision"}).json()
        event = ws.receive_json()
    assert event == {"type": "highlight", "highlight": made}


async def test_sse_listeners_get_the_highlight(live_server):
    base, state = live_server
    mid = state.meetings.create("sse", "api")["id"]
    headers = {"Authorization": f"Bearer {API_KEY}"}
    async with httpx.AsyncClient(base_url=base, headers=headers, timeout=15) as http:
        async with http.stream("GET", f"/api/v1/meetings/{mid}/events") as r:
            lines = r.aiter_lines()
            async for line in lines:  # the initial status event: the subscription exists now
                if line.startswith("data:"):
                    break
            made = (await http.post(url(mid), json={"at_ms": 2500, "text": "mark"})).json()
            event, data = None, None
            async for line in lines:
                if line.startswith("event:"):
                    event = line.split(": ", 1)[1]
                elif line.startswith("data:") and event == "highlight":
                    data = json.loads(line[5:])
                    break
    assert data == {"type": "highlight", "highlight": made}


def test_highlights_go_into_the_notes_prompt(make_client):
    fake = FakeLlm("## Summary\nok")
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("Ann", 0, 1000, "We discussed pricing. " * 17)])
    client.post(url(mid), json={"at_ms": 75_000, "text": "Customer said the price is too high"})
    client.post(url(mid), json={"at_ms": 3_700_000})
    client.post(f"/api/v1/meetings/{mid}/notes/generate", json={})
    user = FakeLlm.user_of(fake.requests[0])
    assert "## Moments the user marked" in user
    assert "- [1:15] Customer said the price is too high" in user and "- [1:01:40] (marked, no text)" in user
    assert user.index("Moments the user marked") < user.index("## Transcript")  # before the transcript, after the user's notes
    # the agent's prompt (MCP) carries them too
    from quill_server.mcp_server import QuillTools

    assert "Customer said the price is too high" in QuillTools(state_of(client)).meeting_notes_prompt(mid)


def test_a_meeting_without_highlights_adds_no_section(make_client):
    fake = FakeLlm("ok")
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello " * 50)])
    client.post(f"/api/v1/meetings/{mid}/notes/generate", json={})
    assert "Moments the user marked" not in FakeLlm.user_of(fake.requests[0])


def test_mcp_add_highlight(client):
    state = state_of(client)
    tool = tool_errors(dict(state.mcp_tools)["add_highlight"])
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    assert tool(mid, "Budget approved", 61_000) == f"ok {client.get(url(mid)).json()['highlights'][0]['id']} at 1:01"
    assert client.get(url(mid)).json()["highlights"][0]["author"] == "agent"
    assert tool(mid, "At the start").startswith("ok ")  # no at_ms and no live session: 0
    with pytest.raises(ToolError, match="text is required"):
        tool(mid, "  ")
    with pytest.raises(ToolError, match="not_found"):
        tool("not_aaaaaaaaaaaaaa", "x")


def test_deleting_the_meeting_removes_its_highlights(client):
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    client.post(url(mid), json={"text": "x"})
    state = state_of(client)
    assert state.db.scalar("SELECT COUNT(*) FROM highlights") == 1
    client.delete(f"/api/v1/meetings/{mid}")
    assert state.db.scalar("SELECT COUNT(*) FROM highlights") == 0
    assert isinstance(state.features["highlights"], Highlights)
