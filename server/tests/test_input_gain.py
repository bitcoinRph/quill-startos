"""Input gain in front of the VAD (docs/quill-0.2.md section 11).

Quiet audio lost words because the VAD did not hear them. The unit tests pin what the gain may and may not do
to the samples; the model tests run quiet speech through the real VAD and recognizer.
"""

from __future__ import annotations

import numpy as np
import pytest

from quill_server.asr.parakeet import ParakeetEngine
from quill_server.audio import GAIN_MAX, GAIN_TARGET, SAMPLE_RATE, InputGain, SpeechCutter, decode_pcm16
from quill_server.config import Config
from quill_server.models import ModelManager

from .conftest import MODELS_DIR, TEST_WAV, requires_parakeet

SLICE = SAMPLE_RATE // 10


def tone(peak: float, seconds: float = 1.0, hz: float = 220.0) -> np.ndarray:
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return (peak * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def run(gain: InputGain, samples: np.ndarray) -> np.ndarray:
    return np.concatenate([gain.apply(samples[i : i + SLICE]) for i in range(0, len(samples), SLICE)])


def test_audio_at_a_working_level_passes_unchanged():
    loud = tone(0.6)
    out = run(InputGain(), loud)
    assert np.array_equal(out, loud)


def test_quiet_audio_is_raised_to_the_target_and_never_clips():
    quiet = tone(0.002, seconds=3.0)  # peaks at -54 dBFS
    gain = InputGain()
    out = run(gain, quiet)
    steady = np.abs(out[SAMPLE_RATE:])
    assert 0.9 * GAIN_TARGET < steady.max() < 1.1 * GAIN_TARGET
    assert np.abs(out).max() <= 1.0


def test_the_gain_is_capped():
    out = run(InputGain(), tone(1e-5, seconds=2.0))  # -100 dBFS: far below what the cap can lift
    assert np.abs(out).max() <= 1e-5 * GAIN_MAX * 1.001


def test_a_loud_start_after_a_quiet_stretch_does_not_clip():
    gain = InputGain()
    out = run(gain, np.concatenate([tone(0.001, 5.0), tone(0.8, 1.0)]))
    loud_part = out[5 * SAMPLE_RATE :]
    assert np.abs(loud_part).max() <= 0.8 * 1.001  # the gain fell to 1 on the first loud slice
    assert gain.gain == 1.0


def test_a_pause_does_not_pump_the_gain():
    """Half a second of near silence between two phrases must not double the gain."""
    gain = InputGain()
    run(gain, tone(0.01, 2.0))
    before = gain.gain
    run(gain, np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
    assert gain.gain < before * 1.1


def test_a_click_shorter_than_a_millisecond_does_not_lower_the_gain():
    gain = InputGain()
    run(gain, tone(0.002, 2.0))
    before = gain.gain
    clicked = tone(0.002, 0.1)
    clicked[800:808] = 0.9
    out = gain.apply(clicked)
    assert gain.gain == pytest.approx(before, rel=0.05)
    assert np.abs(out).max() <= 1.0  # the click itself is clipped, not wrapped


def test_the_setting_turns_it_off():
    assert Config.from_env({}).input_gain is True
    assert Config.from_env({"QUILL_INPUT_GAIN": "false"}).input_gain is False


# --- real models ---


def transcript(pcm: np.ndarray, engine: ParakeetEngine, *, gain: bool) -> tuple[str, float]:
    cutter = SpeechCutter(MODELS_DIR / "silero_vad.onnx", gain=gain)
    cuts = []
    for i in range(0, len(pcm), 1600):
        cuts += cutter.feed(pcm[i : i + 1600])
    cuts += cutter.flush()
    text = " ".join(u.text for cut in cuts for u in engine.transcribe(cut.samples))
    return text, sum(len(c.samples) for c in cuts) / SAMPLE_RATE


@pytest.mark.models
@requires_parakeet
def test_quiet_speech_is_transcribed_like_speech_at_a_normal_level(tmp_path):
    engine = ParakeetEngine(ModelManager(Config(data_dir=tmp_path, models_dir=MODELS_DIR)), "parakeet-tdt-0.6b-v3-int8", 2)
    sentence = decode_pcm16(TEST_WAV)
    gap = np.zeros(SAMPLE_RATE, dtype=np.int16)
    normal = np.concatenate([gap, sentence, gap, sentence, gap])
    quiet = np.round(normal.astype(np.float32) * 0.005).astype(np.int16)  # 46 dB lower

    reference, _ = transcript(normal, engine, gain=True)
    assert len(reference.split()) > 20
    raised, speech_s = transcript(quiet, engine, gain=True)
    assert abs(len(raised.split()) - len(reference.split())) <= 2
    assert speech_s > 0.8 * 2 * len(sentence) / SAMPLE_RATE  # the VAD found both sentences

    # A track at a normal level gives the same text with the gain on and off.
    plain, _ = transcript(normal, engine, gain=False)
    assert plain == reference
