"""Action items: parsing the notes format, keeping state across re-parses, the REST routes and the MCP tools."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from quill_server.features.actions import parse_action_items, parse_item
from quill_server.mcp_server import tool_errors

from .conftest import review_draft, seed_meeting, state_of

NOTES = """## Summary
We met.

## Key points and decisions
- Ship on Friday [0:30]
- [ ] not an action item, wrong section

## Action items
- [ ] **Ann**: send the budget (due 2026-12-24) [1:05]
- [x] **Bob Lee**: book the room [12:00]
- [ ] write the release notes
- [ ] **Cy**: call the vendor (due 2026-13-45) [1:02:03]
- [ ] (due 2027-01-02) renew the domain
- plain bullet without a box is ignored

## Open questions
- [ ] still not an action
"""


def tools_of(client) -> dict:
    return {name: tool_errors(fn) for name, fn in state_of(client).mcp_tools}


def test_parse_the_contract_format_with_and_without_every_part():
    items = {i["text"]: i for i in parse_action_items(NOTES)}
    assert list(items) == [
        "send the budget", "book the room", "write the release notes",
        "call the vendor (due 2026-13-45)", "renew the domain",
    ]  # fmt: skip
    a = items["send the budget"]
    assert (a["owner"], a["due"], a["source_ms"], a["done"]) == ("Ann", "2026-12-24", 65_000, False)
    b = items["book the room"]
    assert (b["owner"], b["due"], b["source_ms"], b["done"]) == ("Bob Lee", None, 720_000, True)
    c = items["write the release notes"]
    assert (c["owner"], c["due"], c["source_ms"], c["done"]) == (None, None, None, False)
    d = items["call the vendor (due 2026-13-45)"]  # an impossible date stays in the text, not in `due`
    assert (d["owner"], d["due"], d["source_ms"]) == ("Cy", None, 3_723_000)
    e = items["renew the domain"]
    assert (e["owner"], e["due"]) == (None, "2027-01-02")


@pytest.mark.parametrize(
    "body, expected",
    [
        ("**Ann:** send it", ("Ann", "send it")),  # colon inside the bold
        ("**Ann**: send it", ("Ann", "send it")),
        ("**Important** call Bob", (None, "**Important** call Bob")),  # bold without a colon is not an owner
        ("send it (due: 2026-01-05) [2:03][4:05]", (None, "send it")),
        ("send it [1:02] (due 2026-01-05)", (None, "send it")),  # due after the time
        ("**Ann**:", None),  # nothing left
    ],
)
def test_parse_item_variants(body, expected):
    item = parse_item(body, False)
    if expected is None:
        assert item is None
    else:
        assert (item["owner"], item["text"]) == expected


def test_notes_without_an_action_section_have_no_items():
    assert parse_action_items("## Summary\nNothing to do.\n- [ ] stray box\n") == []
    assert parse_action_items("") == []


def test_section_boundaries_and_heading_styles():
    notes = (
        "# Notes\n### Action Items:\n- [ ] one\n#### Sub heading\n- [ ] two\n### Next\n- [ ] not me\n"
        "**Next steps**\n* [ ] three\n- [X] four\n\n## Other\n- [ ] no\n"
    )
    assert [i["text"] for i in parse_action_items(notes)] == ["one", "two", "three", "four"]
    assert parse_action_items(notes)[-1]["done"] is True


def seeded(client, notes=NOTES):
    mid = seed_meeting(client, [("Ann", 0, 1000, "hello")], "Budget sync")
    client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": notes, "source": "agent"})
    return mid


def listing(client, **params):
    return client.get("/api/v1/actions", params=params).json()["actions"]


def test_notes_ready_fills_the_table_and_items_carry_the_meeting_title(client):
    mid = seeded(client)
    items = listing(client)
    assert [i["text"] for i in items] == [
        "send the budget", "renew the domain", "write the release notes", "call the vendor (due 2026-13-45)", "book the room",
    ]  # open first, by due date, then done
    first = items[0]
    assert first["meeting_title"] == "Budget sync" and first["meeting_id"] == mid and first["origin"] == "notes"
    assert first["owner"] == "Ann" and first["due"] == "2026-12-24" and first["source_ms"] == 65_000 and first["done"] is False
    assert items[-1]["done"] is True


def test_a_new_notes_version_keeps_done_and_user_items_and_drops_what_left_the_notes(client):
    mid = seeded(client)
    by_text = {i["text"]: i for i in listing(client)}
    budget, release = by_text["send the budget"], by_text["write the release notes"]
    client.patch(f"/api/v1/actions/{budget['id']}", json={"done": True})
    mine = client.post("/api/v1/actions", json={"meeting_id": mid, "text": "my own todo", "owner": "Me"}).json()
    assert mine["origin"] == "user"

    revised = (
        "## Action items\n"
        "- [ ] **Ann**: send the budget (due 2026-12-30) [2:00]\n"  # same text, new due, box unchecked again by the model
        "- [ ] a brand new task\n"
        "- [ ] my own todo\n"  # the user already tracks this one
    )
    draft = client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": revised, "source": "llm"}).json()
    assert review_draft(client, mid, draft).is_success
    after = {i["text"]: i for i in listing(client)}
    assert set(after) == {"send the budget", "a brand new task", "my own todo"}
    assert after["send the budget"]["id"] == budget["id"] and after["send the budget"]["done"] is True
    assert after["send the budget"]["due"] == "2026-12-30" and after["send the budget"]["source_ms"] == 120_000
    assert after["my own todo"]["id"] == mine["id"] and after["my own todo"]["origin"] == "user"
    assert release["id"] not in {i["id"] for i in after.values()}

    client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": "## Summary\nno actions now", "source": "agent"})
    assert {i["text"] for i in listing(client)} == {"my own todo"}  # notes items go, user items stay


def test_an_edited_notes_item_becomes_the_users_and_survives(client):
    mid = seeded(client, "## Action items\n- [ ] draft the plan\n")
    item = listing(client)[0]
    edited = client.patch(f"/api/v1/actions/{item['id']}", json={"text": "draft the plan v2"}).json()
    assert edited["origin"] == "user"
    client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": "## Action items\n- [ ] something else\n", "source": "agent"})
    assert {i["text"] for i in listing(client)} == {"draft the plan v2", "something else"}


def test_rest_crud_filters_and_paging(client):
    m1 = seeded(client, "## Action items\n- [ ] **Ann**: one\n- [ ] **Bob**: two\n- [x] **Ann**: three\n")
    m2 = seed_meeting(client, [("Ann", 0, 1000, "x")], "Other")
    made = client.post("/api/v1/actions", json={"text": "  loose   task ", "owner": " Ann ", "due": "2027-02-01"})
    assert made.status_code == 201 and made.json()["text"] == "loose task" and made.json()["owner"] == "Ann"
    assert made.json()["meeting_id"] is None and made.json()["meeting_title"] is None
    for bad in ({"text": ""}, {"text": "x", "due": "tomorrow"}, {"text": "x", "due": "2026-02-30"}):
        assert client.post("/api/v1/actions", json=bad).status_code == 422
    assert client.post("/api/v1/actions", json={"text": "x", "meeting_id": "not_aaaaaaaaaaaaaa"}).status_code == 404

    assert {i["text"] for i in listing(client, owner="ann")} == {"one", "three", "loose task"}  # owner is case-insensitive
    assert {i["text"] for i in listing(client, done="true")} == {"three"}
    assert {i["text"] for i in listing(client, done="false", owner="Ann")} == {"one", "loose task"}
    assert len(listing(client, meeting_id=m1)) == 3 and listing(client, meeting_id=m2) == []

    first = client.get("/api/v1/actions", params={"limit": 2}).json()
    assert len(first["actions"]) == 2 and first["next_cursor"]
    rest = client.get("/api/v1/actions", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert len(rest["actions"]) == 2 and rest["next_cursor"] is None
    assert not {i["id"] for i in first["actions"]} & {i["id"] for i in rest["actions"]}
    assert client.get("/api/v1/actions", params={"cursor": "zzz"}).status_code == 400

    aid = made.json()["id"]
    patched = client.patch(f"/api/v1/actions/{aid}", json={"done": True, "owner": None, "due": None}).json()
    assert patched["done"] is True and patched["owner"] is None and patched["due"] is None
    assert client.patch(f"/api/v1/actions/{aid}", json={"due": "nope"}).status_code == 422
    assert client.patch(f"/api/v1/actions/{aid}", json={"text": "  "}).status_code == 400
    assert client.delete(f"/api/v1/actions/{aid}").status_code == 204
    assert client.delete(f"/api/v1/actions/{aid}").status_code == 404
    assert client.patch("/api/v1/actions/act_aaaaaaaaaaaaaa", json={"done": True}).status_code == 404
    assert client.get("/api/v1/actions", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_deleting_the_meeting_removes_its_items_and_keeps_unattached_ones(client):
    mid = seeded(client)
    client.post("/api/v1/actions", json={"meeting_id": mid, "text": "attached user item"})
    loose = client.post("/api/v1/actions", json={"text": "loose"}).json()
    assert client.delete(f"/api/v1/meetings/{mid}").status_code == 204
    assert [i["id"] for i in listing(client)] == [loose["id"]]


def test_mcp_tools_list_and_update(client):
    mid = seeded(client)
    tools = tools_of(client)
    open_items = tools["list_action_items"]()
    assert "no action items" not in open_items and "book the room" not in open_items  # open items by default
    lines = open_items.splitlines()
    assert lines[0].split(" | ")[1:4] == ["[ ]", "Ann", "2026-12-24"] and f"Budget sync ({mid}) @1:05" in lines[0]
    assert "[x]" in tools["list_action_items"](done=True)
    assert len(tools["list_action_items"](done=None).splitlines()) == 5
    assert tools["list_action_items"](owner="cy").count("\n") == 0 and "Cy" in tools["list_action_items"](owner="cy")
    assert "cursor=" in tools["list_action_items"](limit=2)

    aid = lines[0].split(" | ")[0]
    assert tools["update_action_item"](aid, done=True).startswith("ok ") and "[x]" in tools["update_action_item"](aid, done=True)
    out = tools["update_action_item"](aid, owner="Zed", due="2027-03-03")
    assert "Zed" in out and "2027-03-03" in out
    cleared = tools["update_action_item"](aid, owner="", due="")
    assert "| - | - |" in cleared
    with pytest.raises(ToolError, match="pass done, owner or due"):
        tools["update_action_item"](aid)
    with pytest.raises(ToolError, match="not_found"):
        tools["update_action_item"]("act_aaaaaaaaaaaaaa", done=True)
    with pytest.raises(ToolError, match="due must be a date"):
        tools["update_action_item"](aid, due="soon")
    assert tools["list_action_items"](owner="nobody") == "no action items"
