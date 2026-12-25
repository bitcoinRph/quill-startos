"""A recorder that reconnects before the server has noticed its old socket is dead.

The browser recorder (web/js/recorder.js) reconnects about a second after its
socket closes and registers the same track ids again. Behind a proxy, or after
a network change, the server still holds the old socket until its keepalive
times out (tens of seconds). When the old socket then goes away it must not take
the track the new socket is feeding with it.
"""

from __future__ import annotations

import soundfile as sf

from .conftest import API_KEY, frames, requires_vad, speech_pcm, state_of, wait_for
from .test_live import new_meeting, read_until

MIC = {"type": "track", "track_id": "mic", "kind": "mic", "speaker": "me", "label": "Ann", "sample_rate": 16000}


@requires_vad
def test_old_socket_closing_after_a_reconnect_does_not_end_the_track(client):
    mid = new_meeting(client)
    url = f"/api/v1/meetings/{mid}/live?token={API_KEY}"
    pcm = speech_pcm()
    chunks = list(frames(pcm, "mic", 100))
    assert len(chunks) > 30
    session = lambda: state_of(client).hub.sessions[mid]  # noqa: E731

    old = client.websocket_connect(url)
    old.__enter__()
    old.receive_json()
    old.send_json(MIC)
    for f in chunks[:10]:
        old.send_bytes(f)
    assert wait_for(lambda: session().active["mic"].wav.frames == 10 * 1600, 10)

    with client.websocket_connect(url) as new:  # the recorder's reconnect: same track id, same meeting
        new.receive_json()
        new.send_json(MIC)
        for f in chunks[10:20]:
            new.send_bytes(f)
        assert wait_for(lambda: session().active["mic"].wav.frames == 20 * 1600, 10)

        old.__exit__(None, None, None)  # only now does the server learn the first socket is gone
        assert wait_for(lambda: len(session().connections) == 1, 10)

        for f in chunks[20:]:
            new.send_bytes(f)
        new.send_json({"type": "stop"})
        msgs = read_until(new, lambda m: m.get("type") == "status" and m["status"] == "ready")

    assert [m for m in msgs if m.get("type") == "error"] == []
    tracks = client.get(f"/api/v1/meetings/{mid}?include=tracks").json()["tracks"]
    row = state_of(client).meetings.require(mid)
    directory = state_of(client).meetings.session_path(row)
    stored = sum(len(sf.read(directory / s["file"], dtype="int16")[0]) for t in tracks for s in t["segments"])
    assert stored == len(pcm) // 2  # every sample the recorder sent is on disk
