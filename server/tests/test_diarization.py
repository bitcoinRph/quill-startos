"""Finalizing mixed tracks by speaker turn (docs/quill-0.2.md 3.2): splitting segments, labels, and the fallbacks.

The stand-in diarizer names tones, as the stand-in embedder does in test_speakers.py. The real pipeline is in
test_diarization_real.py.
"""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
import soundfile as sf

from quill_server.features.speakers import service as service_module
from quill_server.features.speakers.diarize import Turn
from quill_server.features.speakers.splitting import Timeline, split_segment

from .conftest import MODELS_DIR, state_of
from .test_speakers import RATE, VOICES, run, speakers_client, speakers_of, tone  # noqa: F401


def words(first_ms: int, n: int, step: int = 1000, label: str = "w") -> list[dict]:
    return [{"w": f"{label}{i}", "s": first_ms + i * step, "e": first_ms + i * step + step - 100} for i in range(n)]


def text_of(ws: list[dict]) -> str:
    return " ".join(w["w"] for w in ws)


@pytest.fixture
def diar_client(speakers_client):
    client, service = speakers_client
    service.diarizer.is_ready = True
    return client, service


# --- words to speakers, without audio ---


def test_timeline_picks_the_covering_turn_or_the_nearest():
    tl = Timeline([Turn(0, 1000, 1), Turn(2000, 3000, 2), Turn(2500, 4000, 3)])
    assert [tl.at(t) for t in (500, 2200, 2700, 3500, 1400, 1700, 9000, -50)] == [1, 2, 3, 3, 1, 2, 3, 1]
    assert Timeline([]).at(10) is None and Timeline([]).dominant(0, 10) is None
    assert tl.dominant(0, 2900) == 1 and tl.dominant(1100, 1900) == 1  # no speech inside: whoever is nearest the middle


def test_a_segment_is_cut_where_the_speaker_changes_and_keeps_every_word():
    ws = words(0, 6)
    tl = Timeline([Turn(0, 3000, 7), Turn(3000, 6000, 9)])
    pieces = split_segment(0, 5900, text_of(ws), ws, tl)
    assert [(p.speaker, p.text) for p in pieces] == [(7, "w0 w1 w2"), (9, "w3 w4 w5")]
    assert [(p.start_ms, p.end_ms) for p in pieces] == [(0, 2900), (3000, 5900)]  # outer edges keep the segment's own
    assert [w for p in pieces for w in p.words] == ws
    assert " ".join(p.text for p in pieces) == text_of(ws)


def test_a_one_word_blip_does_not_make_a_segment():
    ws = words(0, 6, step=500)[:6]
    ws = [{**w, "e": w["s"] + 400} for w in ws]
    tl = Timeline([Turn(0, 900, 1), Turn(900, 1400, 2), Turn(1400, 3000, 1)])  # speaker 2 holds one 400 ms word
    pieces = split_segment(0, 2900, text_of(ws), ws, tl)
    assert len(pieces) == 1 and pieces[0].speaker == 1 and pieces[0].text == text_of(ws)
    long_word = [{"w": "x", "s": 0, "e": 1500}, {"w": "y", "s": 1500, "e": 2000}, {"w": "z", "s": 2000, "e": 3000}]
    tl2 = Timeline([Turn(0, 1500, 1), Turn(1500, 3000, 2)])
    assert [p.speaker for p in split_segment(0, 3000, "x y z", long_word, tl2)] == [1, 2]


def test_segments_that_cannot_be_cut_go_whole_to_the_speaker_with_most_speech():
    tl = Timeline([Turn(0, 1000, 1), Turn(1000, 5000, 2)])
    no_words = split_segment(0, 5000, "some words", None, tl)
    assert [(p.speaker, p.text, p.words) for p in no_words] == [(2, "some words", None)]
    ws = words(0, 4)
    corrected = split_segment(0, 4000, "one correction", ws, tl)  # the vocabulary changed the text: counts differ
    assert len(corrected) == 1 and corrected[0].speaker == 2 and corrected[0].words == ws


# --- meetings ---


def meeting_with(client, parts: list[np.ndarray], segments: list[tuple[int, int, str, list | None]], kind="upload") -> str:
    """One track, the parts joined, and the given segments (start, end, text, words); finalized."""
    state = state_of(client)
    audio = np.concatenate(parts)
    total = len(audio) * 1000 // RATE

    async def make() -> str:
        row = state.meetings.create("D", "upload")
        sf.write(state.meetings.session_path(row) / "u1-in.wav", audio, RATE, subtype="PCM_16")
        state.meetings.add_uploaded_track(row["id"], "u1", "Interview", "u1-in.wav", kind=kind)
        state.meetings.save_track_segments(
            row["id"], "u1", [{"file": "u1-in.wav", "start_offset_ms": 0, "end_offset_ms": total, "frames_written": total * 16}],
            "complete", total,
        )  # fmt: skip
        state.meetings.replace_segments(
            row["id"],
            [{"track_id": "u1", "speaker": "Interview", "start_ms": a, "end_ms": b, "text": t, "words": w} for a, b, t, w in segments],
        )
        state.meetings.complete(row["id"], engine="fake", model="fake-1")
        return row["id"]

    mid = run(client, make)
    run(client, state.hooks.drain)
    return mid


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(RATE * seconds), dtype=np.float32)


def stored(client, mid: str) -> list[dict]:
    return state_of(client).meetings.segments(mid)


def two_voice_meeting(client) -> str:
    """0.5 s silence, A for 3 s, B for 3 s (back to back), 0.5 s silence, A for 2 s. Segment one spans A and B."""
    a, b = words(500, 6), words(7000, 2)
    return meeting_with(
        client,
        [silence(0.5), tone("A", 3), tone("B", 3), silence(0.5), tone("A", 2)],
        [(500, 6500, text_of(a), a), (7000, 9000, text_of(b), b)],
    )


def test_a_segment_over_a_speaker_change_becomes_two_with_the_right_speakers(diar_client):
    client, service = diar_client
    mid = two_voice_meeting(client)
    segs = stored(client, mid)
    assert [(s["seq"], s["speaker"], s["text"], s["start_ms"], s["end_ms"]) for s in segs] == [
        (1, "Speaker 1", "w0 w1 w2", 500, 3400),
        (2, "Speaker 2", "w3 w4 w5", 3500, 6500),
        (3, "Speaker 1", "w0 w1", 7000, 9000),
    ]
    assert [w["w"] for w in segs[0]["words"] + segs[1]["words"]] == [f"w{i}" for i in range(6)]
    assert segs[0]["words"][0]["s"] == 500 and segs[1]["words"][-1]["e"] == 6400  # timings untouched
    assert service.embedder.threads == {"quill-voice-batch_0"} and service.diarizer.calls == 1
    # Search sees the new segments, not the old one.
    found = client.get("/api/v1/meetings", params={"q": "w4"}).json()["meetings"]
    assert [m["id"] for m in found] == [mid]
    fts = state_of(client).db.query("SELECT rowid FROM segments_fts WHERE segments_fts MATCH 'w3'")
    assert len(fts) == 1
    view = client.get(f"/api/v1/meetings/{mid}").json()
    assert [(s["speaker"], s["talk_ms"], s["segments"]) for s in view["speaker_stats"]] == [
        ("Speaker 1", 4900, 2), ("Speaker 2", 3000, 1),
    ]  # fmt: skip
    # The voice data follows the new numbering: enrolling takes the right utterances.
    made = client.post("/api/v1/voices", json={"name": "Bea", "meeting_id": mid, "speaker": "Speaker 2"})
    assert made.status_code == 201 and made.json()["samples"] == 1
    md = (state_of(client).meetings.session_path(state_of(client).meetings.require(mid)) / "transcript.md").read_text()
    assert "Speaker 2" in md and "w3 w4 w5" in md


def test_identify_again_does_not_split_further_or_move_words(diar_client):
    client, service = diar_client
    mid = two_voice_meeting(client)
    before = [(s["seq"], s["speaker"], s["text"]) for s in stored(client, mid)]
    assert client.post(f"/api/v1/meetings/{mid}/speakers/identify").status_code == 200
    assert [(s["seq"], s["speaker"], s["text"]) for s in stored(client, mid)] == before
    assert service.diarizer.calls == 2


def test_a_name_typed_by_a_person_is_neither_replaced_nor_split(diar_client):
    client, service = diar_client
    mid = two_voice_meeting(client)
    client.patch(f"/api/v1/meetings/{mid}", json={"speakers": {"Speaker 2": "Bea"}})
    # A person also merged two segments in their own way: here, retyping the first one's speaker.
    state_of(client).db.execute("UPDATE segments SET speaker='Ann' WHERE meeting_id=? AND seq=1", (mid,))
    client.post(f"/api/v1/meetings/{mid}/speakers/identify")
    assert [(s["seq"], s["speaker"]) for s in stored(client, mid)] == [(1, "Ann"), (2, "Bea"), (3, "Speaker 1")]


def test_a_meeting_whose_track_was_not_split_keeps_its_segment_numbers(diar_client):
    client, service = diar_client
    a, b = words(500, 3), words(4000, 3)
    mid = meeting_with(
        client, [silence(0.5), tone("A", 3), silence(0.5), tone("B", 3)],
        [(500, 3500, text_of(a), a), (4000, 7000, text_of(b), b)],
    )  # fmt: skip
    assert speakers_of(client, mid) == ["Speaker 1", "Speaker 2"]
    assert [s["seq"] for s in stored(client, mid)] == [1, 2]


def test_a_stored_voice_names_a_diarized_speaker(diar_client):
    client, service = diar_client
    first = two_voice_meeting(client)
    client.post("/api/v1/voices", json={"name": "Ann", "meeting_id": first, "speaker": "Speaker 1"})
    a, b = words(500, 3), words(4000, 3)
    other = meeting_with(
        client, [silence(0.5), tone("C", 3), silence(0.5), tone("A", 3)],
        [(500, 3500, text_of(a), a), (4000, 7000, text_of(b), b)],
    )  # fmt: skip
    assert speakers_of(client, other) == ["Speaker 1", "Ann"]


def test_a_failing_or_missing_diarizer_falls_back_to_clustering_utterances(diar_client):
    client, service = diar_client
    service.diarizer.is_ready = True
    service.diarizer.fail = True
    a = words(500, 3)
    b = words(4000, 3)
    parts = [silence(0.5), tone("A", 3), silence(0.5), tone("B", 3)]
    segs = [(500, 3500, text_of(a), a), (4000, 7000, text_of(b), b)]
    assert speakers_of(client, meeting_with(client, parts, segs)) == ["Speaker 1", "Speaker 2"]
    service.diarizer.is_ready = False
    service.diarizer.calls = 0
    assert speakers_of(client, meeting_with(client, parts, segs)) == ["Speaker 1", "Speaker 2"]
    assert service.diarizer.calls == 0


def test_a_track_longer_than_the_cap_is_clustered_by_utterance_instead(diar_client, monkeypatch):
    client, service = diar_client
    monkeypatch.setattr(service_module, "MAX_AUDIO_S", 5.0)
    a = words(500, 3)
    b = words(4000, 3)
    mid = meeting_with(
        client, [silence(0.5), tone("A", 3), silence(0.5), tone("B", 3)],
        [(500, 3500, text_of(a), a), (4000, 7000, text_of(b), b)],
    )  # fmt: skip
    assert service.diarizer.calls == 0 and speakers_of(client, mid) == ["Speaker 1", "Speaker 2"]


def test_participant_tracks_are_never_diarized_and_the_setting_turns_it_all_off(diar_client):
    client, service = diar_client
    a = words(500, 6)
    parts = [silence(0.5), tone("A", 3), tone("B", 3)]
    mid = meeting_with(client, parts, [(500, 6500, text_of(a), a)], kind="participant")
    assert service.diarizer.calls == 0 and speakers_of(client, mid) == ["Interview"] and len(stored(client, mid)) == 1
    service.diarizer.is_ready = True
    client.put("/api/v1/settings/speakers.enabled", json={"value": False})
    service.refresh_settings()
    mid = meeting_with(client, parts, [(500, 6500, text_of(a), a)])
    assert service.diarizer.calls == 0 and speakers_of(client, mid) == ["Interview"]


def test_a_segment_without_word_timings_goes_to_its_main_speaker(diar_client):
    client, service = diar_client
    mid = meeting_with(client, [silence(0.5), tone("A", 1.5), tone("B", 4.5)], [(500, 6500, "no timings here", None)])
    assert [(s["speaker"], s["text"]) for s in stored(client, mid)] == [("Speaker 2", "no timings here")]
    assert stored(client, mid)[0]["words"] is None


def test_the_ui_hears_about_the_new_labels_once(diar_client):
    client, service = diar_client
    state = state_of(client)
    mid_holder: list[str] = []
    events: list[dict] = []
    original = state.bus.publish

    def spy(meeting_id, event):
        events.append(event)
        original(meeting_id, event)

    state.bus.publish = spy  # type: ignore[method-assign]
    mid_holder.append(two_voice_meeting(client))
    assert [e["type"] for e in events if e.get("type") == "speakers"] == ["speakers"]


def test_the_status_reports_the_segmentation_model(speakers_client):
    client, service = speakers_client
    st = client.get("/api/v1/voices").json()["status"]["diarization"]
    assert st["ready"] is False and "state" in st["model"]
    service.diarizer.is_ready = True
    assert client.get("/api/v1/voices").json()["status"]["diarization"]["ready"] is True


# --- housekeeping turns the finished WAV into Opus while identification starts ---


def test_the_audio_is_found_after_it_was_compressed_to_opus(make_client):
    from quill_server import housekeeping

    from .test_speakers import ToneEmbedder

    client = make_client()  # finalization does not compress by itself here: the test starts it
    state = state_of(client)
    service = state.features["speakers"]
    service.embedder = ToneEmbedder()
    service.embedder.is_ready = False  # nothing is identified when the meeting is finalized
    service.diarizer = diarizer = __import__("tests.test_speakers", fromlist=["ToneDiarizer"]).ToneDiarizer()
    a, b = words(500, 3), words(4000, 3)
    mid = meeting_with(
        client, [silence(0.5), tone("A", 3), silence(0.5), tone("B", 3)],
        [(500, 3500, text_of(a), a), (4000, 7000, text_of(b), b)],
    )  # fmt: skip
    assert speakers_of(client, mid) == ["Interview", "Interview"]
    row = state.meetings.require(mid)
    directory = state.meetings.session_path(row)
    stale = {t["id"]: t for t in state.meetings.tracks(mid)}  # what a pass that started a moment earlier holds
    assert stale["u1"]["segments"][0]["file"] == "u1-in.wav"

    run(client, lambda: housekeeping.compress_session(dataclasses.replace(state.config, compress_audio=True), state.meetings, mid))
    assert not (directory / "u1-in.wav").exists() and (directory / "u1-in.ogg").exists()

    service.embedder.is_ready = True
    todo = [s for s in state.meetings.segments(mid, with_words=False)]
    found = service._embed_from_audio(mid, directory, stale, todo)
    assert sorted(found) == [1, 2]  # read from the .ogg although the old row names the .wav
    diarizer.is_ready = True
    diar = service._diarize_tracks(mid, directory, stale)
    assert len(diar.vectors) == 2 and "u1" in diar.timelines

    res = client.post(f"/api/v1/meetings/{mid}/speakers/identify")
    assert res.status_code == 200 and res.json()["identification"] == {"ok": True, "problems": []}
    assert speakers_of(client, mid) == ["Speaker 1", "Speaker 2"]


def test_unreadable_audio_is_reported_to_the_api_and_not_only_the_log(speakers_client):
    client, service = speakers_client
    a = words(500, 3)
    mid = meeting_with(client, [silence(0.5), tone("A", 3)], [(500, 3500, text_of(a), a)])
    state = state_of(client)
    before = speakers_of(client, mid)
    row = state.meetings.require(mid)
    for f in state.meetings.session_path(row).glob("u1-in.*"):
        f.unlink()  # retention, or a disk problem
    state.db.execute("DELETE FROM segment_voices")
    import quill_server.features.speakers.service as svc

    svc._FILE_ATTEMPTS = 1  # no point waiting for a file that is not coming back
    try:
        res = client.post(f"/api/v1/meetings/{mid}/speakers/identify")
    finally:
        svc._FILE_ATTEMPTS = 4
    body = res.json()
    assert res.status_code == 200 and body["identification"]["ok"] is False
    assert any("u1-in.wav" in p and "could not be read" in p for p in body["identification"]["problems"])
    assert client.get("/api/v1/voices").json()["status"]["problems"][mid] == body["identification"]["problems"]
    assert body["speakers"] == before  # nothing was renamed on guesswork


def test_a_missing_voice_model_is_reported_for_the_meeting(speakers_client):
    client, service = speakers_client
    service.embedder.is_ready = False
    a = words(500, 3)
    mid = meeting_with(client, [silence(0.5), tone("A", 3)], [(500, 3500, text_of(a), a)])
    assert service.identification(mid)["ok"] is False
    assert "voice model" in service.identification(mid)["problems"][0]
    assert client.get("/api/v1/voices").json()["status"]["problems"][mid]


def test_a_finished_upload_has_its_file_name_label_replaced_through_the_real_route(make_client):
    from .conftest import TEST_WAV, requires_vad, wait_for, wait_status

    if not (TEST_WAV.is_file() and (MODELS_DIR / "nemo_en_titanet_small.onnx").is_file()):
        pytest.skip("needs the VAD and voice models and the test wav")
    client = make_client(compress_audio=True)  # housekeeping compresses the WAV while identification starts
    mid = client.post("/api/v1/meetings", json={"title": "Upload", "source": "upload"}).json()["id"]
    r = client.post(f"/api/v1/meetings/{mid}/audio", files=[("file", ("interview.wav", TEST_WAV.read_bytes()))])
    assert r.status_code == 202
    assert wait_status(client, mid, "ready")["status"] == "ready"
    assert wait_for(lambda: client.get(f"/api/v1/meetings/{mid}").json()["speakers"] != ["interview"], timeout=30)
    view = client.get(f"/api/v1/meetings/{mid}").json()
    assert view["speakers"] == ["Speaker 1"]
    assert {s["speaker"] for s in client.get(f"/api/v1/meetings/{mid}/transcript").json()["segments"]} == {"Speaker 1"}
    assert client.get("/api/v1/voices").json()["status"]["problems"].get(mid) is None
