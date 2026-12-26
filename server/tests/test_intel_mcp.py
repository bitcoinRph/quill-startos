"""The intelligence tools over the real MCP HTTP transport: schemas, descriptions and calls."""

from __future__ import annotations

import httpx
import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from .conftest import API_KEY, sign_in

TOOLS = {"list_action_items", "update_action_item", "find_person", "get_brief_context", "add_highlight"}


async def test_the_intelligence_tools_work_over_mcp(live_server):
    base, state = live_server
    with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {API_KEY}"}) as rest:
        mid = rest.post(
            "/api/v1/meetings",
            json={"attendees": [{"name": "Ann Lee", "email": "ann@acme.com"}]},
        ).json()["id"]
        state.meetings.replace_segments(mid, [{"track_id": "", "speaker": "Ann Lee", "start_ms": 5000, "end_ms": 6000, "text": "send the quote"}])
        state.meetings.complete(mid, engine="fake", model="m")

    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {API_KEY}"})
    async with http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert TOOLS <= set(tools)
            for name in TOOLS:
                assert tools[name].description.count(". ") <= 1  # one or two sentences
            assert tools["save_notes"].input_schema["properties"].keys() >= {"meeting_id", "markdown", "title"}
            assert "title" not in tools["save_notes"].input_schema.get("required", [])
            assert tools["add_highlight"].input_schema["required"] == ["meeting_id", "text"]
            assert tools["get_brief_context"].input_schema["properties"]["attendees"]["anyOf"][0]["type"] == "array"

            notes = "## Action items\n- [ ] **Ann Lee**: send the quote (due 2026-12-24) [0:05]\n"
            saved = await client.call_tool("save_notes", {"meeting_id": mid, "markdown": notes, "title": "Acme renewal call"})
            receipt = saved.content[0]
            assert not saved.is_error and isinstance(receipt, TextContent) and 'review in Quill' in receipt.text
            assert state.meetings.require(mid)['title'].startswith('Meeting ')
            before = (await client.call_tool('list_action_items', {})).content[0]
            assert isinstance(before, TextContent) and before.text == 'no action items'
            with httpx.Client(base_url=base) as reviewer:
                sign_in(reviewer)
                path = f'/api/v1/meetings/{mid}/notes/draft'
                draft = reviewer.get(path).json()['draft']
                assert draft['source'] == 'agent' and draft['title'] == 'Acme renewal call'
                assert draft['markdown'] == notes
                assert reviewer.post(path + '/publish', json={'version': draft['version'], 'markdown': notes}).is_success
            assert state.meetings.require(mid)["title"] == "Acme renewal call"

            listed = (await client.call_tool("list_action_items", {})).content[0].text
            assert "send the quote" in listed and "Ann Lee" in listed and "2026-12-24" in listed and "Acme renewal call" in listed
            action_id = listed.split(" | ")[0]
            updated = await client.call_tool("update_action_item", {"action_id": action_id, "done": True})
            assert not updated.is_error and "[x]" in updated.content[0].text
            assert (await client.call_tool("list_action_items", {})).content[0].text == "no action items"
            assert "send the quote" in (await client.call_tool("list_action_items", {"done": True})).content[0].text

            person = (await client.call_tool("find_person", {"query": "ann"})).content[0].text
            assert person.startswith("Ann Lee | ann@acme.com | Acme | id per_") and "Acme renewal call" in person

            ctx = (await client.call_tool("get_brief_context", {"attendees": ["ann@acme.com"]})).content[0].text
            assert ctx.startswith("### Acme renewal call (") and ", with Ann Lee)" in ctx.splitlines()[0]

            marked = await client.call_tool("add_highlight", {"meeting_id": mid, "text": "Pricing agreed", "at_ms": 61000})
            assert marked.content[0].text.endswith("at 1:01") and not marked.is_error
            bad = await client.call_tool("add_highlight", {"meeting_id": "not_aaaaaaaaaaaaaa", "text": "x"})
            assert bad.is_error and "not_found" in bad.content[0].text
            none = await client.call_tool("update_action_item", {"action_id": action_id})
            assert none.is_error and "pass done, owner or due" in none.content[0].text
