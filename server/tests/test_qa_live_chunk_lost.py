"""Words whose live decoding failed must not be missing from a meeting shown as ready.

With remote transcription (OpenWhispr, Ollama or another address: all offered
by the StartOS package) every piece of speech is one request. A request that
fails, because the other service restarts or times out, dropped that piece
from the live transcript. The meeting still ended `ready`, capture
`complete`, although the audio of the missing words was on disk.
"""

from __future__ import annotations

from quill_server.asr import EngineError

from .conftest import API_KEY, FakeEngine, frames, requires_vad, speech_pcm, wait_for, wait_status
from .test_live import new_meeting


class FailsOnce(FakeEngine):
    """A remote engine whose first request fails, as during a restart of that service."""

    def __init__(self) -> None:
        super().__init__()
        self.failures = 0

    def transcribe(self, samples, language=None):
        if not self.failures:
            self.failures += 1
            raise EngineError("remote ASR failed: connection refused")
        return super().transcribe(samples, language)


@requires_vad
def test_speech_whose_live_decoding_failed_is_still_in_the_transcript(make_client):
    engine = FailsOnce()
    client = make_client(engine=engine)
    mid = new_meeting(client)
    pcm = speech_pcm()
    with client.websocket_connect(f"/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
        ws.receive_json()
        for track, name in (("a", "Ann"), ("b", "Bob")):  # the same words, first Ann, then Bob
            ws.send_json({"type": "track", "track_id": track, "kind": "participant", "speaker": name, "sample_rate": 16000})
            for f in frames(pcm, track, 100):
                ws.send_bytes(f)
            ws.send_json({"type": "track_end", "track_id": track})
            if track == "a":
                assert wait_for(lambda: engine.failures == 1, 20)  # Ann's first piece of speech hit the failure
        ws.send_json({"type": "stop"})
    done = wait_status(client, mid, "ready")
    assert done["status"] == "ready"

    segments = client.get(f"/api/v1/meetings/{mid}/transcript").json()["segments"]
    said = {name: [s for s in segments if s["speaker"] == name] for name in ("Ann", "Bob")}
    assert said["Bob"], "the test needs Bob's words to compare with"
    assert len(said["Ann"]) == len(said["Bob"]), "Ann said the same as Bob, but part of it is missing"
    assert sum(s["end_ms"] - s["start_ms"] for s in said["Ann"]) == sum(s["end_ms"] - s["start_ms"] for s in said["Bob"])
