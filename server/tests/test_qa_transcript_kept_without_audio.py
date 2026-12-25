"""A transcript whose audio is gone must survive a new transcription pass.

With audio retention on, old meetings keep their transcript and lose their
audio. When such a meeting was transcribed again (audio added to it through
the API, or "Re-transcribe audio" while only some of its files are left), the
pass skipped the missing files and then replaced the whole transcript with
what it had read: the words of the missing files, which nothing can make
again, were deleted.
"""

from __future__ import annotations

from quill_server import housekeeping

from .conftest import TEST_WAV, requires_vad, state_of, wait_status

OLD = "2026-01-05T10:00:00Z"


def words_by(client, mid: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in client.get(f"/api/v1/meetings/{mid}/transcript").json()["segments"]:
        out.setdefault(s["speaker"], []).append(s["text"])
    return out


@requires_vad
def test_adding_audio_keeps_the_words_of_audio_removed_by_retention(make_client):
    client = make_client(audio_retention_days=30)
    state = state_of(client)
    clip = TEST_WAV.read_bytes()
    mid = client.post("/api/v1/meetings", json={"title": "Old call"}).json()["id"]
    client.post(f"/api/v1/meetings/{mid}/audio", files=[("file", ("alice.wav", clip)), ("speaker", (None, "Alice"))])
    assert wait_status(client, mid, "ready")["status"] == "ready"
    before = words_by(client, mid)
    assert before["Alice"]

    state.db.execute("UPDATE meetings SET ended_at=? WHERE id=?", (OLD, mid))  # the meeting is months old
    assert housekeeping.delete_old_audio(state.config, state.meetings) == 1  # retention removes its audio
    assert client.get(f"/api/v1/meetings/{mid}/audio/u1").status_code == 404

    r = client.post(f"/api/v1/meetings/{mid}/audio", files=[("file", ("bob.wav", clip)), ("speaker", (None, "Bob"))])
    assert r.status_code == 202
    done = wait_status(client, mid, "ready")
    assert done["status"] == "ready"

    after = words_by(client, mid)
    assert after.get("Bob"), "the new audio was transcribed"
    assert after.get("Alice") == before["Alice"], "the words of the audio that retention removed are gone"
    assert done["duration_ms"] >= max(
        s["end_ms"] for s in client.get(f"/api/v1/meetings/{mid}/transcript").json()["segments"]
    )
