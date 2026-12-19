"""The feature plugin system: tables, settings, hooks, routers and MCP tools without core edits."""

from __future__ import annotations

import textwrap

import pytest

from quill_server import features

from .conftest import seed_meeting, state_of

FEATURE = '''
from fastapi import APIRouter, Depends
from quill_server.api.deps import get_state, require_auth

router = APIRouter(prefix="/api/v1/demo", dependencies=[Depends(require_auth)])
calls = []


@router.get("")
def demo(state=Depends(get_state)):
    return {"greeting": state.settings.get("demo.greeting"), "rows": state.db.scalar("SELECT COUNT(*) FROM demo")}


def shout(text, meeting_id):
    return text.upper()


async def on_ready(meeting_id):
    calls.append(("ready", meeting_id))


def demo_tool(word: str) -> str:
    """Echo a word."""
    return f"demo:{word}"


def setup(state):
    state.db.apply("demo_001", "CREATE TABLE demo (id INTEGER PRIMARY KEY);")
    state.settings.define("demo.greeting", "hello", lambda v: str(v)[:20] if v else (_ for _ in ()).throw(ValueError("empty")))
    state.hooks.add_filter("segment.text", shout)
    state.hooks.on("segment.added", lambda mid, seg: calls.append(("segment", seg["text"])))
    state.hooks.on("transcript.ready", on_ready)
    state.mcp_tools.append(("demo_tool", demo_tool))
    state.features["demo"] = calls
'''


@pytest.fixture
def plugin_dir(tmp_path, monkeypatch):
    d = tmp_path / "plugins"
    d.mkdir()
    (d / "a_demo.py").write_text(textwrap.dedent(FEATURE))
    (d / "b_broken.py").write_text("raise RuntimeError('boom')\n")
    monkeypatch.setattr(features, "__path__", [*features.__path__, str(d)])
    yield d
    import sys

    for name in ("quill_server.features.a_demo", "quill_server.features.b_broken"):
        sys.modules.pop(name, None)


def test_a_feature_adds_tables_settings_routes_hooks_and_tools(plugin_dir, make_client):
    client = make_client()
    state = state_of(client)
    assert "demo" in state.features  # loaded
    assert not any(m.__name__.endswith("b_broken") for m in state.feature_modules)  # a broken one is skipped

    assert client.get("/api/v1/demo").json() == {"greeting": "hello", "rows": 0}
    assert client.get("/api/v1/demo", headers={"Authorization": "Bearer nope"}).status_code == 401

    # Settings: only declared keys, validated.
    assert client.put("/api/v1/settings/demo.greeting", json={"value": "hi there"}).json()["value"] == "hi there"
    assert client.get("/api/v1/settings").json()["settings"]["demo.greeting"] == "hi there"
    assert client.put("/api/v1/settings/demo.greeting", json={"value": ""}).status_code == 422
    assert client.put("/api/v1/settings/nope", json={"value": 1}).status_code == 404

    # Filter and events.
    mid = client.post("/api/v1/meetings", json={"title": "Hooked"}).json()["id"]
    seg = state.meetings.add_segment(mid, track_id="t", speaker="Ann", start_ms=0, end_ms=900, text="hello", words=None)
    assert seg["text"] == "HELLO"
    assert ("segment", "HELLO") in state.features["demo"]

    # MCP tool is registered.
    assert ("demo_tool" in [name for name, _ in state.mcp_tools])


def test_async_hook_runs_on_the_app_loop(plugin_dir, make_client):
    client = make_client()
    mid = seed_meeting(client, [("Ann", 0, 900, "hi")])  # complete() emits transcript.ready
    state = state_of(client)
    client.portal.call(state.hooks.drain)
    assert ("ready", mid) in state.features["demo"]


def test_named_migration_runs_once(tmp_path):
    from quill_server.db import Database

    db = Database(tmp_path / "q.db")
    assert db.apply("x_001", "CREATE TABLE x (id INTEGER);") is True
    assert db.apply("x_001", "CREATE TABLE x (id INTEGER);") is False  # would fail if it ran again
    db.close()
    again = Database(tmp_path / "q.db")
    assert again.apply("x_001", "CREATE TABLE x (id INTEGER);") is False
    again.close()
