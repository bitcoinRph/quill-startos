"""Exercise the notes path through HTTP, including the actual outgoing chat payloads."""

import json
import re

import httpx
import pytest

from quill_server.transcripts import compact_line

from .conftest import review_draft, seed_meeting, state_of, wait_for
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
    expected = [(re.findall(r"line(\d+)", b[0])[0], re.findall(r"line(\d+)", b[-1])[0]) for b in maps]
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


def test_failed_notes_file_write_rolls_back_database(make_client, monkeypatch):
    fake = FakeLlm("New notes")
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("A", 0, 500, "hello")])
    meetings = state_of(client).meetings
    meetings.save_notes(mid, "Original", "agent")

    def full_disk(path, data):
        raise OSError("private")

    draft = generate(client, mid).json()
    monkeypatch.setattr("quill_server.meetings.atomic_write", full_disk)
    response = review_draft(client, mid, draft)
    assert response.status_code == 500 and "private" not in response.text
    row = meetings.require(mid)
    assert (row["ai_notes_md"], row["ai_notes_source"]) == ("Original", "agent")
    assert (meetings.session_path(row) / "notes.md").read_text() == "Original"


def test_background_failure_is_not_ignored(make_client, caplog):
    def unavailable(mid):
        raise RuntimeError("private")

    fake = FakeLlm()
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("A", 0, 500, "hello")])
    state_of(client).notes.extra_context.append(unavailable)
    response = generate(client, mid)
    assert response.status_code == 502 and "private" not in response.text + caplog.text
    assert not fake.requests


@pytest.mark.parametrize("reply", ["Calendar [0:02]", "- [ ] Send quote (due 2028-01-02) [0:00:02]"])
def test_rejects_short_times_and_invented_iso_year(make_client, reply):
    fake = FakeLlm(reply)
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("Lee", 2000, 3000, "I'll send the quote January second.")])
    assert generate(client, mid).status_code == 502
    assert not state_of(client).meetings.require(mid)["ai_notes_md"]


def test_unbounded_completion_keeps_its_contract(make_client):
    def handler(request):
        assert "max_tokens" not in json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "text"}, "finish_reason": "length"}]})

    client = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), **LLM)
    assert client.portal.call(state_of(client).notes.llm.complete, []) == "text"


@pytest.mark.parametrize("base,model,local", [
    ("http://ollama.startos:11434/v1", "gemma4:e4b", True),
    ("http://ollama.startos:11434/v1", "other", False),
    ("https://llm.test/v1", "gemma4:e4b", False),
])
def test_only_known_local_gemma_uses_reply_budget_for_text(make_client, base, model, local):
    fake = FakeLlm("notes")
    client = make_client(notes_client=fake.client(), llm_base_url=base, llm_model=model)
    mid = seed_meeting(client, [("A", 0, 500, "hello")])
    assert generate(client, mid).status_code == 200
    client.portal.call(state_of(client).notes.llm.complete, [])
    bounded, regular = fake.requests
    assert bounded.get("reasoning_effort") == ("none" if local else None)
    assert "reasoning_effort" not in regular


def test_multiple_reductions_keep_both_ends_and_the_middle(make_client):
    stages = []

    def reply(body):
        user = FakeLlm.user_of(body)
        ids = re.findall(r"tag\d+", user)
        if "Template instructions:" in user:
            stages.append("final")
            return " ".join(ids)
        if "raw:" in user:
            stages.append("map")
            return ids[0] + " first " + "x" * 800
        if "first" in user:
            stages.append("reduce1")
            return " ".join(ids) + " second " + "y" * 520
        stages.append("reduce2")
        return " ".join(ids)

    fake = FakeLlm(reply)
    client = make_client(notes_client=fake.client(), **LLM)
    tags = [f"tag{i}" for i in range(16)]
    mid = seed_meeting(client, [("A", i, i + 1, f"raw:{tag} " + "z" * 1300) for i, tag in enumerate(tags)])
    assert generate(client, mid).json()["markdown"].split() == tags
    assert list(dict.fromkeys(stages)) == ["map", "reduce1", "reduce2", "final"]
    for body in fake.requests:
        check_budget(body)


def test_incomplete_provider_status_cannot_save_text(make_client):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "partial"}}], "finish_reason": "length"})

    client = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), **LLM)
    mid = seed_meeting(client, [("A", 0, 500, "hello")])
    assert generate(client, mid).status_code == 502
    assert not state_of(client).meetings.require(mid)["ai_notes_md"]


def test_transport_timeout_is_safe_even_without_an_http_response(make_client):
    def timeout(request):
        raise TimeoutError("private")

    client = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(timeout)), **LLM)
    mid = seed_meeting(client, [("A", 0, 500, "hello")])
    response = generate(client, mid)
    assert response.status_code == 502 and "timed out" in response.text and "private" not in response.text
    assert not state_of(client).meetings.require(mid)["ai_notes_md"]


def test_action_citation_survives_a_trailing_period(make_client):
    from quill_server.features.actions import parse_action_items

    fake = FakeLlm("## Action items\n- [ ] **Sam**: Send the invite Wednesday [0:04:58].")
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("Sam", 298000, 299000, "I'll send the invite Wednesday.")])
    markdown = generate(client, mid, "sales").json()["markdown"]
    action, = parse_action_items(markdown)
    assert action["source_ms"] == 298000 and action["due"] is None
    assert action["text"] == "Send the invite Wednesday"
    prompt = FakeLlm.user_of(fake.requests[0])
    assert "job values" in prompt and "unassigned" in prompt


async def test_manual_check_does_not_count_verbatim_digest_quotes_as_new_input(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from . import check_grounded_notes as check

    sample = tmp_path / "meeting.txt"
    sample.write_text("0:01 Jo|No weekends.\n0:02 Jo|" + "a" * 1200 + "\n0:03 Jo|" + "b" * 1200)
    fake = FakeLlm("[0:00:01] Jo: No weekends.")
    monkeypatch.setattr(check, "default_client", fake.client())
    await check.run(SimpleNamespace(sample=sample, endpoint=LLM["llm_base_url"], model="tiny"))
    assert len(fake.requests) == 3


def test_dense_facts_can_borrow_reply_space_instead_of_getting_reduced_again(make_client):
    def reply(body):
        user = FakeLlm.user_of(body)
        if "Template instructions:" in user:
            return "Complete notes"
        return "value " * 125

    fake = FakeLlm(reply)
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, [("Jo", i, i + 1, "x" * 1200) for i in range(2)])
    assert generate(client, mid, "sales").status_code == 200
    first, last, final = fake.requests
    assert 640 <= final["max_tokens"] < 1024
    assert FakeLlm.user_of(final).count("value") == 250
    for body in (first, last, final):
        check_budget(body)
