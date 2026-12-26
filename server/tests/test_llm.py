"""The shared LLM client, the agent brief, the auto title and the notes conventions."""

from __future__ import annotations

import json
import socket
import threading

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from quill_server.config import Config
from quill_server.errors import ApiError
from quill_server.features.llm import LlmService
from quill_server.notes import BUILTIN_TEMPLATES, SYSTEM_PROMPT, clean_title

from .conftest import review_draft, seed_meeting, state_of, wait_for
from .test_qa_import_paths import meta_naming
from .llm_fake import LLM, FakeLlm, sse_body

DEFAULT_TITLE = "Meeting 2026-12-19 10:00"


def service(fake: FakeLlm, **env) -> LlmService:
    config = Config(**{**LLM, **env})
    return LlmService(config, fake.client())


async def collect(stream) -> list[str]:
    return [piece async for piece in stream]


async def test_complete_and_stream_speak_the_openai_form():
    fake = FakeLlm("Hello there, friend")
    llm = service(fake)
    messages = [{"role": "user", "content": "hi"}]
    assert await llm.complete(messages) == "Hello there, friend"
    pieces = await collect(llm.stream(messages))
    assert "".join(pieces) == "Hello there, friend" and len(pieces) > 1
    plain, streamed = fake.requests
    assert plain["model"] == "tiny" and plain["messages"] == messages and "stream" not in plain
    assert streamed["stream"] is True
    assert fake.headers[0]["authorization"] == "Bearer sk-test"


async def test_stream_ignores_comments_malformed_chunks_and_stops_at_done():
    def handler(request):
        import httpx

        body = (
            b": ping\n\ndata: not json\n\ndata: {\"choices\": []}\n\n"
            b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
            b"data: [DONE]\n\n"
            b'data: {"choices":[{"delta":{"content":"never"}}]}\n\n'
        )
        return httpx.Response(200, content=body)

    import httpx

    llm = LlmService(Config(**LLM), lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await collect(llm.stream([])) == ["a"]


async def test_failures_are_llm_failed_and_unconfigured_is_no_llm():
    fake = FakeLlm()
    fake.status = 503
    llm = service(fake)
    with pytest.raises(ApiError) as plain:
        await llm.complete([])
    assert plain.value.status == 502 and plain.value.code == "llm_failed" and "503" in plain.value.message
    with pytest.raises(ApiError) as streamed:
        await collect(llm.stream([]))
    assert streamed.value.code == "llm_failed" and "model not available" in streamed.value.message

    off = LlmService(Config(), FakeLlm().client())
    assert off.configured is False
    for call in (off.complete([]), collect(off.stream([]))):
        with pytest.raises(ApiError) as exc:
            await call
        assert exc.value.status == 409 and exc.value.code == "no_llm"
    empty = FakeLlm("")
    with pytest.raises(ApiError, match="no text"):
        await service(empty).complete([])


def test_streaming_over_a_real_socket_with_lines_split_across_chunks():
    """MockTransport hands over whole bodies; a real server splits SSE lines anywhere."""
    app = FastAPI()
    seen = {}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        seen["auth"] = request.headers.get("authorization")
        body = sse_body("The budget was approved on Friday.", piece=5)

        async def slices():
            for i in range(0, len(body), 13):  # odd size: cuts lines and JSON in the middle
                yield body[i : i + 13]

        return StreamingResponse(slices(), media_type="text/event-stream")

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        assert wait_for(lambda: server.started, 20)
        import asyncio

        llm = LlmService(Config(llm_base_url=f"http://127.0.0.1:{port}/v1", llm_model="m", llm_api_key="k"))
        pieces = asyncio.run(collect(llm.stream([{"role": "user", "content": "x"}])))
    finally:
        server.should_exit = True
        thread.join(15)
    assert "".join(pieces) == "The budget was approved on Friday." and seen["auth"] == "Bearer k"


def test_the_app_starts_without_an_llm_and_the_service_says_so(client):
    state = state_of(client)
    assert state.features["llm"].configured is False
    assert client.get("/health").status_code == 200


def test_system_prompt_has_grounding_agent_brief_and_vocabulary(make_client):
    client = make_client(notes_client=FakeLlm().client(), **LLM)
    state = state_of(client)
    llm = state.features["llm"]
    assert llm.configured and llm is state.notes.llm
    base = llm.system("You do a thing.")
    assert base.startswith("You do a thing.") and "Never invent facts" in base and "About the user" not in base

    client.put("/api/v1/settings/ai.agent_brief", json={"value": "I run Acme Corp. Ann is my CFO."})
    assert "I run Acme Corp. Ann is my CFO." in llm.system("x")

    class Vocabulary:
        def terms(self):
            return ["Quillbert", "Zyxel"]

    state.features["vocabulary"] = Vocabulary()  # built by another feature; read only when present
    assert "Quillbert, Zyxel" in llm.system("x")

    class Broken:
        def terms(self):
            raise RuntimeError("boom")

    state.features["vocabulary"] = Broken()
    assert "Quillbert" not in llm.system("x")  # a broken vocabulary never breaks a prompt


def test_agent_brief_setting_is_validated(client):
    assert client.get("/api/v1/settings/ai.agent_brief").json()["value"] == ""
    assert client.put("/api/v1/settings/ai.agent_brief", json={"value": "x" * 4001}).status_code == 422
    assert client.put("/api/v1/settings/ai.agent_brief", json={"value": 5}).status_code == 422
    assert client.put("/api/v1/settings/ai.agent_brief", json={"value": "x" * 4000}).status_code == 200


def test_notes_prompts_carry_citation_and_action_item_rules(make_client):
    fake = FakeLlm("## Summary\nok")
    client = make_client(notes_client=fake.client(), **LLM)
    client.put("/api/v1/settings/ai.agent_brief", json={"value": "I am Dana from Acme."})
    mid = seed_meeting(client, [("Ann", 0, 1000, "We ship Friday. " * 17)])
    client.post(f"/api/v1/meetings/{mid}/notes/generate", json={})
    system, user = FakeLlm.system_of(fake.requests[0]), FakeLlm.user_of(fake.requests[0])
    assert "[m:ss]" in system and "- [ ] **Owner**: task [h:mm:ss]" in system
    assert "I am Dana from Acme." in system and "Never invent facts" in system
    assert "[m:ss]" in user and "- [ ] **Owner**: task [h:mm:ss]" in user  # the template says it too
    assert all("[m:ss]" in prompt for _, _, prompt in BUILTIN_TEMPLATES)
    assert "[m:ss]" in SYSTEM_PROMPT


# --- auto title ---


def titled(make_client, fake, **kw):
    return make_client(notes_client=fake.client(), **LLM, **kw)


def settle(client):
    client.portal.call(state_of(client).hooks.drain)
    client.portal.call(state_of(client).meetings.drain_background)


def accept(client, mid):
    draft = state_of(client).meetings.note_draft(mid)
    assert draft and review_draft(client, mid, draft).is_success


def title_of(client, mid):
    return client.get(f"/api/v1/meetings/{mid}").json()["title"]


def test_a_default_title_becomes_an_ai_title_of_at_most_eight_words(make_client):
    fake = FakeLlm('"Acme renewal pricing and the contract end date for next year."\n')
    client = titled(make_client, fake, auto_notes=True)
    mid = seed_meeting(client, [("Ann", 0, 1000, "Let's talk about the Acme renewal. " * 10)], None)
    settle(client)
    assert title_of(client, mid).startswith('Meeting ')
    accept(client, mid)
    assert title_of(client, mid) == "Acme renewal pricing and the contract end date"
    request = fake.requests[-1]
    assert "Acme renewal" in FakeLlm.user_of(request) and "at most 8 words" in FakeLlm.system_of(request)
    state = state_of(client)
    assert "Acme renewal pricing" in (state.meetings.session_path(state.meetings.require(mid)) / "transcript.md").read_text()


def test_the_auto_title_never_overwrites_a_title_somebody_set(make_client):
    fake = FakeLlm("A Generated Title")
    client = titled(make_client, fake)
    kept = seed_meeting(client, [("Ann", 0, 1000, "hello")], "Quarterly board review")
    settle(client)
    assert title_of(client, kept) == "Quarterly board review" and fake.requests == []

    # an agent that titled it through save_notes
    created = client.post("/api/v1/meetings", json={}).json()["id"]
    assert title_of(client, created).startswith("Meeting ")
    from quill_server.mcp_server import QuillTools

    QuillTools(state_of(client)).save_notes(created, "## Summary\nx", title="Agent chosen")
    assert title_of(client, created).startswith('Meeting ')
    accept(client, created)
    state = state_of(client)
    state.meetings.replace_segments(created, [{"track_id": "", "speaker": "Ann", "start_ms": 0, "end_ms": 900, "text": "hi"}])
    state.meetings.complete(created, engine="fake", model="m")
    settle(client)
    assert title_of(client, created) == "Agent chosen" and fake.requests == []


def test_a_rename_during_the_llm_call_wins(make_client):
    state_box = {}

    def reply(body):
        # the user renames the meeting while the model is still thinking
        state_box["state"].meetings.update(state_box["mid"], title="My own name")
        return "Late Generated Title"

    fake = FakeLlm(reply)
    client = titled(make_client, fake)
    state = state_box["state"] = state_of(client)

    async def make():
        row = state.meetings.create(None, "api")
        state.meetings.replace_segments(row["id"], [{"track_id": "", "speaker": "A", "start_ms": 0, "end_ms": 900, "text": "hi"}])
        return row["id"]

    mid = state_box["mid"] = client.portal.call(make)
    client.portal.call(state.notes.suggest_title, state.meetings.require(mid), ['hi'])
    assert title_of(client, mid) == "My own name"


def test_no_title_without_an_llm_or_with_a_failing_one(client, make_client):
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")], DEFAULT_TITLE)
    settle(client)
    assert title_of(client, mid) == DEFAULT_TITLE

    def fail_title(body):
        if FakeLlm.system_of(body).startswith('You title'):
            raise RuntimeError('title unavailable')
        return 'ok'

    fake = FakeLlm(fail_title)
    broken = titled(make_client, fake, auto_notes=True)
    mid2 = seed_meeting(broken, [("Ann", 0, 1000, "hello " * 50)], None)
    original = title_of(broken, mid2)
    settle(broken)  # the failure is logged, never raised
    assert len(fake.requests) == 2
    accept(broken, mid2)
    assert title_of(broken, mid2) == original


def test_imported_default_titles_count_as_default(make_client):
    client = titled(make_client, FakeLlm("Imported Call About Pricing"), auto_notes=True)
    transcript = {'segments': [dict(speaker='Ann', start_ms=0, end_ms=1000, text='pricing ' * 50)]}
    mid = client.post('/api/v1/imports/quill', files=[
        ('file', ('meta.json', json.dumps(meta_naming('mic.wav')))),
        ('file', ('transcript.json', json.dumps(transcript))),
    ]).json()['id']
    settle(client)
    assert title_of(client, mid).startswith('Imported session')
    accept(client, mid)
    assert title_of(client, mid) == "Imported Call About Pricing"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Title: **Budget review**", "Budget review"),
        ("  'One two three four five six seven eight nine ten'  ", "One two three four five six seven eight"),
        ("\n\nSprint planning.\nExtra line", "Sprint planning"),
        ("", ""),
    ],
)
def test_clean_title(raw, expected):
    assert clean_title(raw) == expected


def test_mcp_save_notes_title_is_optional_and_validated(client):
    from quill_server.mcp_server import QuillTools
    from mcp.server.mcpserver.exceptions import ToolError

    tools = QuillTools(state_of(client))
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")], "Old")
    assert 'review in Quill' in tools.save_notes(mid, "## Summary\none")
    accept(client, mid)
    assert title_of(client, mid) == 'Old'
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")], None)
    assert 'review in Quill' in tools.save_notes(mid, "## Summary\ntwo", title="  New title  ")
    assert title_of(client, mid).startswith('Meeting ')
    accept(client, mid)
    assert title_of(client, mid) == 'New title'
    with pytest.raises(ToolError, match="title cannot be empty"):
        tools.save_notes(mid, "## Summary\nthree", title="  ")
    assert client.get(f"/api/v1/meetings/{mid}?include=notes").json()["ai_notes_md"] == "## Summary\ntwo"
