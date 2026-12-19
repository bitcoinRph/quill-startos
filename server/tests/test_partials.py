"""Live partial transcript (docs/quill-0.2.md 3.1): worker priorities, the stream, and what is never stored."""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from quill_server.asr import Utterance
from quill_server.asr.worker import LIVE, OFFLINE, PARTIAL, RecognizerWorker
from quill_server.live import LiveMeeting, LiveTrack, Partial
from quill_server.mcp_server import QuillTools

from .conftest import API_KEY, FakeEngine, frames, requires_vad, speech_pcm, state_of, wait_for
from .test_live import new_meeting, read_until

TOKEN = f"?token={API_KEY}"


class PartialEngine(FakeEngine):
    """A local engine, as far as live ingest can tell: it may be asked for partials."""

    supports_partials = True


class GatedEngine(FakeEngine):
    """Blocks inside ``transcribe`` until released, so a test controls what is queued."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.order: list[int] = []

    def transcribe(self, samples, language=None):
        self.order.append(len(samples))
        self.entered.set()
        self.release.wait(5)
        return super().transcribe(samples, language)


def audio(seconds: float) -> np.ndarray:
    return np.zeros(int(16000 * seconds), dtype=np.float32)


# --- the recognizer thread ---


def test_partial_ranks_below_live_and_offline():
    engine = GatedEngine()
    w = RecognizerWorker(engine)
    first = w.submit(audio(1.0), priority=OFFLINE)  # occupies the thread
    w.start()
    assert engine.entered.wait(5)
    # Queued while the thread is busy, and no final waits: partial is accepted.
    partial = w.submit_partial("t", audio(2.0))
    assert partial is not None
    off = w.submit(audio(3.0), priority=OFFLINE)
    live = w.submit(audio(4.0), priority=LIVE)
    engine.release.set()
    for f in (first, partial, off, live):
        f.result(5)
    w.stop()
    assert engine.order == [16000, 64000, 48000, 32000]  # running one, LIVE, OFFLINE, then PARTIAL
    assert PARTIAL > OFFLINE > LIVE


def test_no_partial_is_queued_while_final_work_waits():
    engine = GatedEngine()
    w = RecognizerWorker(engine)
    w.start()
    w.submit(audio(1.0), priority=LIVE)
    assert engine.entered.wait(5)
    waiting = w.submit(audio(1.0), priority=LIVE)  # queued behind the one that runs
    assert w.pending() == 1
    assert w.submit_partial("t", audio(2.0)) is None
    assert w.stats()["partial_skipped"] == 1
    engine.release.set()
    waiting.result(5)
    assert wait_for(lambda: w.pending() == 0)
    again = w.submit_partial("t", audio(2.0))
    assert again is not None and again.result(5)
    w.stop()


def test_a_new_partial_replaces_the_queued_one_for_its_track():
    engine = GatedEngine()
    w = RecognizerWorker(engine)
    w.start()
    w.submit(audio(1.0), priority=OFFLINE)
    assert engine.entered.wait(5)
    old = w.submit_partial("t1", audio(2.0))
    other = w.submit_partial("t2", audio(5.0))
    new = w.submit_partial("t1", audio(3.0))
    assert old is not None and old.cancelled()
    assert other is not None and new is not None
    engine.release.set()
    new.result(5), other.result(5)
    w.stop()
    assert engine.order == [16000, 80000, 48000]  # the replaced 2 s partial never ran


def test_a_partial_that_is_decoding_is_not_replaced():
    engine = GatedEngine()
    w = RecognizerWorker(engine)
    w.start()
    running = w.submit_partial("t", audio(2.0))
    assert engine.entered.wait(5)
    assert w.submit_partial("t", audio(3.0)) is None  # the caller tries again on its next frame
    engine.release.set()
    assert running is not None and running.result(5)
    w.stop()


def test_cancel_partial_drops_the_queued_one_and_partials_never_count_as_queue_depth():
    engine = GatedEngine()
    w = RecognizerWorker(engine)
    w.start()
    w.submit(audio(1.0), priority=OFFLINE)
    assert engine.entered.wait(5)
    fut = w.submit_partial("t", audio(2.0))
    assert w.pending() == 0  # health's queue_depth counts final work only
    w.cancel_partial("t")
    assert fut is not None and fut.cancelled()
    engine.release.set()
    w.stop()
    assert engine.order == [16000]


def test_a_partial_never_waits_for_a_model_that_is_not_ready():
    class Downloading(FakeEngine):
        def ready(self) -> bool:
            return False

    w = RecognizerWorker(Downloading())
    w.start()
    fut = w.submit_partial("t", audio(2.0))
    assert fut is not None and fut.result(5) == []
    w.stop()


def test_worker_reports_the_time_it_spent_per_kind():
    class Busy(FakeEngine):
        def transcribe(self, samples, language=None):
            time.sleep(0.05)
            return super().transcribe(samples, language)

    w = RecognizerWorker(Busy())
    w.start()
    w.submit(audio(1.0), priority=LIVE).result(5)
    w.submit_partial("t", audio(2.0)).result(5)
    w.stop()
    stats = w.stats()
    assert stats["final_jobs"] == 1 and stats["partial_jobs"] == 1
    assert stats["final_s"] >= 0.05 and stats["partial_s"] >= 0.05
    assert w.stats(reset=True)["final_jobs"] == 1 and w.stats()["final_jobs"] == 0


def test_submit_refuses_the_partial_priority():
    w = RecognizerWorker(FakeEngine())
    with pytest.raises(ValueError):
        w.submit(audio(1.0), priority=PARTIAL)


# --- live ingest ---


def run_session(client, pcm: bytes, *, hold_s: float = 2.4, wait_s: float = 10.0):
    """Stream ``pcm`` as one participant. Returns (messages, meeting id, tool output while partial showed)."""
    mid = new_meeting(client)
    state = state_of(client)
    tool_text = ""
    with client.websocket_connect(f"/api/v1/meetings/{mid}/live{TOKEN}") as ws:
        ws.receive_json()
        ws.send_json({"type": "track", "track_id": "t1", "kind": "participant", "speaker": "Alice", "label": "Alice"})
        sent = 0
        for f in frames(pcm, "t1", 100):
            ws.send_bytes(f)
            sent += 100
            if sent == int(hold_s * 1000):
                session = state.hub.sessions[mid]
                # Audio arrives faster than real time here: wait for the partial the way a slow client would.
                if wait_for(lambda: bool(session.partials()), timeout=wait_s):
                    tool_text = QuillTools(state).get_live_transcript(mid)
        ws.send_json({"type": "track_end", "track_id": "t1"})
        ws.send_json({"type": "stop"})
        msgs = read_until(ws, lambda m: m.get("type") == "status" and m["status"] == "ready")
    return msgs, mid, tool_text


@requires_vad
def test_partials_stream_before_the_final_and_are_never_stored(make_client):
    client = make_client(engine=PartialEngine())
    msgs, mid, tool_text = run_session(client, speech_pcm())
    partials = [m for m in msgs if m["type"] == "partial"]
    segments = [m["segment"] for m in msgs if m["type"] == "segment"]
    assert partials and segments
    assert set(partials[0]) == {"type", "track_id", "speaker", "start_ms", "end_ms", "text"}
    assert partials[0]["track_id"] == "t1" and partials[0]["speaker"] == "Alice"
    assert partials[0]["text"].startswith("fake chunk") and partials[0]["end_ms"] > partials[0]["start_ms"] >= 0
    first_partial = msgs.index(partials[0])
    first_final = next(i for i, m in enumerate(msgs) if m["type"] == "segment")
    assert first_partial < first_final

    # Not stored: the database holds the finals only, and no partial text reached a file.
    stored = client.get(f"/api/v1/meetings/{mid}/transcript?format=json").json()["segments"]
    assert [s["text"] for s in stored] == [s["text"] for s in segments]
    partial_texts = {m["text"] for m in partials} - {s["text"] for s in segments}
    assert partial_texts
    state = state_of(client)
    directory = state.meetings.session_path(state.meetings.require(mid))
    on_disk = "".join(p.read_text() for p in directory.iterdir() if p.suffix in (".json", ".md"))
    assert not any(t in on_disk for t in partial_texts)
    assert not any(t in str(state.db.query("SELECT text FROM segments")) for t in partial_texts)

    # The MCP tool lists what is being said after the final lines, outside next_seq.
    assert "(speaking) Alice: fake chunk" in tool_text
    assert tool_text.rstrip().splitlines()[-1].startswith("-- next_seq=0 status=live")


@requires_vad
def test_vocabulary_corrections_apply_to_partial_text(make_client):
    client = make_client(engine=PartialEngine())
    assert client.post("/api/v1/vocabulary", json={"heard": "fake chunk", "written": "Real Chunk"}).status_code == 201
    msgs, _, _ = run_session(client, speech_pcm())
    partials = [m["text"] for m in msgs if m["type"] == "partial"]
    assert partials and all(t.startswith("Real Chunk") and "fake chunk" not in t for t in partials)


@requires_vad
def test_partials_can_be_turned_off(make_client):
    client = make_client(engine=PartialEngine(), extras={"LIVE_PARTIALS": "false"})
    msgs, _, tool_text = run_session(client, speech_pcm(), hold_s=2.4, wait_s=1.0)
    assert not [m for m in msgs if m["type"] == "partial"]
    assert any(m["type"] == "segment" for m in msgs) and "(speaking)" not in tool_text


@requires_vad
def test_an_engine_that_is_not_local_gets_no_partials(make_client):
    client = make_client(engine=FakeEngine())  # no supports_partials: like the remote engine
    msgs, _, _ = run_session(client, speech_pcm(), hold_s=2.4, wait_s=1.0)
    assert not [m for m in msgs if m["type"] == "partial"]
    assert any(m["type"] == "segment" for m in msgs)


# --- the partial state machine, without audio ---


@pytest.fixture
def session(make_client):
    client = make_client(engine=PartialEngine())
    state = state_of(client)
    meeting_id = client.post("/api/v1/meetings", json={"title": "P"}).json()["id"]

    def make() -> tuple[LiveMeeting, LiveTrack, list[dict]]:
        meeting = LiveMeeting(state.hub, meeting_id)
        track = LiveTrack("t1", "participant", "Alice", None, None, None, "t1.wav", None, None)  # type: ignore[arg-type]
        track.offset_ms = 1000
        meeting.active["t1"] = track
        sub = state.bus.subscribe(meeting_id)
        events: list[dict] = []

        def drain() -> list[dict]:
            while not sub.queue.empty():
                events.append(sub.queue.get_nowait())
            return events

        meeting.drain = drain  # type: ignore[attr-defined]
        return meeting, track, events

    return client, make


def done(value):
    from concurrent.futures import Future

    f: Future = Future()
    f.set_result(value)
    return f


def test_a_stale_partial_is_dropped_and_a_current_one_is_published(session):
    from quill_server.audio import Cut

    client, make = session

    def body() -> None:
        meeting, track, _ = make()
        cut = Cut(16000, np.zeros(32000, dtype=np.float32))  # 1.0 s .. 3.0 s of the track
        utt = Utterance(100, 1900, "hello wor", [])
        meeting._on_partial(track, cut, track.epoch + 1, done([utt]))  # decoded for a utterance already cut
        assert meeting.drain() == [] and track.partial is None
        meeting._on_partial(track, cut, track.epoch, done([utt]))
        (event,) = meeting.drain()
        # session clock = track offset 1000 + cut start 1000 + word time
        assert event == {"type": "partial", "track_id": "t1", "speaker": "Alice", "start_ms": 2100, "end_ms": 3900, "text": "hello wor"}
        meeting._on_partial(track, cut, track.epoch, done([utt]))  # same text again: nothing new to say
        assert meeting.drain() == [event]
        meeting._on_partial(track, cut, track.epoch, done([]))  # the recognizer now hears nothing: clears it
        assert meeting.drain()[-1]["text"] == "" and track.partial is None
        assert meeting.partials() == []

    client.portal.call(body_async(body))


def body_async(fn):
    async def run() -> None:
        fn()

    return run


def test_the_final_segment_retires_its_partial_but_not_the_next_utterances(session):
    client, make = session

    def body() -> None:
        meeting, track, _ = make()
        track.partial = Partial(2100, 3900, "first sentence so", utterance_start_ms=2000)
        meeting._settle_partial(track, cut_end_ms=5000, published=True)  # its final was stored
        assert track.partial is None and meeting.drain() == []  # clients drop it with the segment event

        track.partial = Partial(6100, 6900, "second", utterance_start_ms=6000)
        meeting._settle_partial(track, cut_end_ms=5000, published=True)  # an earlier cut finishes late
        assert track.partial is not None  # the newer utterance keeps its partial
        (again,) = meeting.drain()
        assert again["text"] == "second"  # and clients that dropped it are told again

        track.partial = Partial(2100, 3900, "noise", utterance_start_ms=2000)
        meeting._settle_partial(track, cut_end_ms=5000, published=False)  # the cut decoded to nothing
        assert track.partial is None and meeting.drain()[-1]["text"] == ""  # no final will clear it, so say so

    client.portal.call(body_async(body))


# --- bounding the cost of partials ---


class SlowEngine(FakeEngine):
    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay

    def transcribe(self, samples, language=None):
        time.sleep(self.delay)
        return super().transcribe(samples, language)


def test_a_partial_earns_a_pause_of_k_times_its_decode_time_for_every_track():
    w = RecognizerWorker(SlowEngine(0.2), partial_duty_k=5)
    w.start()
    try:
        first = w.submit_partial("t1", audio(2.0))
        assert first is not None
        first.result(5)
        # 0.2 s decoded, so nothing may start for about 1 s, whichever track asks.
        assert w.submit_partial("t1", audio(2.0)) is None and w.submit_partial("t2", audio(2.0)) is None
        assert w.stats()["partial_skipped"] == 2
        time.sleep(1.1)
        again = w.submit_partial("t2", audio(2.0))
        assert again is not None
        again.result(5)
        assert w.stats()["partial_s"] == pytest.approx(0.4, abs=0.15)
    finally:
        w.stop()


def test_a_final_is_not_delayed_by_the_pause_and_partials_do_not_count_toward_it():
    w = RecognizerWorker(SlowEngine(0.05), partial_duty_k=5)
    w.start()
    try:
        w.submit_partial("t1", audio(2.0)).result(5)  # type: ignore[union-attr]
        started = time.monotonic()
        w.submit(audio(1.0), priority=LIVE).result(5)
        assert time.monotonic() - started < 0.3  # finals never wait for the pause
    finally:
        w.stop()


def test_an_utterance_longer_than_the_bound_gets_no_new_partial(session):
    from types import SimpleNamespace

    from quill_server import live as livemod
    from quill_server.audio import Cut

    client, make = session
    meeting, track, _ = make()
    asked: list[int] = []
    state_of(client).hub.worker.submit_partial = lambda key, samples, **kw: asked.append(len(samples))  # type: ignore[method-assign]

    def utterance(seconds: float):
        n = int(16000 * seconds)
        return SimpleNamespace(fed=n, in_progress=lambda: Cut(0, np.zeros(n, dtype=np.int16)))

    async def go() -> None:
        for seconds in (1.0, 2.0, 8.0, 8.5, 15.0):
            track.cutter = utterance(seconds)  # type: ignore[assignment]
            track.next_partial_at = 0
            meeting._maybe_partial(track)

    client.portal.call(go)
    assert asked == [32000, 128000] and livemod.PARTIAL_MAX_MS == 8000
