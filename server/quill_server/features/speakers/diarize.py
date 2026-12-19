"""Splitting a mixed track by speaker with sherpa-onnx's offline diarization (pyannote segmentation + TitaNet).

The pipeline needs the whole recording as one array: one hour of audio is 230 MB of samples, and the
segmentation pass measured about 0.15 MB of extra memory per second of audio (0.3 GB at 10 minutes, 0.5 GB at
30 minutes). Longer files are not diarized (see ``MAX_AUDIO_S``); the caller falls back to clustering utterances.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol, Sequence

import numpy as np

SAMPLE_RATE = 16000
# Clustering threshold of the pipeline (cosine distance). 0.8 and 0.9 both gave the right speaker count on the
# four test recordings; 0.8 splits two similar voices a little more readily than 0.9, which suits meetings.
THRESHOLD = 0.8
MIN_DURATION_ON_S = 0.3  # speech shorter than this is dropped
MIN_DURATION_OFF_S = 0.5  # a silence shorter than this does not end a turn
MAX_AUDIO_S = 3600.0


@dataclass(frozen=True)
class Turn:
    """Someone speaking from ``start_ms`` to ``end_ms``. ``speaker`` is a number the diarizer made up."""

    start_ms: int
    end_ms: int
    speaker: int


class Diarizer(Protocol):
    def ready(self) -> bool: ...

    def diarize(self, samples: np.ndarray) -> list[Turn]:
        """Float32 mono 16 kHz audio -> turns in time order (milliseconds from the start of the audio)."""


class SherpaDiarizer:
    """Runs on whichever thread calls it; each thread builds its own pipeline (one ONNX thread)."""

    def __init__(self, segmentation: Callable[[], Path], embedding: Callable[[], Path], threshold: float = THRESHOLD) -> None:
        self._segmentation = segmentation
        self._embedding = embedding
        self._threshold = threshold
        self._local = threading.local()

    def ready(self) -> bool:
        return all(p().is_file() and p().stat().st_size > 0 for p in (self._segmentation, self._embedding))

    def _pipeline(self):
        sd = getattr(self._local, "sd", None)
        if sd is None:
            import sherpa_onnx

            config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
                segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                    pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(self._segmentation())),
                    num_threads=1,
                ),
                embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self._embedding()), num_threads=1),
                clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=self._threshold),
                min_duration_on=MIN_DURATION_ON_S,
                min_duration_off=MIN_DURATION_OFF_S,
            )
            if not config.validate():
                raise ValueError("invalid diarization configuration")
            sd = sherpa_onnx.OfflineSpeakerDiarization(config)
            self._local.sd = sd
        return sd

    def diarize(self, samples: np.ndarray) -> list[Turn]:
        result = self._pipeline().process(np.asarray(samples, dtype=np.float32)).sort_by_start_time()
        return [Turn(round(r.start * 1000), round(r.end * 1000), int(r.speaker)) for r in result]


__all__ = ["Diarizer", "SherpaDiarizer", "Turn", "MAX_AUDIO_S", "THRESHOLD"]
