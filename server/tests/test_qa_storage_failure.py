"""A full disk in the middle of a call must not leave the meeting stuck until a restart.

When the audio file and the database cannot be written, the recorder's socket
ends with the error. The code that tidies up after a socket raised too, so the
"nobody is connected" timer was never set and the meeting stayed `live` with no
client. A stop attempted while the disk was full marked the meeting as stopping
without starting the work, so later stops did nothing; and a piece of speech
that could not be stored left the finishing step waiting for ever
(`processing`). Each of these lasted until the server was restarted.

The disk is imitated by making the two kinds of write fail with the errors a
full disk gives: ENOSPC for the audio file, "database or disk is full" for SQLite.
"""

from __future__ import annotations

import contextlib
import errno
import sqlite3
import time

import pytest

from quill_server import live as live_mod
from quill_server.storage import WavWriter

from .conftest import API_KEY, frames, requires_vad, speech_pcm, state_of, wait_status
from .test_live import new_meeting


@pytest.fixture
def disk(client, monkeypatch):
    """`disk["full"] = True` makes audio and database writes fail as on a full disk."""
    flag = {"full": False}
    db = state_of(client).db
    real_write, real_execute = WavWriter.write, db.execute

    def write(self, pcm):
        if flag["full"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(self, pcm)

    def execute(sql, params=()):
        if flag["full"] and sql.lstrip().split(None, 1)[0].upper() in ("INSERT", "UPDATE", "DELETE"):
            raise sqlite3.OperationalError("database or disk is full")
        return real_execute(sql, params)

    monkeypatch.setattr(WavWriter, "write", write)
    monkeypatch.setattr(db, "execute", execute)
    return flag


def record_until_the_disk_fills(client, disk, mid) -> None:
    chunks = list(frames(speech_pcm(), "a", 100))
    with contextlib.suppress(Exception):  # the socket ends with the storage error
        with client.websocket_connect(f"/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
            ws.receive_json()
            ws.send_json({"type": "track", "track_id": "a", "kind": "participant", "speaker": "Ann", "sample_rate": 16000})
            for f in chunks[:-5]:
                ws.send_bytes(f)
            ws.send_json({"type": "ping"})
            while ws.receive_json().get("type") != "pong":
                pass
            disk["full"] = True
            for f in chunks[-5:]:
                ws.send_bytes(f)
            ws.send_json({"type": "ping"})
            for _ in range(100):
                ws.receive_json()
    assert client.get(f"/api/v1/meetings/{mid}").json()["status"] == "live"


def ann_was_heard(client, mid) -> bool:
    return any(s["speaker"] == "Ann" for s in client.get(f"/api/v1/meetings/{mid}/transcript").json()["segments"])


@requires_vad
def test_stop_works_again_once_there_is_space(client, disk):
    mid = new_meeting(client)
    record_until_the_disk_fills(client, disk, mid)
    time.sleep(0.5)  # the recognizer answers; the segment cannot be stored
    with contextlib.suppress(Exception):  # the bot's own stop, right after it lost its socket
        client.post(f"/api/v1/meetings/{mid}/stop")

    disk["full"] = False  # the owner frees space, and presses Stop
    assert client.post(f"/api/v1/meetings/{mid}/stop").status_code == 202
    assert wait_status(client, mid, "ready", timeout=30)["status"] == "ready"
    assert ann_was_heard(client, mid)  # what was said before the disk filled was saved, and is in the transcript


@requires_vad
def test_meeting_ends_by_itself_once_there_is_space(client, disk, monkeypatch):
    monkeypatch.setattr(live_mod, "DISCONNECT_GRACE_S", 0.4)
    mid = new_meeting(client)
    record_until_the_disk_fills(client, disk, mid)
    time.sleep(1.5)  # the "nobody is connected" timer runs out while the disk is still full

    disk["full"] = False
    assert wait_status(client, mid, "ready", timeout=30)["status"] == "ready"
    assert ann_was_heard(client, mid)
