"""Exercise the bounded chat contract without a live model or QA checkout."""
import json
import re

import httpx
import pytest

from quill_server.config import Config
from quill_server.note_parts import Budget, estimate_tokens
from quill_server.notes import DIGEST_HEADER
from quill_server.transcripts import compact_line

from .conftest import review_draft, seed_meeting, sign_in, state_of
from .llm_fake import LLM, FakeLlm


def call(minutes=5):
    return [("Ana", i * 6000, i * 6000 + 5000,
             f"Item {i}: check the quote and send the written price list to the office tomorrow.")
            for i in range(minutes * 10)]


def request(client, mid):
    sign_in(client)
    return client.post(f"/api/v1/meetings/{mid}/notes/generate", json={"template_id": "sales"})


def test_five_minutes_are_intact_in_one_request(make_client):
    fake = FakeLlm("Summary")
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, call())
    assert request(c, mid).json()["warnings"] == []
    body, = fake.requests
    sent = fake.user_of(body).split("## Transcript\n")[1].splitlines()
    assert [line.removeprefix("> ") for line in sent] == [compact_line(s) for s in state_of(c).meetings.segments(mid)]
    assert body["max_tokens"] == 1024 and "Buying signals" in fake.user_of(body)
    assert "due YYYY" not in str(body)


def test_write_up_orders_facts_by_real_times_without_losing_uncited_lines():
    from quill_server.notes import _ordered_facts

    source = ["[0:00:00] Ana: One", "[0:01:00] Ana: Two"]
    reply = "[0:01:00] Two\nUncited\n[9:59:59] Bad link\n[0:00:00] One"
    times, lines = _ordered_facts([(source, reply)], [0, 60])
    assert times == [0, 60, 60, 60]
    assert lines == ["[0:00:00] One", "[0:01:00] Two", "Uncited", "[9:59:59] Bad link"]


def test_every_fact_reaches_one_write_up_in_three_hours(make_client):
    extracted, received, raw = [], [], []
    sizes = []

    def answer(body):
        user = FakeLlm.user_of(body)
        assert sum(estimate_tokens(m["content"]) for m in body["messages"]) + body["max_tokens"] + 256 <= 4096
        assert "Compress these" not in user
        if DIGEST_HEADER in user:
            assert "Buying signals" in user
            received.append(user.split(DIGEST_HEADER)[1].splitlines())
            return f"## Summary\nWrite-up {len(received)}"
        if raw:
            context, user = user.split("\n\n", 1)
            assert context.splitlines() == ["Context (already covered):", *(f"> {line}" for line in raw[-2:])]
        sizes.append(estimate_tokens(user))
        lines = user.splitlines()
        raw.extend(lines)
        facts = [line.split(": check")[0] + " send quote" for line in lines[::2]]
        extracted.extend(facts)
        return "\n".join(facts)

    fake = FakeLlm(answer)
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, call(180))
    result = request(c, mid).json()
    state = state_of(c)
    assert raw == [compact_line(s) for s in state.meetings.segments(mid)]
    assert min(sizes) >= 0.9 * max(sizes)
    assert len(received) > 1 and len(set(extracted)) == len(extracted)
    assert [line for group in received for line in group] == extracted
    assert state.db.scalar("SELECT digest_md FROM note_drafts WHERE meeting_id=?", (mid,)).splitlines() == extracted
    assert "digest_md" not in result
    assert re.findall(r"(?m)^# Part (\d+) \(\d+:\d\d to \d+:\d\d\)$", result["markdown"]) == [
        str(i + 1) for i in range(len(received))]
    assert result["markdown"].count("Write-up ") == len(received)


@pytest.mark.parametrize("zone, expected", [({}, "Wednesday 2025-12-31"),
                                             ({"TIMEZONE": "America/Chicago"}, "Tuesday 2025-12-30")])
def test_meeting_day_at_utc_midnight(make_client, zone, expected):
    fake = FakeLlm("Summary")
    c = make_client(notes_client=fake.client(), extras=zone, **LLM)
    mid = seed_meeting(c, call())
    state_of(c).db.execute("UPDATE meetings SET started_at='2025-12-31T01:00:00Z' WHERE id=?", (mid,))
    assert request(c, mid).is_success
    assert f"Date: {expected}\n" in fake.user_of(fake.requests[0])


def test_wrong_zone_fails_plainly(make_client):
    with pytest.raises(ValueError, match="QUILL_TIMEZONE.*IANA"):
        make_client(extras={"TIMEZONE": "Mars/Chicago"})


def test_budget_settings_and_estimate():
    assert estimate_tokens("aé") == 2 and estimate_tokens("abc🌊") == 3
    assert Budget.read(Config()) == Budget(4096, 1024)
    for n, reply in [(8192, 1024), (16000, 2000), (65536, 4096)]:
        assert Budget.read(Config.from_env({"QUILL_LLM_CONTEXT_TOKENS": str(n)})) == Budget(n, reply)
    with pytest.raises(ValueError, match="LLM_REPLY_TOKENS"):
        Budget.read(Config(extras={"LLM_REPLY_TOKENS": "0"}))


@pytest.mark.parametrize("duration, words", [(59999, 49), (120000, 49), (20000, 4)])
def test_too_short_never_calls_model(make_client, duration, words):
    fake = FakeLlm()
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, [("A", 90000, 90000 + duration, "word " * words)])
    res = request(c, mid)
    assert res.status_code == 409 and res.json()["error"]["code"] == "too_short"
    assert not fake.requests and state_of(c).meetings.note_draft(mid) is None


def test_repaired_date_links_and_owner_survive_review(make_client):
    fake = FakeLlm("## Action items\n- [ ] **Team Lead Ana**: Send quote (due 2028-01-02) [1:00, 9:59:59]\n"
                   "- [ ] **Someone**: Check prices [0:01:07]\n- [ ] **Jo**: Check date [0:02:01]")
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, call())
    assert c.post(f"/api/v1/meetings/{mid}/highlights", json={"at_ms": 67000, "text": "Price"}).is_success
    draft = request(c, mid).json()
    assert draft["markdown"] == ("## Action items\n- [ ] **Team Lead Ana**: Send quote [0:01:00]\n"
                                 "- [ ] **Jo**: Check date [0:02:00]\n\n## Open questions\n- Check prices [0:01:07]")
    assert sorted(w["kind"] for w in draft["warnings"]) == ["date_removed", "no_owner", "time_moved", "unknown_time"]
    assert draft == c.get(f"/api/v1/meetings/{mid}/notes/draft").json()["draft"]
    assert review_draft(c, mid, draft).is_success
    actions = c.get("/api/v1/actions", params={"meeting_id": mid}).json()["actions"]
    assert sorted(a["owner"] for a in actions) == ["Jo", "Team Lead Ana"]
    assert not any(a["due"] for a in actions)


def response(text="Safe", *, usage=None, finish="stop"):
    data = {"choices": [{"message": {"content": text}, "finish_reason": finish}]}
    if usage is not None:
        data["usage"] = usage
    return httpx.Response(200, json=data)


def transport(make_client, handler, **settings):
    return make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                       extras=settings, **LLM)


@pytest.mark.parametrize("fault", ["empty", "no body", "gateway timeout", "timeout", "length", "low", "full",
                                    "cached full", "400", "401", "403"])
def test_bad_replies_never_become_drafts(make_client, fault):
    calls = []

    def handler(req):
        calls.append(req)
        if fault.isdigit():
            return httpx.Response(int(fault), text="private")
        if fault == "timeout":
            raise httpx.ReadTimeout("private")
        if fault == "empty":
            return response("  ")
        if fault == "no body":
            return httpx.Response(200)
        if fault == "gateway timeout":
            return httpx.Response(504)
        if fault == "cached full":
            return response("private", usage={"prompt_tokens": 10, "cached_tokens": 3700, "completion_tokens": 386})
        if fault == "length":
            return response("private", finish="length")
        return response("private", usage={"prompt_tokens": 3 if fault == "low" else 3500, "completion_tokens": 596})

    c = transport(make_client, handler)
    mid = seed_meeting(c, call())
    res = request(c, mid)
    assert res.status_code == 502 and "part 1 of 1" in res.text and "private" not in res.text
    assert len(calls) == (1 if fault.isdigit() else 2)
    assert state_of(c).meetings.note_draft(mid) is None


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 1, "prompt_tokens_details": {"cached_tokens": 1800}},
                                     {"prompt_tokens": 0, "cache_read_input_tokens": 1820},
                                     {"prompt_tokens": 3800, "completion_tokens": 100,
                                      "prompt_tokens_details": {"cached_tokens": 3700}}])
def test_cached_or_missing_usage_is_not_a_cut(make_client, usage):
    c = transport(make_client, lambda req: response(usage=usage), LLM_CONTEXT_TOKENS="4096", LLM_REPLY_TOKENS="900")
    assert request(c, seed_meeting(c, call())).json()["markdown"] == "Safe"


@pytest.mark.parametrize("fault", ["timeout", "cut", "oversize"])
def test_failure_on_sixth_piece_does_not_repeat_earlier_work(make_client, fault):
    sent = []

    def handler(req):
        body = json.loads(req.content)
        assert body["max_tokens"] == 940
        user = FakeLlm.user_of(body)
        sent.append(user)
        if len(sent) == 6:
            if fault == "timeout":
                raise TimeoutError()
            if fault == "cut":
                return response("unsafe", usage={"prompt_tokens": 2})
            return httpx.Response(400, text="prompt too long")
        return response()

    c = transport(make_client, handler, LLM_REPLY_TOKENS="940")
    mid = seed_meeting(c, call(60))
    assert request(c, mid).json()["markdown"] == "Safe"
    assert all(sent.count(u) == 1 for u in sent[:5])
    assert (sent[5] == sent[6]) == (fault != "oversize")
    if fault == "oversize":
        assert len(sent[6]) < len(sent[5])
    clean = [u for i, u in enumerate(sent) if i != 5 and DIGEST_HEADER not in u]
    assert re.findall(r"(?m)^\[.*?\] Ana: Item (\d+):", "\n".join(clean)) == [str(i) for i in range(600)]
    assert "unsafe" not in state_of(c).db.scalar("SELECT digest_md FROM note_drafts WHERE meeting_id=?", (mid,))


def test_specific_context_error_splits_once(make_client):
    sent = []

    def handler(req):
        sent.append(req)
        return httpx.Response(400, text="context_length_exceeded")

    c = transport(make_client, handler)
    mid = seed_meeting(c, call())
    res = request(c, mid)
    assert res.status_code == 502 and "too long" in res.text and len(sent) == 2
    assert len(sent[1].content) < len(sent[0].content)
    assert state_of(c).meetings.note_draft(mid) is None


def test_sentence_breaks_keep_the_time_and_all_multilingual_text(make_client):
    fake = FakeLlm("Summary")
    c = make_client(notes_client=fake.client(), **LLM)
    sentences = [f"Número {i}: el equipo revisará los costes mañana por la tarde." for i in range(300)]
    mid = seed_meeting(c, [("Ana", 5000, 605000, " ".join(sentences))])
    assert request(c, mid).is_success
    source = [line for b in fake.requests for line in fake.user_of(b).splitlines() if line.startswith("[")]
    assert len(source) > 1 and all(s.startswith("[0:00:05] Ana: Número ") and s.endswith(".") for s in source)
    assert " ".join(s.removeprefix("[0:00:05] Ana: ") for s in source) == " ".join(sentences)


def test_mcp_generation_keeps_even_the_repaired_text_private(make_client):
    from quill_server.mcp_server import QuillTools

    fake = FakeLlm(lambda b: "Send quote [9:50:00]" if DIGEST_HEADER in FakeLlm.user_of(b) else "privatedigest")
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, call(30))
    s = state_of(c)
    result = c.portal.call(QuillTools(s).generate_notes, mid)
    assert "review in Quill" in result and "Send quote" not in result and "9:50:00" not in result and "privatedigest" not in result
    draft = s.meetings.note_draft(mid)
    assert draft and 'Send quote' in draft['markdown'] and '9:50:00' not in draft['markdown']
    assert draft and draft["warnings"][0]["detail"] == "9:50:00"
    assert "privatedigest" in s.db.scalar("SELECT digest_md FROM note_drafts WHERE meeting_id=?", (mid,))
