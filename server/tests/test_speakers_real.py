"""Voice identification with the real TitaNet-small model.

Needs ``QUILL_MODELS_DIR`` to hold ``nemo_en_titanet_small.onnx``. The score and clustering tests also need
``QUILL_TEST_SPKDATA``: a directory of sherpa-onnx speaker clips (``<speaker>-sr-N.wav`` and ``<speaker>-test-sr-N.wav``).
"""

from __future__ import annotations

import itertools
import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from quill_server.features.speakers import matching
from quill_server.features.speakers.embedder import SherpaEmbedder

from .conftest import MODELS_DIR, TEST_WAV, state_of
from .test_speakers import ToneDiarizer, audio_meeting_from, speakers_of

MODEL = MODELS_DIR / "nemo_en_titanet_small.onnx"
SPK = Path(os.environ.get("QUILL_TEST_SPKDATA", "/nonexistent"))
needs_model = pytest.mark.skipif(not MODEL.is_file(), reason="QUILL_MODELS_DIR lacks nemo_en_titanet_small.onnx")
needs_clips = pytest.mark.skipif(
    not (MODEL.is_file() and SPK.is_dir() and list(SPK.glob("*-sr-*.wav"))), reason="QUILL_TEST_SPKDATA not set"
)
PEOPLE = ("fangjun", "leijun", "liudehua")


@pytest.fixture(scope="module")
def embedder() -> SherpaEmbedder:
    return SherpaEmbedder(lambda: MODEL)


def clips() -> dict[str, list[np.ndarray]]:
    out: dict[str, list[np.ndarray]] = {}
    for who in PEOPLE:
        for path in sorted(SPK.glob(f"{who}-*sr-*.wav")):
            data, rate = sf.read(path, dtype="float32")
            assert rate == 16000
            out.setdefault(who, []).append(data)
    return out


@needs_model
@pytest.mark.skipif(not TEST_WAV.is_file(), reason="no test wav")
def test_embedding_is_a_deterministic_unit_vector_of_192_numbers(embedder):
    data, _ = sf.read(TEST_WAV, dtype="float32")
    a, b = embedder.embed(data), embedder.embed(data)
    assert a.shape == (192,) and np.linalg.norm(a) == pytest.approx(1.0, abs=1e-4)
    assert matching.cosine(a, b) > 0.9999


@needs_clips
def test_same_voice_scores_high_and_different_voices_low(embedder):
    vecs = {who: [embedder.embed(c) for c in cs] for who, cs in clips().items()}
    same = [matching.cosine(a, b) for vs in vecs.values() for a, b in itertools.combinations(vs, 2)]
    diff = [
        matching.cosine(a, b)
        for (w1, v1), (w2, v2) in itertools.combinations(vecs.items(), 2)
        for a in v1
        for b in v2
    ]
    print(f"same speaker: min {min(same):.3f} mean {np.mean(same):.3f}; different: max {max(diff):.3f} mean {np.mean(diff):.3f}")
    assert min(same) > 0.5 and max(diff) < 0.5  # the default match threshold separates every pair of the 14 clips
    assert min(same) - max(diff) > 0.15


@needs_clips
def test_clustering_the_clips_finds_three_speakers(embedder):
    pairs = [(who, embedder.embed(c)) for who, cs in clips().items() for c in cs]
    labels = matching.cluster([v for _, v in pairs])
    assert len(set(labels)) == 3
    for who in PEOPLE:  # every cluster holds exactly one person
        assert len({lab for (w, _), lab in zip(pairs, labels) if w == who}) == 1


@needs_clips
def test_a_meeting_of_real_voices_is_labelled_and_a_remembered_voice_is_found_again(make_client):
    client = make_client()
    service = state_of(client).features["speakers"]
    if not service.can_embed():
        pytest.skip("speaker model not active in this configuration")
    service.diarizer = ToneDiarizer()
    service.diarizer.is_ready = False  # this is the utterance clustering path; the diarization path is in test_diarization_real.py
    c = clips()
    meeting = [c["fangjun"][0], c["leijun"][0], c["fangjun"][1], c["liudehua"][0], c["leijun"][1]]
    mid = audio_meeting_from(client, meeting)
    assert speakers_of(client, mid) == ["Speaker 1", "Speaker 2", "Speaker 1", "Speaker 3", "Speaker 2"]

    made = client.post("/api/v1/voices", json={"name": "Fang", "meeting_id": mid, "speaker": "Speaker 1"})
    assert made.status_code == 201
    other = audio_meeting_from(client, [c["liudehua"][2 % len(c["liudehua"])], c["fangjun"][2], c["leijun"][2]])
    assert speakers_of(client, other) == ["Speaker 1", "Fang", "Speaker 2"]
