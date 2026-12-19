"""People: built from attendees and named speakers, merged, edited, and found by agents."""

from __future__ import annotations

import pytest

from quill_server.features.people import company_from_email, is_placeholder, name_from_email
from quill_server.mcp_server import tool_errors

from .conftest import state_of


def seed(client, speakers, attendees=(), title="Sync", at="2026-12-01T10:00:00Z"):
    """A ready meeting whose segments are spoken by ``speakers`` and whose invite lists ``attendees``."""
    s = state_of(client)

    async def create() -> str:
        row = s.meetings.create(title, "api", attendees=list(attendees), started_at=at)
        s.meetings.replace_segments(
            row["id"],
            [{"track_id": "", "speaker": sp, "start_ms": i * 1000, "end_ms": i * 1000 + 800, "text": f"line {i}"} for i, sp in enumerate(speakers)],
        )
        s.meetings.complete(row["id"], engine="fake", model="m")
        return row["id"]

    return client.portal.call(create)


def people(client, **params):
    return client.get("/api/v1/people", params=params).json()["people"]


def by_name(client):
    return {p["name"]: p for p in people(client)}


def test_placeholders_never_become_people(client):
    seed(client, ["Me", "Them", "Speaker 1", "speaker 12", "SPEAKER 3", "Unknown", "Dana"], attendees=["Me", "Them"])
    assert [p["name"] for p in people(client)] == ["Dana"]
    for name in ("Me", "them", "Speaker 7", "speaker7", "You", "", "  "):
        assert is_placeholder(name)
    assert not is_placeholder("Speaker Ann") and not is_placeholder("Meghan")
    assert is_placeholder("Quill Notetaker", bot_name="quill notetaker")


def test_the_notetaker_bot_is_not_a_person(make_client):
    client = make_client(bot_name="Quill Bot")
    seed(client, ["Quill Bot", "Ann"])
    assert [p["name"] for p in people(client)] == ["Ann"]


def test_same_email_is_one_person_whatever_the_name(client):
    seed(client, ["Ann"], attendees=[{"name": "Ann Lee", "email": "Ann@Acme.com"}], at="2026-12-01T10:00:00Z")
    seed(client, ["Bob"], attendees=[{"name": "A. Lee", "email": "ann@acme.com"}], at="2026-12-02T10:00:00Z")
    found = [p for p in people(client) if p["email"] == "ann@acme.com"]
    assert len(found) == 1 and found[0]["name"] == "Ann Lee" and found[0]["meetings"] == 2


def test_same_name_in_any_case_is_one_person_and_gains_an_email(client):
    seed(client, ["Carla Diaz"], at="2026-12-01T10:00:00Z")
    seed(client, ["carla diaz"], attendees=[{"name": "CARLA DIAZ", "email": "carla@globex.io"}], at="2026-12-02T10:00:00Z")
    found = [p for p in people(client) if p["name"].casefold() == "carla diaz"]
    assert len(found) == 1 and found[0]["meetings"] == 2
    assert found[0]["email"] == "carla@globex.io" and found[0]["company"] == "Globex"


def test_the_same_name_with_two_different_emails_is_two_people(client):
    seed(client, [], attendees=[{"name": "Sam Roe", "email": "sam@one.com"}])
    seed(client, [], attendees=[{"name": "Sam Roe", "email": "sam@two.com"}])
    assert sorted(p["email"] for p in people(client)) == ["sam@one.com", "sam@two.com"]


def test_a_first_name_on_the_audio_is_the_invitee_with_that_first_name(client):
    seed(client, ["Ann", "Bob"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}])
    assert sorted(by_name(client)) == ["Ann Lee", "Bob"]  # not "Ann" as well


def test_a_person_without_a_name_gets_one_from_the_email(client):
    seed(client, [], attendees=["jo.van-der_berg@acme.co.uk"])
    person, = people(client)
    assert person["name"] == "Jo Van Der Berg" and person["company"] == "Acme"


@pytest.mark.parametrize(
    "email, company",
    [
        ("ann@acme.com", "Acme"), ("ann@mail.acme.io", "Acme"), ("ann@acme.co.uk", "Acme"),
        ("ann@gmail.com", None), ("ann@yahoo.co.uk", None), ("ann@outlook.de", None), ("ann@proton.me", None),
        ("ann@localhost", None), ("not an email", None), (None, None), ("", None),
    ],
)
def test_company_comes_from_the_domain_unless_it_is_free_mail(email, company):
    assert company_from_email(email) == company


def test_name_from_email():
    assert name_from_email("ann_lee+work@x.com") == "Ann Lee"


def test_list_search_counts_last_met_and_paging(client):
    a = seed(client, ["Zed Zoe"], attendees=[{"name": "Amy Ng", "email": "amy@acme.com"}], at="2026-11-01T10:00:00Z")
    b = seed(client, ["Amy Ng"], at="2026-12-05T10:00:00Z")
    got = by_name(client)
    assert got["Amy Ng"]["meetings"] == 2 and got["Amy Ng"]["last_met"] == "2026-12-05T10:00:00Z"
    assert got["Zed Zoe"]["meetings"] == 1
    assert [p["name"] for p in people(client)] == ["Amy Ng", "Zed Zoe"]  # most recently met first
    assert [p["name"] for p in people(client, q="ACME")] == ["Amy Ng"]  # name, email or company, any case
    assert [p["name"] for p in people(client, q="zed")] == ["Zed Zoe"] and people(client, q="nobody") == []
    first = client.get("/api/v1/people", params={"limit": 1}).json()
    assert len(first["people"]) == 1 and first["next_cursor"]
    rest = client.get("/api/v1/people", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert rest["people"][0]["name"] == "Zed Zoe" and rest["next_cursor"] is None
    assert client.get("/api/v1/people", params={"cursor": "zzz"}).status_code == 400
    assert client.get("/api/v1/people", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert a and b


def test_person_page_has_meetings_newest_first_and_open_actions(client):
    old = seed(client, ["Amy Ng"], attendees=[{"name": "Amy Ng", "email": "amy@acme.com"}], title="Old", at="2026-10-01T10:00:00Z")
    new = seed(client, ["Amy Ng"], title="New", at="2026-12-01T10:00:00Z")
    client.put(
        f"/api/v1/meetings/{new}/notes",
        json={"source": "agent", "markdown": (
            "## Action items\n- [ ] **Amy Ng**: full name\n- [ ] **amy@acme.com**: by email\n- [ ] **Amy**: by first name\n"
            "- [x] **Amy Ng**: already done\n- [ ] **Bob**: someone else's\n"
        )},
    )
    pid = by_name(client)["Amy Ng"]["id"]
    page = client.get(f"/api/v1/people/{pid}").json()
    assert [m["id"] for m in page["meetings"]] == [new, old] and page["meetings"][0]["title"] == "New"
    assert {a["text"] for a in page["actions"]} == {"full name", "by email", "by first name"}  # open ones, theirs
    assert page["last_met"] == "2026-12-01T10:00:00Z" and page["email"] == "amy@acme.com"
    assert client.get("/api/v1/people/per_aaaaaaaaaaaaaa").status_code == 404


def test_a_first_name_shared_by_two_people_is_not_an_owner_alias(client):
    seed(client, [], attendees=[{"name": "Amy Ng", "email": "a@x.com"}, {"name": "Amy Park", "email": "p@y.com"}])
    meeting = seed(client, [], title="M")
    client.put(f"/api/v1/meetings/{meeting}/notes", json={"source": "agent", "markdown": "## Action items\n- [ ] **Amy**: which one?\n- [ ] **Amy Ng**: this one\n"})
    pid = by_name(client)["Amy Ng"]["id"]
    assert [a["text"] for a in client.get(f"/api/v1/people/{pid}").json()["actions"]] == ["this one"]


def test_patch_validates_and_remembers_the_old_name(client):
    seed(client, ["Ann"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}])
    other = seed(client, [], attendees=[{"name": "Bob", "email": "bob@acme.com"}])
    ann, bob = by_name(client)["Ann Lee"], by_name(client)["Bob"]
    done = client.patch(f"/api/v1/people/{ann['id']}", json={"name": "Anne Lee", "company": "Acme Inc", "notes": "Prefers calls"}).json()
    assert (done["name"], done["company"], done["notes"]) == ("Anne Lee", "Acme Inc", "Prefers calls")
    assert client.patch(f"/api/v1/people/{ann['id']}", json={"name": "  "}).status_code == 400
    assert client.patch(f"/api/v1/people/{ann['id']}", json={"email": "nope"}).status_code == 422
    clash = client.patch(f"/api/v1/people/{ann['id']}", json={"email": "BOB@acme.com"})
    assert clash.status_code == 409 and clash.json()["error"]["code"] == "duplicate_person"
    assert client.patch(f"/api/v1/people/{bob['id']}", json={"email": None, "company": None}).json()["email"] is None
    assert client.patch("/api/v1/people/per_aaaaaaaaaaaaaa", json={"name": "x"}).status_code == 404

    seed(client, ["Ann Lee"])  # the old name shows up again: still her
    assert sorted(by_name(client)) == ["Anne Lee", "Bob"] and by_name(client)["Anne Lee"]["meetings"] == 2
    assert other


def test_merge_moves_meetings_and_action_ownership_and_remembers_the_duplicate(client):
    m1 = seed(client, ["Ann Lee"], attendees=[{"name": "Ann Lee", "email": "ann@acme.com"}], title="One", at="2026-11-01T10:00:00Z")
    m2 = seed(client, ["Annie"], title="Two", at="2026-12-01T10:00:00Z")
    client.patch(f"/api/v1/people/{by_name(client)['Annie']['id']}", json={"notes": "Called Annie by her team", "company": "Acme"})
    client.put(f"/api/v1/meetings/{m2}/notes", json={"source": "agent", "markdown": "## Action items\n- [ ] **Annie**: send deck\n- [ ] **Bob**: other\n"})
    keep, dup = by_name(client)["Ann Lee"], by_name(client)["Annie"]

    merged = client.post(f"/api/v1/people/{dup['id']}/merge", json={"into": keep["id"]})
    assert merged.status_code == 200
    page = merged.json()
    assert page["id"] == keep["id"] and {m["id"] for m in page["meetings"]} == {m1, m2}
    assert page["notes"] == "Called Annie by her team" and page["email"] == "ann@acme.com" and page["company"] == "Acme"
    owners = {a["text"]: a["owner"] for a in client.get("/api/v1/actions").json()["actions"]}
    assert owners == {"send deck": "Ann Lee", "other": "Bob"}  # ownership moved; Bob untouched
    assert [a["text"] for a in page["actions"]] == ["send deck"]
    assert client.get(f"/api/v1/people/{dup['id']}").status_code == 404

    seed(client, ["Annie"], title="Three")  # the merged duplicate does not come back
    assert "Annie" not in by_name(client) and by_name(client)["Ann Lee"]["meetings"] == 3


def test_merge_errors(client):
    seed(client, ["Ann", "Bob"])
    a, b = by_name(client)["Ann"], by_name(client)["Bob"]
    assert client.post(f"/api/v1/people/{a['id']}/merge", json={"into": a["id"]}).status_code == 400
    assert client.post(f"/api/v1/people/{a['id']}/merge", json={"into": "per_aaaaaaaaaaaaaa"}).status_code == 404
    assert client.post("/api/v1/people/per_aaaaaaaaaaaaaa/merge", json={"into": b["id"]}).status_code == 404
    assert client.post(f"/api/v1/people/{a['id']}/merge", json={}).status_code == 422


def test_deleting_a_meeting_unlinks_it_but_keeps_the_person(client):
    mid = seed(client, ["Ann"])
    state = state_of(client)
    assert state.db.scalar("SELECT COUNT(*) FROM meeting_people") == 1
    client.delete(f"/api/v1/meetings/{mid}")
    assert state.db.scalar("SELECT COUNT(*) FROM meeting_people") == 0
    assert [p["name"] for p in people(client)] == ["Ann"] and people(client)[0]["meetings"] == 0


def test_mcp_find_person(client):
    tool = tool_errors(dict(state_of(client).mcp_tools)["find_person"])
    for i in range(7):
        seed(client, ["Amy Ng"], attendees=[{"name": "Amy Ng", "email": "amy@acme.com"}], title=f"Meeting {i}", at=f"2026-12-0{i + 1}T10:00:00Z")
    seed(client, ["Amy Park"], at="2026-12-09T10:00:00Z")
    last = client.get("/api/v1/meetings", params={"q": "Meeting 6"}).json()["meetings"][0]["id"]
    client.put(f"/api/v1/meetings/{last}/notes", json={"source": "agent", "markdown": "## Action items\n- [ ] **Amy Ng**: ship it (due 2026-12-24) [0:03]\n"})
    out = tool("amy ng")
    lines = out.splitlines()
    assert lines[0].startswith("Amy Ng | amy@acme.com | Acme")
    meetings = lines[lines.index("last meetings:") + 1 : lines.index("open action items:")]
    assert len(meetings) == 5 and meetings[0].split(" | ")[2] == "Meeting 6"  # the last five, newest first
    assert any("ship it" in ln and "2026-12-24" in ln and "@0:03" in ln for ln in lines)
    both = tool("amy")  # two matches: the most recently met first, the other named below
    assert both.startswith("Amy Park") and "also matches: Amy Ng" in both
    assert tool("amy@acme.com").startswith("Amy Ng")
    assert tool("zzzz nobody") == "no matching person"
    assert tool("  ") == "no matching person"


def test_an_upload_file_name_is_not_a_person_until_the_speaker_is_renamed(client):
    s = state_of(client)

    async def create() -> str:
        row = s.meetings.create("Call", "api", started_at="2026-12-02T10:00:00Z")
        # What the upload route stores for a file sent without a speaker name.
        s.meetings.add_uploaded_track(row["id"], "u1", "budget-call", "u1-budget-call.wav", label="budget-call.wav")
        s.meetings.add_uploaded_track(row["id"], "u2", "Priya", "u2-voice-memo.m4a")  # a speaker name was given
        s.meetings.replace_segments(
            row["id"],
            [
                {"track_id": "u1", "speaker": "budget-call", "start_ms": 0, "end_ms": 800, "text": "hello"},
                {"track_id": "u2", "speaker": "Priya", "start_ms": 1000, "end_ms": 1800, "text": "hi"},
            ],
        )
        s.meetings.complete(row["id"], engine="fake", model="m")
        return row["id"]

    mid = client.portal.call(create)
    assert [p["name"] for p in people(client)] == ["Priya"]

    client.portal.call(lambda: _rename(s, mid))
    assert sorted(p["name"] for p in people(client)) == ["Dana", "Priya"]


async def _rename(state, meeting_id: str) -> None:
    state.meetings.rename_speakers(meeting_id, {"budget-call": "Dana"})
    state.features["people"].index_meeting(meeting_id)
