"""Voice embeddings with sherpa-onnx's SpeakerEmbeddingExtractor (TitaNet-small, 192 dimensions)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from .matching import normalize

log = logging.getLogger("quill.speakers")

SAMPLE_RATE = 16000


class Embedder(Protocol):
    """Anything that turns speech into a voice vector. Tests replace the real one."""

    def ready(self) -> bool: ...

    def embed(self, samples: np.ndarray) -> np.ndarray:
        """Float32 mono 16 kHz speech -> a normalized vector. Raises on failure."""


class SherpaEmbedder:
    """Runs the model on whichever thread calls it.

    The extractor is not shared between threads: each thread that embeds builds
    its own (about 40 MB, one ONNX thread each), so the live thread and the
    batch thread never wait for one another.
    """

    def __init__(self, model_path: Callable[[], Path]) -> None:
        self._model_path = model_path
        self._local = threading.local()

    def ready(self) -> bool:
        path = self._model_path()
        return path.is_file() and path.stat().st_size > 0

    def _extractor(self):
        extractor = getattr(self._local, "extractor", None)
        if extractor is None:
            import sherpa_onnx

            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self._model_path()), num_threads=1)
            extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            self._local.extractor = extractor
        return extractor

    def embed(self, samples: np.ndarray) -> np.ndarray:
        extractor = self._extractor()
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, np.asarray(samples, dtype=np.float32))
        stream.input_finished()
        if not extractor.is_ready(stream):
            raise ValueError("not enough audio for a voice embedding")
        return normalize(np.asarray(extractor.compute(stream), dtype=np.float32))
