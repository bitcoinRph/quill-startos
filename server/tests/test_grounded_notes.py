"""Exercise the notes path through HTTP, including the actual outgoing chat payloads."""

import json
import re

import httpx
import pytest

from quill_server.transcripts import compact_line

from .conftest import seed_meeting, state_of, wait_for
from .llm_fake import LLM, FakeLlm


def generate(client, mid, template="general"):
    return client.post(f"/api/v1/meetings/{mid}/notes/generate", json={"template_id": template})


def check_budget(body):
    assert set(body) == {"model", "messages", "temperature", "max_tokens"}
    assert body["max_tokens"] > 0
    size = sum(len(m["content"].encode()) for m in body["messages"])
    assert size + 256 + body["max_tokens"] <= 4096


def test_whole_requests_fit_and_each_part_reaches_the_next_round_in_order(make_client):
    # Enough multibyte text to overflow even the first round of digests.
    segments = [("Léa", i * 60000, i * 60000 + 100, f"line{i:03d} " + "🌊" * 74) for i in range(80)]
    maps, reductions = [], []

    def reply(body):
        user = FakeLlm.user_of(body)
        if "Template instructions:" in user:
            return "Final notes [0:00:00] [1:19:00]"
        ids = re.findall(r"line(\d+)", user)
        if ids:
            maps.append([line for line in user.splitlines() if "Léa:" in line])
            return f"first{ids[0]} last{ids[-1]} " + "detail " * 68
        pairs = re.findall(r"first(\d+) last(\d+)", user)
        reductions.extend(pairs)
        return "\n".join(f"first{a} last{b}" for a, b in pairs)

    fake = FakeLlm(reply)
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, segments)
    state = state_of(client)
    client.put("/api/v1/settings/ai.agent_brief", json={"value": "Brief " + "é" * 50})
    client.patch(f"/api/v1/meetings/{mid}", json={"attendees": ["Léa"], "user_notes_md": "Outline"})
    state.notes.extra_context.append(lambda _: "Marked item")
    assert generate(client, mid, "sales").status_code == 200
    for body in fake.requests:
        check_budget(body)
        system = fake.system_of(body)
        assert "Brief " in system and "[h:mm:ss]" in system
        assert "Granola" not in system and "from one hour on" not in system
        assert "exclusions" in system and "year" in system and "tomorrow" in system
    assert [line for batch in maps for line in batch] == [compact_line(s) for s in state.meetings.segments(mid)]
    expected = [(re.search(r"line(\d+)", b[0])[1], re.search(r"line(\d+)", b[-1])[1]) for b in maps]
    assert len(maps) > 2 and reductions == expected
    final = fake.user_of(fake.requests[-1])
    assert re.findall(r"first(\d+) last(\d+)", final) == expected
    assert all(s in final for s in ("Outline", "Marked item", "Attendees: Léa", "Buying signals"))


def test_short_call_cites_only_transcript_facts(make_client):
    fake = FakeLlm("- Quote tomorrow [0:00:03]\n- Private reminder")
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("Bea", 3000, 4000, "Quote tomorrow, not Wednesday.")])
    client.patch(f"/api/v1/meetings/{mid}", json={"user_notes_md": "Private reminder"})
    assert generate(client, mid).status_code == 200
    body, = fake.requests
    check_budget(body)
    assert "[0:00:03] Bea:" in fake.user_of(body)
    assert "user notes alone" in fake.system_of(body)
    for t in client.get("/api/v1/templates").json()["templates"]:
        assert "[h:mm:ss]" in t["prompt"] and "from one hour on" not in t["prompt"]


@pytest.mark.parametrize("source", ["segment", "template", "notes", "brief", "terms", "marked", "attendees"])
def test_no_silent_clipping_or_model_calls_for_oversized_input(make_client, source):
    fake = FakeLlm()
    client = make_client(notes_client=fake.client(), **LLM)
    huge = "private " + "漢" * 1500
    mid = seed_meeting(client, [("A", 0, 500, "start"), ("B", 500, 700, huge if source == "segment" else "end")])
    state = state_of(client)
    template = "general"
    if source == "template":
        template = state.notes.save_template(None, "Big", huge)["id"]
    if source == "notes":
        state.meetings.update(mid, user_notes_md=huge)
    if source == "attendees":
        state.meetings.update(mid, attendees=[{"name": f"Guest {i}"} for i in range(400)])
    if source == "brief":
        assert client.put("/api/v1/settings/ai.agent_brief", json={"value": huge}).is_success
    if source == "terms":
        class Terms:
            def terms(self):
                return [huge]
        state.features["vocabulary"] = Terms()
    if source == "marked":
        state.notes.extra_context.append(lambda _: huge)
    response = generate(client, mid, template)
    assert response.status_code == 413 and "private" not in response.text
    assert not fake.requests and not state.meetings.require(mid)["ai_notes_md"]


def test_nonshrinking_digests_stop_without_saving(make_client):
    fake = FakeLlm("word " * 320)
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("A", i, i + 1, "x" * 1400) for i in range(4)])
    assert generate(client, mid).status_code == 502
    assert 4 < len(fake.requests) <= 8
    assert not state_of(client).meetings.require(mid)["ai_notes_md"]
    for body in fake.requests:
        check_budget(body)


@pytest.mark.parametrize("error", ["timeout", "http", "length", "incomplete", "status", "blank", "malformed", "citation"])
def test_failure_does_not_leak_or_replace_previous_notes(make_client, error, caplog):
    def handler(request):
        if error == "timeout":
            raise httpx.ReadTimeout("private", request=request)
        if error == "http":
            return httpx.Response(500, text="private")
        text = {"blank": "  ", "malformed": ["private"], "citation": "private [0:37:09]"}.get(error, "private")
        choice = {"message": {"content": text}, "finish_reason": error if error in ("length", "incomplete") else "stop"}
        return httpx.Response(200, json={"choices": [choice], "status": "incomplete" if error == "status" else "completed"})

    client = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), **LLM)
    mid = seed_meeting(client, [("A", 0, 500, "private")])
    client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": "keep", "source": "agent"})
    response = generate(client, mid)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "llm_failed"
    assert "private" not in response.text + caplog.text
    if error == "timeout":
        assert "timed out" in response.json()["error"]["message"]
    meetings = state_of(client).meetings
    row = meetings.require(mid)
    assert (row["ai_notes_md"], row["ai_notes_source"]) == ("keep", "agent")
    assert (meetings.session_path(row) / "notes.md").read_text() == "keep"


@pytest.mark.parametrize("stage", ["map", "reduce", "final"])
def test_auto_failure_at_any_stage_logs_no_payload_and_writes_nothing(make_client, caplog, stage):
    seen = []

    def handler(request):
        user = FakeLlm.user_of(json.loads(request.content))
        step = "final" if "Template instructions:" in user else "map" if "private" in user else "reduce"
        seen.append(step)
        if step == stage and (stage != "map" or len(seen) == 2):
            raise httpx.ReadTimeout("private", request=request)
        text = "word " * 120 if step == "map" else "short digest"
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    client = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), auto_notes=True, **LLM)
    mid = seed_meeting(client, [("A", i, i + 1, "private " + "x" * 1400) for i in range(5)])
    assert wait_for(lambda: "auto notes" in caplog.text)
    assert seen[-1] == stage and "private" not in caplog.text
    meetings = state_of(client).meetings
    row = meetings.require(mid)
    assert not row["ai_notes_md"] and not (meetings.session_path(row) / "notes.md").exists()
