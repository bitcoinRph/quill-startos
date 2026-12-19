"""A pause must not shift later timestamps: the bot against the real live hub.

Real: the Quill app (live hub, session clock, VAD, segment store), Chromium, the
bot page and the WebRTC remote audio. Fake: the Jitsi server, and the speech
recognizer (the suite's FakeEngine, one numbered utterance per VAD cut).

The hub places a track's audio by when its first frame arrives and does not
fill gaps. A track kept open across a pause would therefore pull every later
segment earlier by the length of the pause, into the pause window. The bot
closes its tracks when it pauses and registers them again on resume, so the
audio after the pause starts a new segment at the right place on the clock.
"""

from __future__ import annotations

import asyncio
import socket

import pytest
import uvicorn

from botkit import joined, page_js, until
from quill_server.app import create_app
from quill_server.state import AppState
from tests.conftest import TEST_WAV, FakeEngine, make_config, requires_parakeet

pytestmark = [pytest.mark.browser, requires_parakeet]

PAUSE_S = 3.0
SLACK_MS = 250  # VAD cuts and frame batching blur the edges by a few hundred ms at most


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def real_quill(tmp_path):
    port = free_port()
    config = make_config(tmp_path, port=port)
    state = AppState.create(config, engine=FakeEngine())
    server = uvicorn.Server(uvicorn.Config(create_app(state=state), host="127.0.0.1", port=port, log_level="warning", ws="auto"))
    task = asyncio.create_task(server.serve())
    for _ in range(300):
        if server.started:
            break
        await asyncio.sleep(0.05)
    try:
        yield state, config
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 20)


async def test_segments_after_a_pause_start_after_it(real_quill, make, fake):
    state, config = real_quill
    fake.speech = TEST_WAV.read_bytes()  # the Parakeet package's English clip, looped
    mgr = make(
        settings={"port": config.port, "internal_token": config.internal_token, "announce": False},
        create_meeting=state.hub.create_meeting,
    )
    mid = await joined(mgr, fake, "timeline")
    # Near-continuous speech, so the voice is already there when the bot resumes. A track kept open across
    # the pause would then run on from the audio before it and cover the pause window.
    await page_js(mgr, mid, "__fake.speechGapS = 0.1")
    await page_js(mgr, mid, "__fake.addParticipant('aaaa1111', 'Alice', 'speech')")
    await until(lambda: mid in state.hub.sessions and "aaaa1111" in state.hub.sessions[mid].active, 30, "track on the hub")
    session = state.hub.sessions[mid]
    await until(lambda: session.active["aaaa1111"].wav.frames > 16000 * 5, 30, "five seconds of audio")

    await mgr.pause(mid)
    pause_at = session.clock_ms()  # nothing is sent from here on
    await asyncio.sleep(PAUSE_S)
    resume_from = session.clock_ms()  # still paused
    await mgr.resume(mid)
    resumed_at = session.clock_ms()
    await until(lambda: "aaaa1111" in session.active and session.active["aaaa1111"].wav.frames > 16000 * 4, 30, "audio after resume")
    await mgr.leave(mid)
    await until(lambda: state.meetings.row(mid)["status"] == "ready", 60, "meeting ready")

    segments = state.meetings.segments(mid)
    assert len(segments) >= 2, segments
    overlap = [(s["start_ms"], s["end_ms"]) for s in segments if min(s["end_ms"], resume_from) - max(s["start_ms"], pause_at) > SLACK_MS]
    assert overlap == [], f"a segment covers the {PAUSE_S:.0f} s pause ({pause_at}..{resume_from} ms): {overlap}"
    before = [s for s in segments if s["start_ms"] < pause_at]
    after = [s for s in segments if s["start_ms"] >= pause_at]
    assert before and all(s["end_ms"] <= pause_at + SLACK_MS for s in before)
    # The first segment after the pause starts when the bot was heard again, not 3 s early.
    first = min(after, key=lambda s: s["start_ms"])
    assert resume_from - SLACK_MS <= first["start_ms"] <= resumed_at + 2000, (first, resume_from, resumed_at)
    # Alice's audio now lives in two segment files: before and after the pause.
    (track,) = [t for t in state.meetings.tracks(mid) if t["id"] == "aaaa1111"]
    assert len(track["segments"]) == 2
