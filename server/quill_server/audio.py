"""Audio plumbing: ffmpeg decode/transcode and Silero VAD cutting."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np

SAMPLE_RATE = 16000
VAD_MIN_SILENCE_S = 0.5
VAD_MAX_SPEECH_S = 20.0
GAIN_TARGET = 0.2  # level (99th percentile of a slice) that quiet audio is raised to: about -14 dBFS
GAIN_MAX = 100.0  # +40 dB
GAIN_HALF_LIFE_S = 5.0
_FEED_SAMPLES = SAMPLE_RATE // 10


class AudioError(Exception):
    pass


@dataclass(frozen=True)
class Cut:
    """A speech span: where it starts in its stream and the audio itself."""

    start_sample: int
    samples: np.ndarray  # float32, [-1, 1]

    @property
    def start_ms(self) -> int:
        return self.start_sample * 1000 // SAMPLE_RATE

    @property
    def duration_ms(self) -> int:
        return len(self.samples) * 1000 // SAMPLE_RATE


class InputGain:
    """Raises quiet audio to a working level before the VAD. It never attenuates.

    Silero VAD misses speech in quiet audio: with speech peaks at -46 dBFS the
    word error rate of the whole pipeline went from 7% to 26% (FLEURS en_us,
    docs/quill-0.2.md section 11), almost all of it deleted words. The
    recognizer itself does not care about level, so one gain in front of the
    VAD is enough.

    The level is a peak envelope: it follows a louder slice at once and falls
    by half every ``GAIN_HALF_LIFE_S``, so a pause does not pump the gain and a
    loud start cannot clip. A slice's level is its 99th percentile, so a click
    shorter than a millisecond does not count as speech.
    """

    def __init__(self, target: float = GAIN_TARGET, max_gain: float = GAIN_MAX, half_life_s: float = GAIN_HALF_LIFE_S) -> None:
        self._target = target
        self._max = max_gain
        self._decay = 0.5 ** (_FEED_SAMPLES / SAMPLE_RATE / half_life_s)  # per slice
        self._level = 0.0
        self.gain = 1.0

    def apply(self, piece: np.ndarray) -> np.ndarray:
        """Float32 samples of one slice in, the same slice with gain out."""
        if not len(piece):
            return piece
        magnitude = np.abs(piece)
        k = len(magnitude) - max(len(magnitude) // 100, 1)
        level = float(np.partition(magnitude, k)[k])
        self._level = max(level, self._level * self._decay)
        gain = min(self._max, max(1.0, self._target / max(self._level, 1e-6)))
        if gain <= self.gain:  # louder input: lower the gain for the whole slice, so nothing clips
            out = piece * np.float32(gain)
        else:  # quieter input: rise across the slice, without a step
            out = piece * np.linspace(self.gain, gain, len(piece), dtype=np.float32)
        self.gain = gain
        return np.clip(out, -1.0, 1.0, out=out) if gain > 1.0 else out


class SpeechCutter:
    """Silero VAD over a PCM stream; one instance per stream (it holds state)."""

    def __init__(self, vad_model: Path, *, gain: bool = True) -> None:
        import sherpa_onnx

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(vad_model)
        cfg.silero_vad.min_silence_duration = VAD_MIN_SILENCE_S
        cfg.silero_vad.max_speech_duration = VAD_MAX_SPEECH_S
        cfg.sample_rate = SAMPLE_RATE
        self._vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
        self._gain = InputGain() if gain else None
        self.fed = 0  # samples consumed so far

    def feed(self, pcm16: np.ndarray) -> list[Cut]:
        """Feed int16 samples. They go in 100 ms slices whatever the caller's chunking:
        sherpa-onnx places a speech start late (up to the chunk length) when handed
        large chunks, which would clip the first words of every utterance."""
        cuts: list[Cut] = []
        for i in range(0, len(pcm16), _FEED_SAMPLES):
            piece = pcm16[i : i + _FEED_SAMPLES]
            samples = piece.astype(np.float32) / 32768.0
            # The cuts come back out of the VAD, so the recognizer gets the raised audio too.
            self._vad.accept_waveform(self._gain.apply(samples) if self._gain else samples)
            self.fed += len(piece)
            cuts += self._drain()
        return cuts

    def flush(self) -> list[Cut]:
        self._vad.flush()
        return self._drain()

    @property
    def speaking(self) -> bool:
        return bool(self._vad.is_speech_detected())

    def in_progress(self) -> Cut | None:
        """The utterance being spoken now (not cut yet), or None between utterances.

        Only VAD-selected audio is ever returned: a recognizer must not see
        anything the VAD has not marked as speech. Reading it copies the
        samples, so call it at the partial cadence, not on every frame.
        """
        if not self._vad.is_speech_detected():
            return None
        seg = self._vad.current_segment
        if seg.start < 0 or len(seg.samples) == 0:
            return None
        return Cut(int(seg.start), np.asarray(seg.samples, dtype=np.float32))

    def _drain(self) -> list[Cut]:
        cuts: list[Cut] = []
        while not self._vad.empty():
            seg = self._vad.front
            cuts.append(Cut(int(seg.start), np.asarray(seg.samples, dtype=np.float32)))
            self._vad.pop()
        return cuts


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def iter_pcm16(path: Path, chunk_seconds: float = 1.0) -> Iterator[np.ndarray]:
    """Decode any ffmpeg-readable file to 16 kHz mono int16, streamed in chunks.

    Streaming keeps memory flat for multi-hour recordings. Raises
    :class:`AudioError` when ffmpeg cannot read the file.
    """
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(path),
        "-vn", "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-",
    ]  # fmt: skip
    chunk_bytes = int(SAMPLE_RATE * chunk_seconds) * 2
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise AudioError(f"ffmpeg not runnable: {exc}") from exc
    produced = 0
    try:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(chunk_bytes)
            if not buf:
                break
            produced += len(buf)
            yield np.frombuffer(buf[: len(buf) - len(buf) % 2], dtype=np.int16)
    finally:
        proc.stdout.close()  # type: ignore[union-attr]
        err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
        if proc.stderr:
            proc.stderr.close()
        if proc.poll() is None:
            proc.kill()
        code = proc.wait()
    if code != 0 and produced == 0:
        raise AudioError(f"ffmpeg could not decode {path.name}: {err[-300:] or code}")


def decode_pcm16(path: Path) -> np.ndarray:
    chunks = list(iter_pcm16(path))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def transcode_to_opus(src: Path, dst: Path) -> None:
    """Write ``dst`` (Ogg Opus, mono 16 kHz, ~24 kbit/s) atomically."""
    tmp = dst.with_name(f".{dst.name}.tmp")
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src),
        "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libopus", "-b:a", "24k",
        "-f", "ogg", str(tmp),
    ]  # fmt: skip
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise AudioError(f"opus transcode failed: {res.stderr.decode('utf-8', 'replace')[-300:]}")
    os.replace(tmp, dst)
