"""A stopped meeting must stay stopped.

When a meeting is stopped (the Stop button, MCP, `/quill stop`, or the bot
leaving) the sockets of other clients stay open: the recorder tab, the bot
page. If one of them then announces a track (the recorder resumes, somebody
in the call unmutes) the finished meeting went back to `live`, and nothing was
left to end it: it showed `live` until the next server restart.
"""

from __future__ import annotations

from .conftest import API_KEY, frames, requires_vad, speech_pcm, state_of, wait_for, wait_status
from .test_live import new_meeting, read_until

TRACK = {"type": "track", "kind": "participant", "speaker": "Ann", "label": "Ann", "sample_rate": 16000}


@requires_vad
def test_a_track_announced_after_stop_does_not_make_the_meeting_live_again(client):
    mid = new_meeting(client)
    pcm = speech_pcm()
    with client.websocket_connect(f"/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
        ws.receive_json()
        ws.send_json({**TRACK, "track_id": "a"})
        for f in frames(pcm, "a", 100):
            ws.send_bytes(f)
        assert wait_for(lambda: client.get(f"/api/v1/meetings/{mid}").json()["status"] == "live", 10)

        assert client.post(f"/api/v1/meetings/{mid}/stop").status_code == 202  # the Stop button, in another tab
        assert wait_status(client, mid, "ready")["status"] == "ready"
        before = client.get(f"/api/v1/meetings/{mid}?include=tracks").json()

        ws.send_json({**TRACK, "track_id": "b"})  # this socket is still open: somebody unmutes
        for f in list(frames(pcm, "b", 100))[:5]:
            ws.send_bytes(f)
        ws.send_json({"type": "ping"})  # the pong marks the end of what the server said about it
        answers = read_until(ws, lambda m: m.get("type") == "pong")

        after = client.get(f"/api/v1/meetings/{mid}?include=tracks").json()
        assert after["status"] == "ready", "a finished meeting went back to live"
        assert [t["id"] for t in after["tracks"]] == [t["id"] for t in before["tracks"]]
        assert "meeting_closed" in [m.get("code") for m in answers if m.get("type") == "error"]
    assert mid not in state_of(client).hub.sessions
    assert client.get(f"/api/v1/meetings/{mid}").json()["status"] == "ready"
