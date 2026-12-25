"""An imported meta.json names its audio files. Those names must stay inside the session folder.

The names are later joined to the session folder to serve audio
(`GET .../audio/{track}`), to transcribe, to compress and, with retention on,
to delete. A name such as `../../store.json` pointed all of that at the
StartOS secrets file beside the database.
"""

from __future__ import annotations

import json

import pytest

from .conftest import state_of

TRANSCRIPT = {"engine": "x", "model": "y", "segments": [{"speaker": "me", "start_ms": 0, "end_ms": 1000, "text": "hi"}]}


def meta_naming(file: str) -> dict:
    return {
        "schema_version": 2, "started": "2026-03-04T10:00:00Z", "ended": "2026-03-04T10:30:00Z",
        "duration_seconds": 1800, "status": "complete",
        "tracks": [{"track_id": "mic", "kind": "mic", "speaker": "me", "segments": [{"file": file, "start_offset_ms": 0}]}],
    }  # fmt: skip


@pytest.mark.parametrize("name", ["../../store.json", "{abs}", "sub/../../../store.json", "..\\..\\store.json"])
def test_import_refuses_audio_names_outside_the_session(client, name):
    state = state_of(client)
    secret = state.config.data_dir / "store.json"  # where StartOS keeps the admin password and the keys
    secret.write_text('{"adminPassword": "hunter2"}')
    name = name.replace("{abs}", str(secret))

    r = client.post("/api/v1/imports/quill", files=[
        ("file", ("meta.json", json.dumps(meta_naming(name)).encode())),
        ("file", ("transcript.json", json.dumps(TRANSCRIPT).encode())),
    ])  # fmt: skip

    if r.status_code == 201:  # the import went through: show what it gives away
        leaked = client.get(f"/api/v1/meetings/{r.json()['id']}/audio/mic")
        assert b"hunter2" not in leaked.content, "the audio route served a file from outside the session folder"
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_session"
    assert client.get("/api/v1/meetings").json()["meetings"] == []  # nothing left behind
    assert secret.read_text() == '{"adminPassword": "hunter2"}'


def test_v1_meta_is_held_to_the_same_rule(client):
    meta = {"started": "2025-12-01T09:00:00Z", "files": {"mic": "../../quill.db"}}
    r = client.post("/api/v1/imports/quill", files=[
        ("file", ("meta.json", json.dumps(meta).encode())),
        ("file", ("transcript.json", json.dumps(TRANSCRIPT).encode())),
    ])  # fmt: skip
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_session"
