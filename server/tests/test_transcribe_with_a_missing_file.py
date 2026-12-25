"""One missing file of a track must not cost the track's other files.

A track has a file per connection, so a call with one network blip has two.
When one is gone (a power cut, or audio retention stopped half way) a new pass
must read the files that are there and keep the old words of the one that is
not.
"""

from __future__ import annotations

import shutil

from .conftest import TEST_WAV, requires_vad, state_of, wait_status

SECOND_AT = 600_000


@requires_vad
def test_the_files_that_are_left_are_read_and_the_words_of_the_missing_one_stay(make_client):
    client = make_client()
    state = state_of(client)
    mid = client.post("/api/v1/meetings", json={"title": "Call with a blip"}).json()["id"]
    client.post(
        f"/api/v1/meetings/{mid}/audio",
        files=[("file", ("alice.wav", TEST_WAV.read_bytes())), ("speaker", (None, "Alice"))],
    )
    assert wait_status(client, mid, "ready")["status"] == "ready"

    # The same track gets a second file, ten minutes later in the call.
    directory = state.meetings.session_path(state.meetings.require(mid))
    track = state.meetings.tracks(mid)[0]
    first = track["segments"][0]
    shutil.copy(directory / first["file"], directory / "second.wav")
    second = {**first, "file": "second.wav", "start_offset_ms": SECOND_AT, "end_offset_ms": SECOND_AT}
    state.meetings.save_track_segments(mid, track["id"], [first, second], "complete", None)
    assert client.post(f"/api/v1/meetings/{mid}/retranscribe").status_code == 202
    assert wait_status(client, mid, "ready")["status"] == "ready"

    def lines() -> tuple[list[tuple], list[tuple]]:
        """(times of the first file's lines, times and text of the second's). The test engine numbers
        every chunk it reads, so the text of a line that was read again is new."""
        rows = state.meetings.segments(mid)
        early = [(s["start_ms"], s["end_ms"]) for s in rows if s["start_ms"] < SECOND_AT]
        return early, [(s["start_ms"], s["end_ms"], s["text"]) for s in rows if s["start_ms"] >= SECOND_AT]

    early, late = lines()
    assert early and late

    # The second file is lost, and the live transcript of the first has a hole.
    (directory / "second.wav").unlink()
    state.db.execute("DELETE FROM segments WHERE meeting_id=? AND start_ms<?", (mid, SECOND_AT))
    assert client.post(f"/api/v1/meetings/{mid}/retranscribe").status_code == 202
    assert wait_status(client, mid, "ready")["status"] == "ready"

    after_early, after_late = lines()
    assert after_early == early, "the file that is still there is read again, once"
    assert after_late == late, "the words of the missing file stay as they were"
