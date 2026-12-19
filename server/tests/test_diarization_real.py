"""The diarization pipeline with the real models, through the shipped finalization path.

Needs ``QUILL_MODELS_DIR`` with ``nemo_en_titanet_small.onnx`` and ``pyannote-segmentation-3-0/model.onnx``, and
``QUILL_TEST_SPKDATA`` (the sherpa-onnx speaker clips and the four ``N-*-speakers-*.wav`` conversations).
No speech recognizer is involved: the stored segments are fixed 5-second windows with evenly spaced words, so
the test checks the speaker assignment and splitting, not transcription.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from .conftest import MODELS_DIR, state_of
from .test_diarization import meeting_with, silence, stored, text_of, words
from .test_speakers_real import MODEL, PEOPLE, SPK, clips

SEG = MODELS_DIR / "pyannote-segmentation-3-0" / "model.onnx"
needs_models = pytest.mark.skipif(
    not (MODEL.is_file() and SEG.is_file() and SPK.is_dir()), reason="speaker models or QUILL_TEST_SPKDATA missing"
)
RECORDINGS = {"0-four-speakers-zh": 4, "1-two-speakers-en": 2, "2-two-speakers-en": 2, "3-two-speakers-en": 2}


def windows(total_ms: int, size: int = 5000, step: int = 400) -> list[tuple[int, int, str, list]]:
    out, n, a = [], 0, 0
    while a < total_ms:
        b = min(a + size, total_ms)
        ws = [{"w": f"w{n + i}", "s": s, "e": s + step - 50} for i, s in enumerate(range(a, b - step + 1, step))]
        n += len(ws)
        if ws:
            out.append((a, b, text_of(ws), ws))
        a = b
    return out


def service_ready(client):
    service = state_of(client).features["speakers"]
    if not service.can_diarize():
        pytest.skip("speaker models not active in this configuration")
    return service


@needs_models
@pytest.mark.parametrize("name,true_count", RECORDINGS.items())
def test_the_speaker_count_of_a_recording_after_finalization(make_client, name, true_count):
    client = make_client()
    service = service_ready(client)
    audio, rate = sf.read(SPK / f"{name}.wav", dtype="float32")
    assert rate == 16000
    segs = windows(len(audio) * 1000 // rate)
    mid = meeting_with(client, [audio], segs)
    stored_segments = stored(client, mid)
    found = {s["speaker"] for s in stored_segments}
    print(f"{name}: {len(found)} speakers (true {true_count}), {len(segs)} -> {len(stored_segments)} segments")
    assert len(found) == true_count
    assert all(s.startswith("Speaker ") for s in found)
    original = [w["w"] for _, _, _, ws in segs for w in ws]
    assert [w["w"] for s in stored_segments for w in s["words"]] == original  # no word lost, duplicated or reordered
    assert " ".join(s["text"] for s in stored_segments) == " ".join(original)
    assert service.store.segment_voices(mid)


@needs_models
def test_a_segment_over_a_change_of_real_voices_is_split_at_the_change(make_client):
    client = make_client()
    service_ready(client)
    c = clips()
    first, second = c["fangjun"][0], c["leijun"][0]
    gap = silence(0.6)
    audio = [silence(0.5), first, gap, c["fangjun"][1], gap, second, gap, c["leijun"][1]]
    a_ms = 500 + len(first) * 1000 // 16000
    start = 500
    end = 500 + sum(len(x) for x in audio[1:]) * 1000 // 16000  # filler: everything is one segment
    ws = words(start, (end - start) // 700, step=700)
    # One segment over the whole recording: it holds two speakers twice over.
    mid = meeting_with(client, audio, [(start, end, text_of(ws), ws)])
    segs = stored(client, mid)
    assert len(segs) >= 2 and len({s["speaker"] for s in segs}) == 2
    assert [w["w"] for s in segs for w in s["words"]] == [w["w"] for w in ws]
    assert [s["speaker"] for s in segs][0] != [s["speaker"] for s in segs][-1]  # fangjun first, leijun last
    first_change = next(i for i in range(1, len(segs)) if segs[i]["speaker"] != segs[0]["speaker"])
    # The first change is where fangjun's two clips end, within a second of the true time.
    true_ms = a_ms + 600 + len(c["fangjun"][1]) * 1000 // 16000
    assert abs(segs[first_change]["start_ms"] - true_ms) < 1200


@needs_models
def test_a_remembered_real_voice_names_its_speaker_in_a_diarized_meeting(make_client):
    client = make_client()
    service_ready(client)
    c = clips()
    gap = silence(0.6)
    parts = [silence(0.5), c["fangjun"][0], gap, c["leijun"][0], gap, c["liudehua"][0]]
    mid = meeting_with(client, parts, [(a, b, t, w) for a, b, t, w in windows(sum(len(p) for p in parts) * 1000 // 16000, 2500)])
    names = [s["speaker"] for s in stored(client, mid)]
    assert len(set(names)) == 3
    leijun_speaker = next(s["speaker"] for s in stored(client, mid) if s["end_ms"] > 500 + len(c["fangjun"][0]) * 1000 // 16000 + 1500)
    assert client.post("/api/v1/voices", json={"name": "Lei", "meeting_id": mid, "speaker": leijun_speaker}).status_code == 201
    # Two speakers with two clips each: the pipeline merges speakers that have only one short clip (see the report).
    other_parts = [silence(0.5), c["fangjun"][1], gap, c["leijun"][1], gap, c["fangjun"][2], gap, c["leijun"][2]]
    other = meeting_with(client, other_parts, windows(sum(len(p) for p in other_parts) * 1000 // 16000, 2500))
    assert "Lei" in {s["speaker"] for s in stored(client, other)}
