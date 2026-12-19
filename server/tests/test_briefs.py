"""Briefs: related meetings by people and by title, the LLM brief, and the agent's compact context."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from quill_server.mcp_server import tool_errors

from .conftest import state_of
from .llm_fake import LLM, FakeLlm
from .test_people import seed

BRIEF = "## Context\nAcme is renewing."


def library(client):
    """Four earlier meetings: one with Ann about Acme, one with Bob, an unrelated one, and a Weekly sync with Ann's team."""
    ids = {
        "acme": seed(
            client, ["Ann Lee"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}],
            title="Acme renewal kickoff", at="2026-11-01T10:00:00Z",
        ),
        "bob": seed(client, ["Bob Ray"], attendees=[{"name": "Bob Ray", "email": "bob@globex.io"}], title="Globex budget", at="2026-11-05T10:00:00Z"),
        "lunch": seed(client, ["Cy Fox"], title="Lunch plans", at="2026-11-08T10:00:00Z"),
        "weekly": seed(client, ["Dee"], title="Weekly sync", at="2026-11-09T10:00:00Z"),
    }
    client.put(
        f"/api/v1/meetings/{ids['acme']}/notes",
        json={"source": "agent", "markdown": "## Summary\nAcme wants a 12-month renewal.\n## Action items\n- [ ] **Ann Lee**: send the quote [3:00]\n"},
    )
    client.put(f"/api/v1/meetings/{ids['bob']}/notes", json={"source": "agent", "markdown": "## Summary\nGlobex budget is frozen."})
    return ids


def brief(client, **body):
    return client.post("/api/v1/briefs", json=body)


def test_related_by_shared_people_and_by_title(client):
    ids = library(client)
    r = brief(client, title="Acme renewal call", attendees=["ann@acme.com"])
    assert r.status_code == 200
    related = r.json()["related"]
    assert [m["meeting_id"] for m in related] == [ids["acme"]]
    assert related[0]["title"] == "Acme renewal kickoff" and related[0]["started_at"] == "2026-11-01T10:00:00Z"
    assert related[0]["why"] == "with Ann Lee; similar title"
    assert r.json()["brief_markdown"] is None  # no LLM configured

    by_person = brief(client, attendees=[{"name": "Bob Ray"}]).json()["related"]  # a name is enough
    assert [m["meeting_id"] for m in by_person] == [ids["bob"]] and by_person[0]["why"] == "with Bob Ray"
    by_title = brief(client, title="Renewal prep").json()["related"]
    assert [m["meeting_id"] for m in by_title] == [ids["acme"]] and by_title[0]["why"] == "similar title"


def test_generic_words_and_unknown_people_match_nothing(client):
    library(client)
    assert brief(client, title="Weekly sync", attendees=["Nobody Known"]).json()["related"][0]["title"] == "Weekly sync"  # the exact title
    assert brief(client, title="Sync", attendees=["Nobody Known"]).json()["related"] == []  # "sync" alone says nothing
    assert brief(client, title="Standup call").json()["related"] == []


def test_the_transcript_matches_when_several_title_words_are_discussed(client):
    s = state_of(client)
    mid = seed(client, [], title="Q3 review", at="2026-10-01T10:00:00Z")

    async def put():
        s.meetings.replace_segments(mid, [
            {"track_id": "", "speaker": "Ann", "start_ms": 0, "end_ms": 900, "text": "Acme asked about pricing"},
            {"track_id": "", "speaker": "Ann", "start_ms": 1000, "end_ms": 1900, "text": "and the renewal date"},
        ])

    client.portal.call(put)
    hit = brief(client, title="Acme renewal planning").json()["related"]
    assert [m["meeting_id"] for m in hit] == [mid] and hit[0]["why"] == "discusses acme, renewal"
    assert brief(client, title="Acme dinner").json()["related"] == []  # one shared word out of two is noise


def test_meeting_id_fills_the_subject_and_only_earlier_meetings_count(client):
    ids = library(client)
    later = seed(client, ["Ann Lee"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}], title="Acme renewal call", at="2026-12-01T10:00:00Z")
    after = seed(client, ["Ann Lee"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}], title="Acme renewal wrap-up", at="2026-12-20T10:00:00Z")
    related = brief(client, meeting_id=later).json()["related"]
    got = [m["meeting_id"] for m in related]
    assert later not in got and after not in got and got[0] == ids["acme"]  # not itself, not the future
    assert brief(client, meeting_id="not_aaaaaaaaaaaaaa").status_code == 404


def test_a_brief_needs_something_to_go_on(client):
    assert brief(client).status_code == 400
    assert brief(client, title="  ", attendees=[]).status_code == 400


def test_the_llm_writes_the_brief_from_the_related_notes_only(make_client):
    fake = FakeLlm(BRIEF)
    client = make_client(notes_client=fake.client(), **LLM)
    ids = library(client)
    r = brief(client, title="Acme renewal call", attendees=["Ann Lee"])
    assert r.json()["brief_markdown"] == BRIEF and [m["meeting_id"] for m in r.json()["related"]] == [ids["acme"]]
    body, = fake.requests
    system, user = FakeLlm.system_of(body), FakeLlm.user_of(body)
    assert "## Open items" in system and "Never invent facts" in system
    assert "Upcoming meeting: Acme renewal call" in user and "Attendees: Ann Lee" in user
    assert "Acme wants a 12-month renewal." in user and "send the quote" in user  # notes and open action items
    assert "Globex budget is frozen" not in user  # unrelated meetings are not shown


def test_no_related_meetings_means_no_llm_call_and_an_honest_sentence(make_client):
    fake = FakeLlm(BRIEF)
    client = make_client(notes_client=fake.client(), **LLM)
    r = brief(client, title="Brand new topic", attendees=["Stranger"]).json()
    assert r["related"] == [] and r["brief_markdown"] == "No earlier meetings with these people or on this topic."
    assert fake.requests == []


def test_a_failing_llm_is_a_502(make_client):
    fake = FakeLlm(BRIEF)
    fake.status = 500
    client = make_client(notes_client=fake.client(), **LLM)
    library(client)
    r = brief(client, title="Acme renewal call", attendees=["Ann Lee"])
    assert r.status_code == 502 and r.json()["error"]["code"] == "llm_failed"


def test_the_agent_gets_compact_context_to_write_the_brief_itself(client):
    ids = library(client)
    tool = tool_errors(dict(state_of(client).mcp_tools)["get_brief_context"])
    out = tool(title="Acme renewal call", attendees=["Ann Lee"])
    assert out.startswith("### Acme renewal kickoff (2026-11-01, with Ann Lee; similar title)")
    assert "Acme wants a 12-month renewal." in out and "Open action items:" in out and "send the quote" in out
    assert "Globex" not in out
    assert tool(attendees=["ann@acme.com"]).count("###") == 1
    assert tool(title="Brand new topic") == "no related meetings"
    with pytest.raises(ToolError, match="give a title, attendees or a meeting_id"):
        tool()
    assert ids


def test_a_meeting_without_notes_is_summarised_by_the_start_of_its_transcript(client):
    mid = seed(client, ["Ann Lee"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}], title="Acme call", at="2026-11-01T10:00:00Z")
    out = tool_errors(dict(state_of(client).mcp_tools)["get_brief_context"])(title="Acme planning")
    assert "[0:00] Ann Lee: line 0" in out and mid
