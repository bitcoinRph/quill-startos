"""Splitting a mixed track by speaker with sherpa-onnx's offline diarization (pyannote segmentation + TitaNet).

The pipeline needs the whole recording as one array: one hour of audio is 230 MB of samples, and the
segmentation pass measured about 0.15 MB of extra memory per second of audio (0.3 GB at 10 minutes, 0.5 GB at
30 minutes). Longer files are not diarized (see ``MAX_AUDIO_S``); the caller falls back to clustering utterances.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol, Sequence

import numpy as np

from ...util import return_freed_memory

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

    def diarize(self, samples: np.ndarray, threads: int = 1) -> list[Turn]:
        """Float32 mono 16 kHz audio -> turns in time order (milliseconds from the start of the audio).

        ``threads`` is how many ONNX threads this run may use.
        """


class SherpaDiarizer:
    """Builds the pipeline for one run and drops it before returning the turns.

    The pipeline is about 100 MB loaded and about 320 MB after a long file, and glibc keeps that unless the
    object is deleted and the heap trimmed. Diarization runs once per finished track, so nothing is gained by
    keeping it: ``diarize`` frees the memory even when processing raises.
    """

    def __init__(self, segmentation: Callable[[], Path], embedding: Callable[[], Path], threshold: float = THRESHOLD) -> None:
        self._segmentation = segmentation
        self._embedding = embedding
        self._threshold = threshold

    def ready(self) -> bool:
        return all(p().is_file() and p().stat().st_size > 0 for p in (self._segmentation, self._embedding))

    def _build(self, threads: int):
        import sherpa_onnx

        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(self._segmentation())),
                num_threads=threads,
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self._embedding()), num_threads=threads),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=self._threshold),
            min_duration_on=MIN_DURATION_ON_S,
            min_duration_off=MIN_DURATION_OFF_S,
        )
        if not config.validate():
            raise ValueError("invalid diarization configuration")
        return sherpa_onnx.OfflineSpeakerDiarization(config)

    def diarize(self, samples: np.ndarray, threads: int = 1) -> list[Turn]:
        sd = None
        try:
            sd = self._build(max(1, int(threads)))
            result = sd.process(np.asarray(samples, dtype=np.float32)).sort_by_start_time()
            return [Turn(round(r.start * 1000), round(r.end * 1000), int(r.speaker)) for r in result]
        finally:
            del sd
            return_freed_memory()


__all__ = ["Diarizer", "SherpaDiarizer", "Turn", "MAX_AUDIO_S", "THRESHOLD"]
