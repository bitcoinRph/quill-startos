"""Pause in the browser recorder must not move the rest of the meeting earlier in time.

The server places a track's audio by counting the samples it received since
the track opened. The recorder's Pause stopped sending audio but left its
tracks open, so everything said after a pause was timed earlier by the length
of the pause: later transcript times were wrong, a "Mark moment" pointed at
words said minutes later, and speech before and after the pause could be
joined into one line. The bot's pause closes its tracks and opens them again
on resume, and the server then places the new audio by the meeting clock.

The first test shows the server side of this with real audio; the second
drives the recorder script itself in Node.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from .conftest import API_KEY, frames, requires_vad, speech_pcm, wait_status
from .test_live import new_meeting

HERE = Path(__file__).parent
RECORDER = HERE.parent / "web" / "js" / "recorder.js"
NODE = shutil.which("node")
MIC = {"type": "track", "track_id": "mic", "kind": "mic", "speaker": "me", "sample_rate": 16000}
PAUSE_S = 5  # longer than the test clip, so "by the clock" and "by counting samples" give different times


@requires_vad
def test_server_places_audio_after_a_closed_and_reopened_track_by_the_clock(client):
    """What the recorder must do on pause and resume: `track_end`, then `track` again.

    This is the server's side of the contract and passes with or without the recorder fix; with
    the track left open instead, the second clip starts where the first ended (about 3.9 s).
    """
    mid = new_meeting(client)
    pcm = speech_pcm()
    assert len(pcm) // 32 < PAUSE_S * 1000
    with client.websocket_connect(f"/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
        ws.receive_json()
        ws.send_json(MIC)
        for f in frames(pcm, "mic", 100):
            ws.send_bytes(f)
        ws.send_json({"type": "track_end", "track_id": "mic"})  # pause
        time.sleep(PAUSE_S)
        ws.send_json(MIC)  # resume
        for f in frames(pcm, "mic", 100):
            ws.send_bytes(f)
        ws.send_json({"type": "stop"})
    assert wait_status(client, mid, "ready")["status"] == "ready"
    first, second = client.get(f"/api/v1/meetings/{mid}/transcript").json()["segments"]
    assert first["end_ms"] < PAUSE_S * 1000 <= second["start_ms"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_recorder_closes_its_tracks_on_pause_and_opens_them_again_on_resume():
    proc = subprocess.run(
        [NODE, str(HERE / "qa_recorder_pause.mjs"), str(RECORDER)], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    sent = json.loads(proc.stdout.strip().splitlines()[-1])
    assert sent == [
        "track:mic", "track:tab", "audio:mic", "audio:tab",
        "track_end:mic", "track_end:tab",  # pause
        "track:mic", "track:tab",  # resume
        "audio:mic", "audio:tab",
    ]  # fmt: skip
