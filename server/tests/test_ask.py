"""Ask Quill: the stream, threads, retrieval within the budget, citations, recipes and the follow-up email."""

from __future__ import annotations

import json
import re


from quill_server.features.ask import split_email
from quill_server.features.ask.context import (
    BUDGET, GAP, ContextMeeting, pick_passages, resolve_citations,
)
from quill_server.features.ask.recipes import builtin_id

from .conftest import seed_meeting, state_of
from .llm_fake import LLM, FakeLlm
from .test_people import seed as seed_people

ANSWER_LINE = "The migration cutover is scheduled for March fourteenth at midnight."


def ask_client(make_client, reply="Nothing found."):
    fake = FakeLlm(reply)
    return make_client(notes_client=fake.client(), **LLM), fake


def events(response) -> list[tuple[str, dict]]:
    """The SSE events of a response body, as (event, data)."""
    out = []
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            out.append((fields["event"], json.loads(fields["data"])))
    return out


def ask(client, **body):
    with client.stream("POST", "/api/v1/ask", json=body) as r:
        r.read()
    return r


def context_of(fake: FakeLlm, index: int = -1) -> str:
    user = FakeLlm.user_of(fake.requests[index])
    return user.split("<context>\n", 1)[1].split("\n</context>", 1)[0]


def long_meeting(client, n=420, target=217, title="Platform weekly"):
    """About 45,000 characters of transcript; one line answers the migration question."""
    rows = []
    for i in range(n):
        text = ANSWER_LINE if i == target else f"Filler remark number {i} about the roadmap and staffing and lunch plans for the team."
        rows.append(("Ann" if i % 2 else "Bob", i * 5000, i * 5000 + 4000, text))
    return seed_meeting(client, rows, title)


# --- no LLM ---


def test_no_llm_is_a_409_json_error_not_a_stream(client):
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    r = ask(client, question="What happened?", meeting_id=mid)
    assert r.status_code == 409 and r.headers["content-type"].startswith("application/json")
    assert r.json()["error"]["code"] == "no_llm"
    assert client.post(f"/api/v1/meetings/{mid}/follow-up").json()["error"]["code"] == "no_llm"
    assert client.get("/api/v1/ask/threads").json()["threads"] == []  # nothing was created
    assert client.get("/api/v1/recipes").status_code == 200  # recipes need no LLM


def test_ask_requires_auth(client):
    assert client.post("/api/v1/ask", json={"question": "x"}, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/v1/ask/threads", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/v1/recipes", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/api/v1/meetings/not_aaaaaaaaaaaaaa/follow-up", headers={"Authorization": "Bearer nope"}).status_code == 401


# --- streaming, end to end ---


def test_a_streamed_answer_ends_with_resolved_citations_and_is_stored_in_a_thread(make_client):
    client, fake = ask_client(make_client, "The budget was approved [Budget sync, 1:05] and capped at ten thousand [Budget sync, 2:10].")
    mid = seed_meeting(
        client, [("Ann", 0, 1000, "Welcome."), ("Bob", 65_000, 66_000, "The budget is approved."), ("Ann", 130_000, 131_000, "Capped at ten thousand.")],
        "Budget sync",
    )
    r = ask(client, question="What happened with the budget?", meeting_id=mid)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = events(r)
    kinds = [k for k, _ in evs]
    assert kinds[-1] == "done" and kinds.count("done") == 1 and kinds.count("delta") > 3 and "error" not in kinds
    streamed = "".join(d["text"] for k, d in evs if k == "delta")
    assert streamed == "The budget was approved [Budget sync, 1:05] and capped at ten thousand [Budget sync, 2:10]."
    done = evs[-1][1]
    assert done["citations"] == [
        {"meeting_id": mid, "title": "Budget sync", "start_ms": 65_000},
        {"meeting_id": mid, "title": "Budget sync", "start_ms": 130_000},
    ]
    assert fake.requests[0]["stream"] is True

    thread = client.get(f"/api/v1/ask/threads/{done['thread_id']}").json()
    assert thread["meeting_id"] == mid and thread["title"] == "What happened with the budget?"
    user, assistant = thread["messages"]
    assert user["role"] == "user" and user["content"] == "What happened with the budget?"
    assert assistant["role"] == "assistant" and assistant["content"] == streamed and assistant["id"] == done["message_id"]
    assert assistant["citations"] == done["citations"]
    assert [t["id"] for t in client.get("/api/v1/ask/threads", params={"meeting_id": mid}).json()["threads"]] == [thread["id"]]


def test_a_followup_in_the_same_thread_sends_the_history(make_client):
    client, fake = ask_client(make_client, "First answer.")
    mid = seed_meeting(client, [("Ann", 0, 1000, "We talked about pricing.")], "Pricing")
    first = events(ask(client, question="What did we talk about?", meeting_id=mid))[-1][1]
    fake.reply = "Second answer."
    second = events(ask(client, question="And anything else?", thread_id=first["thread_id"]))[-1][1]  # the meeting comes from the thread
    assert second["thread_id"] == first["thread_id"]
    roles = [(m["role"], m["content"]) for m in fake.requests[1]["messages"][1:-1]]
    assert roles == [("user", "What did we talk about?"), ("assistant", "First answer.")]
    assert "We talked about pricing." in FakeLlm.user_of(fake.requests[1])  # the context is rebuilt each turn
    thread = client.get(f"/api/v1/ask/threads/{first['thread_id']}").json()
    assert [m["role"] for m in thread["messages"]] == ["user", "assistant", "user", "assistant"]

    other = seed_meeting(client, [("Ann", 0, 1000, "x")], "Other")
    mismatch = ask(client, question="q", meeting_id=other, thread_id=first["thread_id"])
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == "thread_mismatch"
    assert ask(client, question="q", thread_id="ask_aaaaaaaaaaaaaa").status_code == 404
    assert ask(client, question="q", meeting_id="not_aaaaaaaaaaaaaa").status_code == 404
    assert ask(client, question="   ").status_code == 400


def test_threads_list_get_and_delete(make_client):
    client, _ = ask_client(make_client, "A.")
    m1 = seed_meeting(client, [("Ann", 0, 1000, "hello")], "One")
    t1 = events(ask(client, question="first?", meeting_id=m1))[-1][1]["thread_id"]
    t2 = events(ask(client, question="library question"))[-1][1]["thread_id"]
    listing = client.get("/api/v1/ask/threads").json()
    assert [t["id"] for t in listing["threads"]] == [t2, t1] and listing["threads"][0]["meeting_id"] is None  # newest first
    assert [t["id"] for t in client.get("/api/v1/ask/threads", params={"meeting_id": m1}).json()["threads"]] == [t1]
    page = client.get("/api/v1/ask/threads", params={"limit": 1}).json()
    assert [t["id"] for t in page["threads"]] == [t2] and page["next_cursor"]
    assert [t["id"] for t in client.get("/api/v1/ask/threads", params={"limit": 1, "cursor": page["next_cursor"]}).json()["threads"]] == [t1]
    assert client.get("/api/v1/ask/threads", params={"meeting_id": "not_aaaaaaaaaaaaaa"}).status_code == 404

    assert client.delete(f"/api/v1/ask/threads/{t1}").status_code == 204
    assert client.get(f"/api/v1/ask/threads/{t1}").status_code == 404
    assert client.delete(f"/api/v1/ask/threads/{t1}").status_code == 404
    assert state_of(client).db.scalar("SELECT COUNT(*) FROM ask_messages WHERE thread_id=?", (t1,)) == 0
    assert state_of(client).db.scalar("SELECT COUNT(*) FROM ask_messages WHERE thread_id=?", (t2,)) == 2


def test_a_failing_llm_gives_an_error_event_and_leaves_no_question_behind(make_client):
    client, fake = ask_client(make_client)
    fake.status = 503
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    r = ask(client, question="Will this fail?", meeting_id=mid)
    assert r.status_code == 200
    (kind, data), = events(r)
    assert kind == "error" and data["code"] == "llm_failed" and "503" in data["message"]
    assert client.get("/api/v1/ask/threads").json()["threads"] == []  # the new thread went with it

    fake.status = 200
    thread = events(ask(client, question="Works now?", meeting_id=mid))[-1][1]["thread_id"]
    fake.status = 503
    again = events(ask(client, question="And now?", thread_id=thread))
    assert again[0][0] == "error"
    kept = client.get(f"/api/v1/ask/threads/{thread}").json()["messages"]
    assert [m["content"] for m in kept] == ["Works now?", "Nothing found."]  # the failed question is not stored


def test_the_answer_is_empty_is_an_error(make_client):
    client, _ = ask_client(make_client, "")
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    (kind, data), = events(ask(client, question="Anything?", meeting_id=mid))
    assert kind == "error" and data["code"] == "llm_failed"


# --- retrieval ---


def test_a_long_transcript_is_cut_to_the_budget_and_keeps_the_passage_that_answers(make_client):
    def reply(body):
        context = FakeLlm.user_of(body)
        m = re.search(r"\[(\d+:\d{2})\] \w+: " + re.escape(ANSWER_LINE), context)
        return f"It is on March 14 [Platform weekly, {m.group(1)}]." if m else "I could not find it."

    client, fake = ask_client(make_client, reply)
    mid = long_meeting(client)
    state = state_of(client)
    assert sum(len(f"[0:00] Ann: {s['text']}") + 1 for s in state.meetings.segments(mid)) > BUDGET * 1.5

    evs = events(ask(client, question="When is the migration cutover scheduled?", meeting_id=mid))
    done = evs[-1][1]
    assert "".join(d["text"] for k, d in evs if k == "delta").startswith("It is on March 14")  # the model saw the answer
    context = context_of(fake)
    transcript = context.split("## Transcript", 1)[1]
    assert len(transcript) <= BUDGET and ANSWER_LINE in transcript
    assert "Filler remark number 0 " in transcript and "Filler remark number 419 " in transcript  # start and end are kept
    assert GAP in transcript and "cut to the start, the end" in context
    # the passage comes with two segments of context on each side
    for i in (215, 216, 218, 219):
        assert f"Filler remark number {i} " in transcript
    cited, = done["citations"]
    assert cited["meeting_id"] == mid and cited["start_ms"] == 217 * 5000 and cited["title"] == "Platform weekly"


def test_retrieval_is_deterministic(make_client):
    client, fake = ask_client(make_client)
    mid = long_meeting(client)
    for _ in range(2):
        ask(client, question="When is the migration cutover scheduled?", meeting_id=mid)
    assert context_of(fake, 0) == context_of(fake, 1)


def test_a_transcript_within_the_budget_is_sent_whole(make_client):
    client, fake = ask_client(make_client)
    mid = seed_meeting(client, [("Ann", i * 1000, i * 1000 + 500, f"short line {i}") for i in range(50)], "Small")
    ask(client, question="anything about line 25?", meeting_id=mid)
    context = context_of(fake)
    assert "cut to" not in context and GAP not in context
    assert all(f"short line {i}" in context for i in range(50))


def test_a_question_without_keywords_still_gets_a_spread_of_the_meeting(make_client):
    client, fake = ask_client(make_client)
    mid = long_meeting(client)
    ask(client, question="Catch me up?", meeting_id=mid)  # no content words to search for
    transcript = context_of(fake).split("## Transcript", 1)[1]
    assert len(transcript) <= BUDGET
    numbers = {int(n) for n in re.findall(r"Filler remark number (\d+) ", transcript)}
    assert 0 in numbers and 419 in numbers and any(100 < n < 140 for n in numbers) and any(280 < n < 330 for n in numbers)


def test_pick_passages_respects_the_budget_and_prefers_hits():
    costs = [100] * 500
    chosen = pick_passages(costs, hits=[250, 400], budget=5000, edge=500)
    assert sum(costs[p] for p in chosen) <= 5000 and chosen == sorted(set(chosen))
    assert {0, 4, 495, 499} <= set(chosen) and {248, 249, 250, 251, 252, 398, 399, 400, 401, 402} <= set(chosen)
    tight = pick_passages(costs, hits=[250], budget=700, edge=200)  # 2 + 2 edge lines, then 3 of the hit window fit: window no, line yes
    assert 250 in tight and sum(costs[p] for p in tight) <= 700
    assert pick_passages([], [], 100) == [] and pick_passages([10, 10], [], 100) == [0, 1]
    huge = pick_passages([100, 100000, 100], hits=[1], budget=1000, edge=300)
    assert 1 not in huge  # a line that can never fit is skipped, not an error


def test_notes_highlights_and_tracked_actions_are_in_the_meeting_context(make_client):
    client, fake = ask_client(make_client)
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")], "Kickoff")
    client.patch(f"/api/v1/meetings/{mid}", json={"user_notes_md": "my scribbles", "attendees": ["Ann", {"name": "Bob", "email": "b@x.com"}]})
    client.put(f"/api/v1/meetings/{mid}/notes", json={"source": "agent", "markdown": "## Summary\nA kickoff.\n## Action items\n- [ ] **Ann**: write it"})
    client.post(f"/api/v1/meetings/{mid}/highlights", json={"at_ms": 61_000, "text": "Key risk raised"})
    ask(client, question="summary?", meeting_id=mid)
    context = context_of(fake)
    assert context.startswith("# Meeting: Kickoff (") and "Attendees: Ann, Bob" in context
    for needle in ("## Notes\n## Summary\nA kickoff.", "## The user's own notes\nmy scribbles", "- [1:01] Key risk raised", "write it"):
        assert needle in context
    system = FakeLlm.system_of(fake.requests[0])
    assert "Never invent facts" in system and "[Meeting title, m:ss]" in system and "Today is 20" in system


def test_a_live_meeting_can_be_asked_about(make_client):
    client, fake = ask_client(make_client)
    mid = client.post("/api/v1/meetings", json={"title": "Running now"}).json()["id"]
    state_of(client).meetings.add_segment(mid, track_id="t", speaker="Ann", start_ms=0, end_ms=900, text="we are live and talking", words=None)
    assert client.get(f"/api/v1/meetings/{mid}").json()["status"] == "scheduled"
    r = ask(client, question="what is being said?", meeting_id=mid)
    assert events(r)[-1][0] == "done" and "we are live and talking" in context_of(fake)
    empty = client.post("/api/v1/meetings", json={"title": "Silent"}).json()["id"]
    ask(client, question="anything?", meeting_id=empty)
    assert "(no transcript yet)" in context_of(fake)


def test_library_questions_search_all_meetings_with_context_and_notes(make_client):
    def reply(body):
        context = FakeLlm.user_of(body)
        m = re.search(r"\[(\d+:\d{2})\] Dee: (The vendor contract renews in June\.)", context)
        return f"It renews in June [Vendor review, {m.group(1)}]. Also [Imaginary meeting, 9:99] and [Imaginary meeting, 1:00]." if m else "no"

    client, fake = ask_client(make_client, reply)
    rows = [("Ann", i * 1000, i * 1000 + 800, f"unrelated chatter {i}") for i in range(20)]
    rows[10] = ("Dee", 10_000, 10_800, "The vendor contract renews in June.")
    target = seed_meeting(client, rows, "Vendor review")
    client.put(f"/api/v1/meetings/{target}/notes", json={"source": "agent", "markdown": "## Summary\nVendor contract discussed."})
    decoy = seed_meeting(client, [("Ann", 0, 1000, "nothing about that topic")], "Decoy")
    evs = events(ask(client, question="When does the vendor contract renew?"))
    done = evs[-1][1]
    context = context_of(fake)
    assert context.startswith("# Meeting: Vendor review (") and "Vendor contract discussed." in context
    assert "unrelated chatter 8" in context and "unrelated chatter 12" in context  # two segments each side
    assert "unrelated chatter 7" not in context and "unrelated chatter 13" not in context
    assert "Decoy" not in context and len(context) <= BUDGET
    # only meetings that were shown can be cited
    assert done["citations"] == [{"meeting_id": target, "title": "Vendor review", "start_ms": 10_000}]
    assert client.get(f"/api/v1/ask/threads/{done['thread_id']}").json()["meeting_id"] is None
    assert decoy


def test_library_context_stays_inside_the_budget_and_says_when_nothing_matches(make_client):
    client, fake = ask_client(make_client)
    for k in range(6):
        seed_meeting(client, [("Ann", i * 1000, i * 1000 + 800, f"pricing discussion item {i} " + "word " * 40) for i in range(150)], f"Pricing {k}")
    ask(client, question="What did we say about pricing?")
    context = context_of(fake)
    assert len(context) <= BUDGET and context.count("# Meeting: Pricing") >= 2
    ask(client, question="Tell me about zebras and quasars")
    assert "nothing in the meetings matched" in context_of(fake)


# --- citations ---


def test_resolve_citations_only_cites_meetings_in_the_context():
    a, b = ContextMeeting("not_a", "Budget sync"), ContextMeeting("not_b", "Hiring plan")
    text = "x [Budget sync, 1:05] y [hiring plan (2026-12-01), 1:02:03] z [Budget sync, 1:05] [Unknown, 0:10] [Budget, 9:00] [0:30]"
    found = resolve_citations(text, [a, b])
    assert found == [
        {"meeting_id": "not_a", "title": "Budget sync", "start_ms": 65_000},
        {"meeting_id": "not_b", "title": "Hiring plan", "start_ms": 3_723_000},
        {"meeting_id": "not_a", "title": "Budget sync", "start_ms": 540_000},  # "Budget" is a part of exactly one title
    ]
    text = "see [Whatever it was called, 2:00] and [3:05] and [Whatever, 99:99]"
    solo = resolve_citations(text, [a], one_meeting=True)  # a question about one meeting: the title may be loose or missing
    assert [(c["meeting_id"], c["start_ms"]) for c in solo] == [("not_a", 120_000), ("not_a", 185_000)] + [("not_a", 99 * 60_000 + 99_000)][:0]
    assert resolve_citations(text, [a]) == []  # across the library a wrong title cites nothing
    assert resolve_citations("no citations here [1]", [a, b]) == [] and resolve_citations("[x, 1:00]", []) == []


def test_split_email():
    assert split_email("Subject: Next steps\n\nHi all,\nThanks.", "fb") == ("Next steps", "Hi all,\nThanks.")
    assert split_email("**Subject:** Next steps\nHi", "fb") == ("Next steps", "Hi")
    assert split_email("Hi all,\nno subject", "fb") == ("fb", "Hi all,\nno subject")
    assert split_email("Subject: Only", "fb") == ("Only", "Subject: Only")


# --- recipes ---


def test_builtin_recipes_are_read_only_and_listed_first(client):
    recipes = client.get("/api/v1/recipes").json()["recipes"]
    assert [r["name"] for r in recipes] == [
        "Catch me up", "Decisions", "Action items", "Open questions", "Follow-up email", "Coach me", "What changed since last time",
    ]
    assert all(r["builtin"] and r["scope"] == "meeting" and r["id"].startswith("rcp_") and len(r["id"]) == 18 for r in recipes)
    rid = recipes[0]["id"]
    assert rid == builtin_id("catch-me-up")
    assert client.put(f"/api/v1/recipes/{rid}", json={"name": "x", "prompt": "y"}).status_code == 403
    assert client.delete(f"/api/v1/recipes/{rid}").json()["error"]["code"] == "builtin_recipe"


def test_recipe_crud_and_scope_filter(client):
    made = client.post("/api/v1/recipes", json={"name": " Risks ", "prompt": " List the risks. ", "scope": "any"})
    assert made.status_code == 201
    rec = made.json()
    assert (rec["name"], rec["prompt"], rec["scope"], rec["builtin"]) == ("Risks", "List the risks.", "any", False)
    lib = client.post("/api/v1/recipes", json={"name": "Themes", "prompt": "Themes?", "scope": "library"}).json()
    assert client.post("/api/v1/recipes", json={"name": "", "prompt": "x"}).status_code == 422
    assert client.post("/api/v1/recipes", json={"name": "x", "prompt": "y", "scope": "nope"}).status_code == 422
    names = lambda scope: [r["name"] for r in client.get("/api/v1/recipes", params={"scope": scope}).json()["recipes"]]  # noqa: E731
    assert "Risks" in names("meeting") and "Themes" not in names("meeting") and "Catch me up" in names("meeting")
    assert names("library") == ["Risks", "Themes"]
    upd = client.put(f"/api/v1/recipes/{rec['id']}", json={"name": "Risks v2", "prompt": "p", "scope": "meeting"}).json()
    assert upd["name"] == "Risks v2" and upd["scope"] == "meeting"
    assert client.delete(f"/api/v1/recipes/{lib['id']}").status_code == 204
    assert client.delete(f"/api/v1/recipes/{lib['id']}").status_code == 404
    assert client.put("/api/v1/recipes/rcp_aaaaaaaaaaaaaa", json={"name": "x", "prompt": "y"}).status_code == 404


def test_asking_with_a_recipe(make_client):
    client, fake = ask_client(make_client, "Done.")
    mid = seed_meeting(client, [("Ann", 0, 1000, "We decided to ship.")], "Ship it")
    catch_up = builtin_id("catch-me-up")
    done = events(ask(client, recipe_id=catch_up, meeting_id=mid))[-1][1]
    assert "Catch me up on this meeting" in FakeLlm.user_of(fake.requests[0])
    assert client.get(f"/api/v1/ask/threads/{done['thread_id']}").json()["title"] == "Catch me up"
    events(ask(client, recipe_id=catch_up, meeting_id=mid, question="Focus on risks."))
    assert FakeLlm.user_of(fake.requests[1]).rstrip().endswith("Focus on risks.")

    needs = ask(client, recipe_id=catch_up)
    assert needs.status_code == 400 and needs.json()["error"]["code"] == "recipe_scope"
    lib = client.post("/api/v1/recipes", json={"name": "Themes", "prompt": "Which themes recur?", "scope": "library"}).json()
    assert ask(client, recipe_id=lib["id"], meeting_id=mid).json()["error"]["code"] == "recipe_scope"
    assert events(ask(client, recipe_id=lib["id"]))[-1][0] == "done"
    assert ask(client, recipe_id="rcp_aaaaaaaaaaaaaa", meeting_id=mid).status_code == 404


def test_what_changed_since_last_time_shows_the_previous_meeting(make_client):
    client, fake = ask_client(make_client, "Things changed.")
    attendee = [{"name": "Ann Lee", "email": "ann@acme.com"}]
    before = seed_people(client, ["Ann Lee"], attendees=attendee, title="Acme sync", at="2026-11-01T10:00:00Z")
    client.put(f"/api/v1/meetings/{before}/notes", json={"source": "agent", "markdown": "## Summary\nOld position: price is 100."})
    now = seed_people(client, ["Ann Lee"], attendees=attendee, title="Acme sync", at="2026-12-01T10:00:00Z")
    events(ask(client, recipe_id=builtin_id("what-changed"), meeting_id=now))
    context = context_of(fake)
    assert "## Previous meeting: Acme sync (2026-11-01" in context and "Old position: price is 100." in context
    events(ask(client, recipe_id=builtin_id("decisions"), meeting_id=now))
    assert "Previous meeting" not in context_of(fake)  # only that recipe pays for it
    first = seed_people(client, ["Zoe"], title="Alone", at="2026-01-01T10:00:00Z")
    events(ask(client, recipe_id=builtin_id("what-changed"), meeting_id=first))
    assert "(no earlier related meeting found)" in context_of(fake)


# --- follow-up email ---


def test_follow_up_email(make_client):
    client, fake = ask_client(make_client, "Subject: Thanks and next steps\n\nHi all,\n\nThanks for today.\n\n- Ann sends the quote\n")
    mid = seed_meeting(client, [("Ann", 0, 1000, "I will send the quote.")], "Quote call")
    client.put(f"/api/v1/meetings/{mid}/notes", json={"source": "agent", "markdown": "## Action items\n- [ ] **Ann**: send the quote"})
    r = client.post(f"/api/v1/meetings/{mid}/follow-up")
    assert r.status_code == 200
    assert r.json() == {"subject": "Thanks and next steps", "body_markdown": "Hi all,\n\nThanks for today.\n\n- Ann sends the quote"}
    body = fake.requests[0]
    assert "stream" not in body and "follow-up email" in FakeLlm.system_of(body)
    assert "send the quote" in FakeLlm.user_of(body) and "Never invent facts" in FakeLlm.system_of(body)

    fake.reply = "Just a body, no subject."
    assert client.post(f"/api/v1/meetings/{mid}/follow-up").json()["subject"] == "Follow-up: Quote call"
    assert client.post("/api/v1/meetings/not_aaaaaaaaaaaaaa/follow-up").status_code == 404
    empty = client.post("/api/v1/meetings", json={"title": "Empty"}).json()["id"]
    r = client.post(f"/api/v1/meetings/{empty}/follow-up")
    assert r.status_code == 409 and r.json()["error"]["code"] == "empty_transcript"
    fake.status = 500
    assert client.post(f"/api/v1/meetings/{mid}/follow-up").json()["error"]["code"] == "llm_failed"


def test_deleting_the_meeting_removes_its_threads_and_messages(make_client):
    client, _ = ask_client(make_client, "A.")
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    mine = events(ask(client, question="q", meeting_id=mid))[-1][1]["thread_id"]
    library = events(ask(client, question="library q"))[-1][1]["thread_id"]
    client.delete(f"/api/v1/meetings/{mid}")
    state = state_of(client)
    assert [t["id"] for t in client.get("/api/v1/ask/threads").json()["threads"]] == [library]
    assert state.db.scalar("SELECT COUNT(*) FROM ask_messages WHERE thread_id=?", (mine,)) == 0


async def test_a_client_that_leaves_mid_answer_leaves_nothing_behind(make_client):
    from quill_server.features.ask import AskIn

    client, _ = ask_client(make_client, "a long answer " * 30)
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")])
    state = state_of(client)
    service = state.features["ask"]
    turn = service.begin(AskIn(question="Will I stay?", meeting_id=mid))
    answer = service.answer(turn)
    assert (await answer.__anext__()).startswith("event: delta")
    assert state.db.scalar("SELECT COUNT(*) FROM ask_messages") == 1  # the question, while the answer runs
    await answer.aclose()  # what Starlette does when the client disconnects
    assert state.db.scalar("SELECT COUNT(*) FROM ask_messages") == 0
    assert state.db.scalar("SELECT COUNT(*) FROM ask_threads") == 0
