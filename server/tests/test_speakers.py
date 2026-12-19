"""Voice identification (docs/quill-0.2.md 3.2) with a stand-in embedder: no model needed.

The stand-in turns a pure tone into a vector that points at that tone's frequency, so "voices" are tones:
the same tone is the same speaker, two tones are orthogonal. Real-model behaviour is in test_speakers_real.py.
"""

from __future__ import annotations

import asyncio
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from quill_server.asr import Utterance
from quill_server.audio import Cut
from quill_server.features.speakers import labeling, matching
from quill_server.features.speakers.audio import file_for, read_spans, track_spans
from quill_server.live import Entry, LiveMeeting, LiveTrack

from .conftest import FakeEngine, state_of

RATE = 16000
VOICES = {"A": 300.0, "B": 900.0, "C": 1500.0}


def tone(voice: str, seconds: float = 2.0, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    return (amp * np.sin(2 * np.pi * VOICES[voice] * t)).astype(np.float32)


class ToneEmbedder:
    """A deterministic voice model: energy near each tone's frequency, normalized."""

    def __init__(self) -> None:
        self.calls = 0
        self.threads: set[str] = set()
        self.gate: threading.Event | None = None  # when set, embed() waits for it
        self.delays: list[float] = []
        self.fail = False
        self.is_ready = True

    def ready(self) -> bool:
        return self.is_ready

    def embed(self, samples: np.ndarray) -> np.ndarray:
        self.calls += 1
        self.threads.add(threading.current_thread().name)
        if self.delays:
            time.sleep(self.delays.pop(0))
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise RuntimeError("model exploded")
        spectrum = np.abs(np.fft.rfft(samples))
        freqs = np.fft.rfftfreq(len(samples), 1 / RATE)
        vec = np.array([spectrum[(freqs > f * 0.9) & (freqs < f * 1.1)].sum() for f in VOICES.values()] + [1e-3])
        return matching.normalize(vec)


class ToneDiarizer:
    """Turns of the tone "voices": 100 ms windows named by their loudest tone, joined across short gaps."""

    def __init__(self) -> None:
        self.is_ready = True
        self.calls = 0
        self.fail = False

    def ready(self) -> bool:
        return self.is_ready

    def diarize(self, samples: np.ndarray, threads: int = 1) -> list:
        from quill_server.features.speakers.diarize import Turn

        self.calls += 1
        self.last_threads = threads
        if self.fail:
            raise RuntimeError("diarizer exploded")
        window = RATE // 10
        names = list(VOICES)
        labels: list[int | None] = []
        for i in range(0, len(samples) - window + 1, window):
            chunk = samples[i : i + window]
            if np.abs(chunk).max() < 0.05:
                labels.append(None)
                continue
            spectrum = np.abs(np.fft.rfft(chunk))
            freqs = np.fft.rfftfreq(window, 1 / RATE)
            power = [spectrum[(freqs > f * 0.8) & (freqs < f * 1.2)].sum() for f in VOICES.values()]
            labels.append(int(np.argmax(power)))
        turns: list[Turn] = []
        for n, who in enumerate(labels):
            if who is None:
                continue
            if turns and turns[-1].speaker == who and turns[-1].end_ms == n * 100:
                turns[-1] = Turn(turns[-1].start_ms, (n + 1) * 100, who)
            else:
                turns.append(Turn(n * 100, (n + 1) * 100, who))
        assert names  # the tone names are the speaker numbers: A=0, B=1, C=2
        return turns


@pytest.fixture
def speakers_client(make_client):
    client = make_client()
    service = state_of(client).features["speakers"]
    service.embedder = ToneEmbedder()
    service.diarizer = ToneDiarizer()
    service.diarizer.is_ready = False  # utterance clustering unless a test turns diarization on
    return client, service


def run(client, coro_fn):
    """Run ``coro_fn()`` on the app's event loop, as production code does."""
    async def go():
        result = coro_fn()
        return await result if asyncio.iscoroutine(result) else result

    return client.portal.call(go)


# --- matching and labeling (pure logic) ---


def unit(*xs: float) -> np.ndarray:
    return matching.normalize(np.array(xs, dtype=np.float32))


def test_cosine_and_best_match():
    a, b = unit(1, 0, 0), unit(0, 1, 0)
    assert matching.cosine(a, a) == pytest.approx(1.0)
    assert matching.cosine(a, b) == pytest.approx(0.0)
    assert matching.cosine(a, np.zeros(3, dtype=np.float32)) == 0.0  # no division by zero
    assert matching.best_match(unit(1, 0.1, 0), [("a", a), ("b", b)], 0.5) == ("a", pytest.approx(0.995, abs=0.01))
    assert matching.best_match(unit(1, 1, 0), [("a", a), ("b", b)], 0.9) is None  # not close enough to either
    assert matching.best_match(a, [], 0.5) is None


def test_blob_round_trip_and_profile_mean():
    v = unit(0.2, 0.5, 0.1)
    assert np.allclose(matching.from_blob(matching.to_blob(v)), v)
    mean = matching.mean_embedding([unit(1, 0.1, 0), unit(1, -0.1, 0)])
    assert np.linalg.norm(mean) == pytest.approx(1.0) and mean[1] == pytest.approx(0.0, abs=1e-6)


def test_live_clusters_assign_nearest_centroid_or_open_a_new_speaker():
    clusters = matching.LiveClusters()
    assert [clusters.assign(v, 0.5) for v in (unit(1, 0, 0), unit(0, 1, 0), unit(1, 0.2, 0), unit(0, 1, 0.3), unit(0, 0, 1))] == [0, 1, 0, 1, 2]
    assert len(clusters) == 3
    # The centroid follows its members: a slow drift stays in one cluster.
    drift = matching.LiveClusters()
    steps = [unit(1, 0.0, 0), unit(1, 0.4, 0), unit(1, 0.8, 0), unit(0.6, 1.0, 0)]
    assert [drift.assign(v, 0.5) for v in steps] == [0, 0, 0, 0]


def test_cluster_numbers_speakers_by_first_appearance():
    vectors = [unit(0, 1, 0), unit(1, 0, 0), unit(0, 1, 0.1), unit(1, 0.1, 0), unit(0, 0, 1)]
    assert matching.cluster(vectors) == [0, 1, 0, 1, 2]
    assert matching.cluster([]) == [] and matching.cluster([unit(1, 0, 0)]) == [0]


def test_cluster_places_the_overflow_of_a_very_long_meeting_by_nearest_centroid():
    vectors = [unit(1, 0.05 * (i % 3), 0) if i % 2 == 0 else unit(0, 1, 0.05 * (i % 3)) for i in range(40)]
    labels = matching.cluster(vectors, limit=10)  # only 10 are clustered; the other 30 are placed
    assert labels == [0, 1] * 20


def item(seq: int, kind: str, start_ms: int, vec: np.ndarray) -> labeling.Item:
    return labeling.Item(seq, kind, start_ms, vec)


def test_decide_prefers_stored_voices_then_clusters_the_rest_in_time_order():
    alice = ("vce_1", "Alice", unit(1, 0, 0))
    items = [
        item(1, "system", 0, unit(0, 1, 0)),    # unknown voice, first to speak
        item(2, "system", 5000, unit(1, 0.05, 0)),  # Alice
        item(3, "system", 9000, unit(0, 0, 1)),  # another unknown
        item(4, "system", 12000, unit(0, 1, 0.1)),  # the first unknown again
        item(5, "participant", 15000, unit(1, 0.02, 0)),  # a named track: matched, never renamed
        item(6, "upload", 20000, unit(0, 0, 1)),
    ]  # fmt: skip
    out = labeling.decide(items, [alice], threshold=0.5)
    assert {s: d.label for s, d in out.items()} == {1: "Speaker 1", 2: "Alice", 3: "Speaker 2", 4: "Speaker 1", 5: None, 6: "Speaker 2"}
    assert out[2].voice_id == "vce_1" and out[5].voice_id == "vce_1" and out[1].voice_id is None
    assert out[1].cluster == 1 and out[3].cluster == 2 and out[2].cluster is None


def test_decide_threshold_decides_who_matches():
    voices = [("vce_1", "Alice", unit(1, 0, 0))]
    slightly_off = item(1, "system", 0, unit(1, 1.2, 0))  # cosine 0.64
    assert labeling.decide([slightly_off], voices, 0.5)[1].label == "Alice"
    assert labeling.decide([slightly_off], voices, 0.7)[1].label == "Speaker 1"


# --- reading utterances back out of stored audio ---


def test_read_spans_cuts_utterances_out_of_a_stream(tmp_path):
    pcm = (np.arange(RATE * 20) % 30000).astype(np.int16)  # a ramp: every sample says where it is
    path = tmp_path / "a.wav"
    sf.write(path, pcm, RATE, subtype="PCM_16")
    spans = [(1, RATE * 12, RATE * 15), (2, 0, RATE * 2), (3, RATE * 5, RATE * 5 + 1600), (4, RATE * 19, RATE * 25)]
    got = dict(read_spans(path, spans))
    assert set(got) == {1, 2, 3, 4}
    for key, a, b in spans[:3]:
        assert np.allclose(got[key], pcm[a:b].astype(np.float32) / 32768.0)
    assert len(got[4]) == RATE  # the audio ended inside the span: cut short, not an error


def test_file_for_and_track_spans_follow_the_session_clock(tmp_path):
    files = [
        {"file": "a.wav", "start_offset_ms": 0, "end_offset_ms": 60000},
        {"file": "a-002.wav", "start_offset_ms": 90000, "end_offset_ms": 120000},  # the participant rejoined
    ]
    assert file_for(files, 10000)["file"] == "a.wav" and file_for(files, 95000)["file"] == "a-002.wav"
    assert file_for([], 0) is None
    spans = track_spans(tmp_path, files, [(1, 10000, 12000), (2, 95000, 97000)])
    assert spans[tmp_path / "a.wav"] == [(1, 160000, 192000)]
    assert spans[tmp_path / "a-002.wav"] == [(2, 5000 * 16, 7000 * 16)]  # relative to where that file starts


# --- live ingest with voice labels ---


class Harness:
    """Drives a LiveMeeting's result pipeline without audio: cuts in, stored segments and events out."""

    def __init__(self, client, kind: str, speaker: str = "Them") -> None:
        state = state_of(client)
        self.state = state
        self.mid = state.meetings.create("L", "browser")["id"]  # the HTTP client cannot be used from the loop thread
        self.meeting = LiveMeeting(state.hub, self.mid)
        self.track = LiveTrack("t1", kind, speaker, None, None, None, "t1.wav", None, None)  # type: ignore[arg-type]
        self.track.offset_ms = 0
        self.meeting.active["t1"] = self.track
        self.sub = state.bus.subscribe(self.mid)
        self.at = 0

    def push(self, samples: np.ndarray, text: str = "words") -> Entry:
        ms = len(samples) * 1000 // RATE
        cut = Cut(self.at * RATE // 1000, samples)
        entry = Entry(self.track, cut)
        self.at += ms + 500
        self.meeting._order.append(entry)
        self.meeting.pending_ms += ms
        self.meeting.idle.clear()
        from concurrent.futures import Future

        fut: Future = Future()
        fut.set_result([Utterance(0, ms, text, [])])
        self.meeting._on_result(entry, fut)
        return entry

    async def settle(self) -> list[dict]:
        await asyncio.wait_for(self.meeting.idle.wait(), 10)
        events = []
        while not self.sub.queue.empty():
            events.append(self.sub.queue.get_nowait())
        return [e["segment"] for e in events if e["type"] == "segment"]


def test_a_mixed_voice_track_is_labelled_per_utterance_in_order(speakers_client):
    client, service = speakers_client
    service.embedder.delays = [0.3]  # the first utterance's embedding is slow: later ones must still wait their turn

    async def body():
        h = Harness(client, "system")
        for voice in "ABAC":
            h.push(tone(voice))
        segs = await h.settle()
        return h, segs

    h, segs = run(client, body)
    assert [s["speaker"] for s in segs] == ["Speaker 1", "Speaker 2", "Speaker 1", "Speaker 3"]
    assert [s["seq"] for s in segs] == [1, 2, 3, 4]
    stored = state_of(client).meetings.segments(h.mid, with_words=False)
    assert [s["speaker"] for s in stored] == ["Speaker 1", "Speaker 2", "Speaker 1", "Speaker 3"]
    rows = service.store.segment_voices(h.mid)
    assert {seq: r.cluster for seq, r in rows.items()} == {1: 1, 2: 2, 3: 1, 4: 3}
    assert rows[1].label == "Speaker 1" and rows[1].start_ms == 0 and rows[1].end_ms == 2000
    assert matching.cosine(rows[1].vector, rows[3].vector) > 0.99  # the same voice, stored as a vector
    assert all(name.startswith("quill-voice") for name in service.embedder.threads)  # never the loop or the recognizer


def test_a_named_track_keeps_its_name_and_its_segment_does_not_wait_for_the_embedding(speakers_client):
    client, service = speakers_client
    service.embedder.gate = threading.Event()

    async def body():
        h = Harness(client, "participant", speaker="Alice")
        h.push(tone("A"))
        await asyncio.sleep(0.2)  # the embedding is blocked, yet the segment is stored and published
        stored_early = state_of(client).meetings.segments(h.mid, with_words=False)
        assert not h.meeting.idle.is_set()  # finalization would still wait for the voice data
        service.embedder.gate.set()
        segs = await h.settle()
        return h, stored_early, segs

    h, early, segs = run(client, body)
    assert [s["speaker"] for s in early] == ["Alice"] and [s["speaker"] for s in segs] == ["Alice"]
    (row,) = service.store.segment_voices(h.mid).values()
    assert row.cluster is None and row.label is None and row.voice_id is None  # voice data kept for enrolling


def test_short_utterances_get_no_embedding_and_keep_the_track_name(speakers_client):
    client, service = speakers_client

    async def body():
        h = Harness(client, "system")
        h.push(tone("A", 0.9))
        h.push(tone("A", 1.0))
        return h, await h.settle()

    h, segs = run(client, body)
    assert [s["speaker"] for s in segs] == ["Them", "Speaker 1"]
    assert service.embedder.calls == 1 and list(service.store.segment_voices(h.mid)) == [2]


def test_a_broken_embedder_costs_labels_never_the_transcript(speakers_client):
    client, service = speakers_client
    service.embedder.fail = True

    async def body():
        h = Harness(client, "system")
        h.push(tone("A"))
        h.push(tone("B"))
        return h, await h.settle()

    h, segs = run(client, body)
    assert [s["speaker"] for s in segs] == ["Them", "Them"] and [s["text"] for s in segs] == ["words", "words"]
    assert service.store.segment_voices(h.mid) == {}


def test_voice_identification_off_or_model_missing_changes_nothing(speakers_client):
    client, service = speakers_client
    state_of(client).settings.set("speakers.enabled", False)
    service.refresh_settings()

    async def body():
        h = Harness(client, "system")
        h.push(tone("A"))
        return await h.settle()

    assert [s["speaker"] for s in run(client, body)] == ["Them"] and service.embedder.calls == 0
    state_of(client).settings.set("speakers.enabled", True)
    service.refresh_settings()
    service.embedder.is_ready = False  # the model has not arrived
    assert [s["speaker"] for s in run(client, body)] == ["Them"] and service.embedder.calls == 0


def test_a_stored_voice_names_its_utterances_live(speakers_client):
    client, service = speakers_client
    service.store.insert_voice("vce_alice000000001", "Alice", service.embedder.embed(tone("A")), 3)
    service._changed()
    service.embedder.calls = 0

    async def body():
        h = Harness(client, "upload")
        for voice in "BAB":
            h.push(tone(voice))
        return h, await h.settle()

    h, segs = run(client, body)
    assert [s["speaker"] for s in segs] == ["Speaker 1", "Alice", "Speaker 1"]  # Alice does not take a cluster number
    rows = service.store.segment_voices(h.mid)
    assert rows[2].voice_id == "vce_alice000000001" and rows[1].voice_id is None


# --- finished meetings: identify, enroll, voices API ---


def audio_meeting(client, plan: list[tuple[str, float]], kind: str = "upload", status_ready: bool = True) -> str:
    """A meeting with one track whose audio is the planned tones (voice, seconds), and matching segments."""
    return audio_meeting_from(client, [tone(voice, seconds) for voice, seconds in plan], kind, status_ready)


def audio_meeting_from(client, clips: list[np.ndarray], kind: str = "upload", status_ready: bool = True) -> str:
    """One track made of the given utterances, 0.5 s apart, with one stored segment per utterance."""
    state = state_of(client)
    pieces: list[np.ndarray] = []
    spans: list[tuple[int, int]] = []
    at = 0
    for clip in clips:
        pieces.append(np.zeros(RATE // 2, dtype=np.float32))
        at += 500
        pieces.append(clip)
        ms = len(clip) * 1000 // RATE
        spans.append((at, at + ms))
        at += ms

    async def make() -> str:
        row = state.meetings.create("Audio", "upload")
        directory = state.meetings.session_path(row)
        sf.write(directory / "u1-in.wav", np.concatenate(pieces), RATE, subtype="PCM_16")
        state.meetings.add_uploaded_track(row["id"], "u1", "Interview", "u1-in.wav", kind=kind)
        state.meetings.save_track_segments(
            row["id"], "u1",
            [{"file": "u1-in.wav", "start_offset_ms": 0, "end_offset_ms": at, "frames_written": at * 16}], "complete", at,
        )  # fmt: skip
        state.meetings.replace_segments(
            row["id"],
            [{"track_id": "u1", "speaker": "Interview", "start_ms": a, "end_ms": b, "text": f"line {i}"} for i, (a, b) in enumerate(spans)],
        )
        if status_ready:
            state.meetings.complete(row["id"], engine="fake", model="fake-1")  # fires transcript.ready
        return row["id"]

    mid = run(client, make)
    run(client, state.hooks.drain)
    return mid


def speakers_of(client, mid: str) -> list[str]:
    return [s["speaker"] for s in state_of(client).meetings.segments(mid, with_words=False)]


def test_a_finished_upload_is_labelled_from_its_stored_audio(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 3.0), ("A", 1.5), ("C", 2.5)])
    assert speakers_of(client, mid) == ["Speaker 1", "Speaker 2", "Speaker 1", "Speaker 3"]
    assert service.embedder.threads == {"quill-voice-batch_0"}  # not the live thread
    view = client.get(f"/api/v1/meetings/{mid}").json()
    assert view["speakers"] == ["Speaker 1", "Speaker 2", "Speaker 3"]
    assert view["speaker_stats"] == [
        {"speaker": "Speaker 1", "talk_ms": 3500, "segments": 2, "voice_id": None},
        {"speaker": "Speaker 2", "talk_ms": 3000, "segments": 1, "voice_id": None},
        {"speaker": "Speaker 3", "talk_ms": 2500, "segments": 1, "voice_id": None},
    ]  # fmt: skip
    # The session files carry the new names too.
    row = state_of(client).meetings.require(mid)
    md = (state_of(client).meetings.session_path(row) / "transcript.md").read_text()
    assert "Speaker 2" in md and "Interview" not in md


def test_a_participant_track_in_a_finished_meeting_is_never_renamed(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0)], kind="participant")
    assert speakers_of(client, mid) == ["Interview", "Interview"]
    assert len(service.store.segment_voices(mid)) == 2  # but their voices are on record, for enrolling


def test_speaker_stats_without_voice_features_is_just_talk_time(make_client):
    client = make_client()
    state = state_of(client)
    mid = client.post("/api/v1/meetings", json={"title": "S"}).json()["id"]
    state.meetings.replace_segments(mid, [
        {"track_id": "", "speaker": "Ann", "start_ms": 0, "end_ms": 1000, "text": "a"},
        {"track_id": "", "speaker": "Bob", "start_ms": 1000, "end_ms": 4000, "text": "b"},
        {"track_id": "", "speaker": "Ann", "start_ms": 4000, "end_ms": 4500, "text": "c"},
    ])  # fmt: skip
    stats = client.get(f"/api/v1/meetings/{mid}").json()["speaker_stats"]
    assert stats == [
        {"speaker": "Ann", "talk_ms": 1500, "segments": 2, "voice_id": None},
        {"speaker": "Bob", "talk_ms": 3000, "segments": 1, "voice_id": None},
    ]  # fmt: skip
    assert client.get(f"/api/v1/meetings/{client.post('/api/v1/meetings', json={}).json()['id']}").json()["speaker_stats"] == []


def test_identify_leaves_names_the_user_typed(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0), ("A", 2.0)])
    assert client.patch(f"/api/v1/meetings/{mid}", json={"speakers": {"Speaker 1": "Alice"}}).json()["speakers"] == ["Alice", "Speaker 2"]
    again = client.post(f"/api/v1/meetings/{mid}/speakers/identify")
    assert again.status_code == 200 and again.json()["speakers"] == ["Alice", "Speaker 2"]
    assert speakers_of(client, mid) == ["Alice", "Speaker 2", "Alice"]
    assert service.embedder.calls == 3  # the vectors were kept: nothing was decoded twice


def test_enrolling_remembers_a_voice_only_on_request_and_it_names_later_meetings(speakers_client):
    client, service = speakers_client
    first = audio_meeting(client, [("A", 2.0), ("B", 2.0), ("A", 2.0)])
    assert client.get("/api/v1/voices").json()["voices"] == []  # nothing is enrolled automatically

    made = client.post("/api/v1/voices", json={"name": "Alice", "meeting_id": first, "speaker": "Speaker 1"})
    assert made.status_code == 201
    voice = made.json()
    assert set(voice) == {"id", "name", "samples", "created_at", "updated_at"}
    assert voice["id"].startswith("vce_") and voice["name"] == "Alice" and voice["samples"] == 2
    assert client.get("/api/v1/voices").json()["voices"] == [voice]
    stats = client.get(f"/api/v1/meetings/{first}").json()["speaker_stats"]
    assert [s["voice_id"] for s in stats] == [voice["id"], None]  # Speaker 1 is now known as that voice

    second = audio_meeting(client, [("B", 2.0), ("A", 2.0), ("C", 2.0)])
    assert speakers_of(client, second) == ["Speaker 1", "Alice", "Speaker 2"]  # automatic identification found her
    assert client.get(f"/api/v1/meetings/{second}").json()["speaker_stats"][1]["voice_id"] == voice["id"]

    # A voice remembered again under the same name adds to it instead of making a second one.
    more = client.post("/api/v1/voices", json={"name": "alice", "meeting_id": second, "speaker": "Speaker 2"})
    assert more.status_code == 200 and more.json()["id"] == voice["id"] and more.json()["samples"] == 3
    again = client.post("/api/v1/voices", json={"name": "Alice", "meeting_id": second, "speaker": "Speaker 2"})
    assert again.json()["samples"] == 3  # the same utterances are not counted twice
    assert len(client.get("/api/v1/voices").json()["voices"]) == 1


def test_enroll_errors(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0)], kind="participant")
    nobody = client.post("/api/v1/voices", json={"name": "X", "meeting_id": mid, "speaker": "Nobody"})
    assert nobody.status_code == 409 and nobody.json()["error"]["code"] == "no_voice_data"
    assert client.post("/api/v1/voices", json={"name": "X", "meeting_id": "not_aaaaaaaaaaaaaa", "speaker": "a"}).status_code == 404
    assert client.post("/api/v1/voices", json={"name": " ", "meeting_id": mid, "speaker": "Interview"}).status_code == 422
    assert client.post("/api/v1/voices", json={"name": "x" * 81, "meeting_id": mid, "speaker": "Interview"}).status_code == 422
    assert client.post("/api/v1/voices", json={"name": "X"}).status_code == 422


def test_enrolling_a_meeting_that_has_no_voice_data_yet_computes_it_from_the_audio(speakers_client):
    client, service = speakers_client
    service.embedder.is_ready = False  # the voice model was not there when the meeting finished
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0)])
    assert speakers_of(client, mid) == ["Interview", "Interview"] and service.store.segment_voices(mid) == {}
    service.embedder.is_ready = True
    made = client.post("/api/v1/voices", json={"name": "Alice", "meeting_id": mid, "speaker": "Interview"})
    assert made.status_code == 201 and made.json()["samples"] == 2


def test_patch_and_delete_a_voice(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0)])
    alice = client.post("/api/v1/voices", json={"name": "Alice", "meeting_id": mid, "speaker": "Speaker 1"}).json()
    bob = client.post("/api/v1/voices", json={"name": "Bob", "meeting_id": mid, "speaker": "Speaker 2"}).json()

    renamed = client.patch(f"/api/v1/voices/{alice['id']}", json={"name": "Alice B."})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Alice B."
    assert client.patch(f"/api/v1/voices/{alice['id']}", json={"name": "bob"}).status_code == 409  # taken
    assert client.patch(f"/api/v1/voices/{alice['id']}", json={"name": "Alice B."}).status_code == 200  # itself is fine
    assert client.patch(f"/api/v1/voices/{alice['id']}", json={"name": ""}).status_code == 422
    assert client.patch("/api/v1/voices/vce_aaaaaaaaaaaaaa", json={"name": "x"}).status_code == 404

    stats = client.get(f"/api/v1/meetings/{mid}").json()["speaker_stats"]
    assert [s["voice_id"] for s in stats] == [alice["id"], bob["id"]]
    assert client.delete(f"/api/v1/voices/{alice['id']}").status_code == 204
    assert client.delete(f"/api/v1/voices/{alice['id']}").status_code == 404
    stats = client.get(f"/api/v1/meetings/{mid}").json()["speaker_stats"]
    assert [s["voice_id"] for s in stats] == [None, bob["id"]]  # cleared on the segments, kept for the other voice
    assert [v["name"] for v in client.get("/api/v1/voices").json()["voices"]] == ["Bob"]
    assert state_of(client).db.scalar("SELECT COUNT(*) FROM segment_voices WHERE voice_id=?", (alice["id"],)) == 0


def test_identify_endpoint_matches_again_after_a_voice_is_remembered(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0), ("A", 2.0)])
    other = audio_meeting(client, [("C", 2.0), ("A", 2.0)])
    assert speakers_of(client, other) == ["Speaker 1", "Speaker 2"]
    client.post("/api/v1/voices", json={"name": "Alice", "meeting_id": mid, "speaker": "Speaker 1"})
    assert speakers_of(client, other) == ["Speaker 1", "Speaker 2"]  # nothing changes by itself
    res = client.post(f"/api/v1/meetings/{other}/speakers/identify")
    assert res.status_code == 200 and res.json()["id"] == other and res.json()["speakers"] == ["Speaker 1", "Alice"]
    assert speakers_of(client, other) == ["Speaker 1", "Alice"]


def test_identify_endpoint_errors(speakers_client):
    client, service = speakers_client
    assert client.post("/api/v1/meetings/not_aaaaaaaaaaaaaa/speakers/identify").status_code == 404
    live = client.post("/api/v1/meetings", json={"title": "x"}).json()["id"]
    refused = client.post(f"/api/v1/meetings/{live}/speakers/identify")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "not_ready"
    mid = audio_meeting(client, [("A", 2.0)])
    service.embedder.is_ready = False
    gone = client.post(f"/api/v1/meetings/{mid}/speakers/identify")
    assert gone.status_code == 409 and gone.json()["error"]["code"] == "speakers_unavailable"
    service.embedder.is_ready = True
    client.put("/api/v1/settings/speakers.enabled", json={"value": False})
    service.refresh_settings()
    off = client.post(f"/api/v1/meetings/{mid}/speakers/identify")
    assert off.status_code == 409 and off.json()["error"]["code"] == "speakers_off"
    client.headers.pop("Authorization")
    assert client.post(f"/api/v1/meetings/{mid}/speakers/identify").status_code == 401


def test_a_redone_transcript_does_not_inherit_stale_voice_data(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0)])
    assert len(service.store.segment_voices(mid)) == 2
    # Re-transcription replaces the segments (new times, so the old rows describe other speech).
    state = state_of(client)
    state.meetings.replace_segments(
        mid, [{"track_id": "u1", "speaker": "Interview", "start_ms": 600, "end_ms": 2600, "text": "again"}]
    )
    run(client, lambda: service.identify(mid))
    rows = service.store.segment_voices(mid)
    assert list(rows) == [1] and rows[1].start_ms == 600 and speakers_of(client, mid) == ["Speaker 1"]


def test_imported_meetings_keep_the_names_they_came_with(speakers_client):
    client, service = speakers_client
    state = state_of(client)

    async def make() -> str:
        row = state.meetings.create("Imported", "import")
        state.meetings.replace_segments(row["id"], [{"track_id": "", "speaker": "Zed", "start_ms": 0, "end_ms": 2000, "text": "x"}])
        state.meetings.complete(row["id"], engine="fake", model="m")
        return row["id"]

    mid = run(client, make)
    run(client, state.hooks.drain)
    assert speakers_of(client, mid) == ["Zed"] and service.embedder.calls == 0


def test_settings_are_validated(client):
    ok = client.put("/api/v1/settings/speakers.match_threshold", json={"value": 0.6})
    assert ok.status_code == 200 and ok.json()["value"] == 0.6
    for bad in (0.2, 0.95, "high", True, None):
        assert client.put("/api/v1/settings/speakers.match_threshold", json={"value": bad}).status_code == 422
    assert client.put("/api/v1/settings/speakers.enabled", json={"value": "yes"}).status_code == 422
    defaults = client.get("/api/v1/settings").json()["settings"]
    assert defaults["speakers.enabled"] is True and defaults["speakers.match_threshold"] == 0.6


def test_voices_status_says_why_identification_is_unavailable(speakers_client):
    client, service = speakers_client
    status = client.get("/api/v1/voices").json()["status"]
    assert status["enabled"] is True and status["ready"] is True and status["match_threshold"] == 0.5
    service.embedder.is_ready = False
    status = client.get("/api/v1/voices").json()["status"]
    assert status["ready"] is False and status["model"]["state"] in ("ready", "missing", "waiting", "downloading", "error", "off")


def test_the_threshold_setting_changes_matching(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0)])
    client.post("/api/v1/voices", json={"name": "Alice", "meeting_id": mid, "speaker": "Speaker 1"})
    # A voice only 0.64 similar to Alice's (a mix of tones A and B).
    mixed = tone("A", 2.0) + 0.75 * tone("B", 2.0)
    vec = service.embedder.embed(mixed)
    assert 0.5 < matching.cosine(vec, service.voice_list()[0].vector) < 0.9
    low = service.assign("m", "upload", vec)
    assert low.label == "Alice"
    client.put("/api/v1/settings/speakers.match_threshold", json={"value": 0.9})
    service.refresh_settings()
    assert service.assign("m", "upload", vec).label == "Speaker 1"


def test_rename_speaker_tool_renames_and_optionally_remembers(speakers_client):
    client, service = speakers_client
    state = state_of(client)
    tool = dict(state.mcp_tools)["rename_speaker"]
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0)])

    text = run(client, lambda: tool(mid, "Speaker 1", "Alice"))
    assert text == "renamed 'Speaker 1' to 'Alice'" and speakers_of(client, mid) == ["Alice", "Speaker 2"]
    assert client.get("/api/v1/voices").json()["voices"] == []  # not remembered unless asked

    text = run(client, lambda: tool(mid, "Speaker 2", "Bob", True))
    assert text.startswith("renamed 'Speaker 2' to 'Bob'; voice remembered") and "(1 samples)" in text
    assert [v["name"] for v in client.get("/api/v1/voices").json()["voices"]] == ["Bob"]
    with pytest.raises(Exception, match="no speaker named 'Nobody'"):
        run(client, lambda: tool(mid, "Nobody", "X"))
    # The tool the MCP server publishes has a short description and the contract's arguments.
    from inspect import signature

    assert list(signature(tool).parameters) == ["meeting_id", "old_name", "new_name", "remember"]
    assert tool.__doc__ and len(tool.__doc__.split(".")) <= 3


def test_deleting_a_meeting_removes_its_voice_data(speakers_client):
    client, service = speakers_client
    mid = audio_meeting(client, [("A", 2.0), ("B", 2.0)])
    assert service.store.segment_voices(mid)
    assert client.delete(f"/api/v1/meetings/{mid}").status_code == 204
    assert state_of(client).db.scalar("SELECT COUNT(*) FROM segment_voices") == 0
