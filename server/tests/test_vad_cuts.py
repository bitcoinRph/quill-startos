"""The recognizer only ever gets audio the VAD cut (docs/quill-0.2.md section 1, "whole-clip decoding").

A 16 s clip with silent gaps decoded to empty text when fed whole, while each of its VAD cuts decoded. These tests
run real models over multi-sentence audio, through the offline pipeline and the live pipeline, and require that no
cut with speech ends up without text. ``QUILL_TEST_SPEECH_WAV`` (a longer recording, 16 kHz mono) adds a second
input; its first 60 seconds are used.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from quill_server.asr.parakeet import ParakeetEngine
from quill_server.asr.worker import RecognizerWorker
from quill_server.audio import SAMPLE_RATE, SpeechCutter, decode_pcm16
from quill_server.config import Config
from quill_server.models import ModelManager
from quill_server.offline import transcribe_file

from .conftest import API_KEY, MODELS_DIR, TEST_WAV, frames, requires_parakeet, state_of
from .test_live import new_meeting, read_until

pytestmark = [pytest.mark.models, requires_parakeet]

LONG_WAV = os.environ.get("QUILL_TEST_SPEECH_WAV", "")


def synthetic_pcm() -> np.ndarray:
    """The model package's sentence three times, with silent gaps like a meeting has (0.6 s to 2.5 s)."""
    sentence = decode_pcm16(TEST_WAV)
    parts: list[np.ndarray] = []
    for gap_s in (0.8, 1.6, 0.6, 2.5):
        parts += [np.zeros(int(gap_s * SAMPLE_RATE), dtype=np.int16), sentence]
    parts.append(np.zeros(SAMPLE_RATE, dtype=np.int16))
    return np.concatenate(parts)


def long_pcm() -> np.ndarray:
    return decode_pcm16(Path(LONG_WAV))[: 60 * SAMPLE_RATE]


SOURCES = [
    pytest.param(synthetic_pcm, id="synthetic"),
    pytest.param(
        long_pcm, id="recording",
        marks=pytest.mark.skipif(not LONG_WAV or not Path(LONG_WAV).is_file(), reason="QUILL_TEST_SPEECH_WAV not set"),
    ),
]  # fmt: skip


def vad_cuts(pcm: np.ndarray) -> list:
    cutter = SpeechCutter(MODELS_DIR / "silero_vad.onnx")
    cuts = []
    for i in range(0, len(pcm), 1600):
        cuts += cutter.feed(pcm[i : i + 1600])
    return cuts + cutter.flush()


def real_worker(tmp_path: Path) -> RecognizerWorker:
    config = Config(models_dir=MODELS_DIR, data_dir=tmp_path)
    worker = RecognizerWorker(ParakeetEngine(ModelManager(config), "parakeet-tdt-0.6b-v3-int8", config.threads))
    worker.start()
    return worker


@pytest.mark.parametrize("source", SOURCES)
def test_offline_pipeline_loses_no_vad_cut(source, tmp_path):
    pcm = source()
    wav = tmp_path / "in.wav"
    sf.write(wav, pcm, SAMPLE_RATE, subtype="PCM_16")
    cuts = vad_cuts(pcm)
    assert len(cuts) >= 3  # it is multi-sentence audio
    worker = real_worker(tmp_path)
    try:
        result = transcribe_file(wav, worker, lambda: SpeechCutter(MODELS_DIR / "silero_vad.onnx"))
    finally:
        worker.stop()
    assert len(result.utterances) == len(cuts)  # one text per cut: none came back empty
    assert all(u.text.strip() for u in result.utterances)
    # Each utterance sits inside its cut's span (plus the recognizer's rounding).
    for cut, utt in zip(cuts, sorted(result.utterances, key=lambda u: u.start_ms)):
        assert cut.start_ms - 100 <= utt.start_ms and utt.end_ms <= cut.start_ms + cut.duration_ms + 200


@pytest.mark.parametrize("source", SOURCES)
def test_live_pipeline_loses_no_vad_cut(source, make_client):
    pcm = source()
    cuts = vad_cuts(pcm)
    client = make_client(real_engine=True)
    mid = new_meeting(client)
    with client.websocket_connect(f"/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
        ws.receive_json()
        ws.send_json({"type": "track", "track_id": "t1", "kind": "participant", "speaker": "Ann"})
        for f in frames(pcm.tobytes(), "t1", 100):
            ws.send_bytes(f)
        ws.send_json({"type": "track_end", "track_id": "t1"})
        ws.send_json({"type": "stop"})
        msgs = read_until(ws, lambda m: m.get("type") == "status" and m["status"] == "ready", limit=5000)
    segments = [m["segment"] for m in msgs if m["type"] == "segment"]
    assert len(segments) == len(cuts)
    assert all(s["text"].strip() for s in segments)
    stored = state_of(client).meetings.segments(mid, with_words=False)
    assert len(stored) == len(cuts)


def test_the_utterance_in_progress_is_vad_audio_only():
    """What a partial decodes is the start of the cut that follows (plus a pause not yet cut off), never raw audio."""
    pcm = synthetic_pcm()
    cutter = SpeechCutter(MODELS_DIR / "silero_vad.onnx")
    seen: list = []
    cuts = []
    for i in range(0, len(pcm), 1600):
        cuts += cutter.feed(pcm[i : i + 1600])
        current = cutter.in_progress()
        if current is not None:
            seen.append(current)
        else:
            assert not cutter.speaking
    cuts += cutter.flush()
    assert seen and len(cuts) >= 3
    for cur in seen:
        owner = next(c for c in cuts if c.start_sample == cur.start_sample)
        n = min(len(cur.samples), len(owner.samples))
        assert np.array_equal(cur.samples[:n], owner.samples[:n])
        # Until the pause is long enough to end the utterance, its tail is still in progress.
        assert len(cur.samples) - n <= int(0.6 * SAMPLE_RATE)
