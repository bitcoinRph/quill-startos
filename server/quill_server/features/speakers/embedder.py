"""Voice embeddings with sherpa-onnx's SpeakerEmbeddingExtractor (TitaNet-small, 192 dimensions)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from ...util import return_freed_memory
from .matching import normalize

log = logging.getLogger("quill.speakers")

SAMPLE_RATE = 16000


class Embedder(Protocol):
    """Anything that turns speech into a voice vector. Tests replace the real one."""

    def ready(self) -> bool: ...

    def embed(self, samples: np.ndarray) -> np.ndarray:
        """Float32 mono 16 kHz speech -> a normalized vector. Raises on failure."""


class SherpaEmbedder:
    """One shared extractor, built on first use and dropped after ``idle_release_s`` without a call.

    Calls are serialized by a lock (embedding runs at about 75 times real time, so the live thread and the batch
    thread rarely wait). The ONNX Runtime arena grows to about 320 MB after a long utterance, so an idle extractor
    is released and its memory returned; the next call rebuilds it (well under a second). A release never
    happens while an embed runs: both take the same lock, and the release timer is re-armed after every call.
    """

    def __init__(self, model_path: Callable[[], Path], idle_release_s: float = 60.0) -> None:
        self._model_path = model_path
        self._idle_release_s = idle_release_s
        self._lock = threading.Lock()
        self._extractor_obj = None
        self._timer: threading.Timer | None = None
        self._closed = False

    def ready(self) -> bool:
        path = self._model_path()
        return path.is_file() and path.stat().st_size > 0

    def _build(self):
        import sherpa_onnx

        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self._model_path()), num_threads=1)
        return sherpa_onnx.SpeakerEmbeddingExtractor(config)

    def _arm(self) -> None:
        """(Re)start the idle countdown. Caller holds the lock."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._idle_release_s > 0 and not self._closed:
            timer = threading.Timer(self._idle_release_s, self._release_if_idle)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _release_if_idle(self) -> None:
        # Blocks on the lock while an embed runs; that embed re-arms (replaces) this timer when it finishes.
        with self._lock:
            if self._timer is not threading.current_thread():
                return  # a newer call re-armed the countdown
            self._timer = None
            if self._extractor_obj is None:
                return
            self._extractor_obj = None
        return_freed_memory()

    def release(self) -> None:
        """Drop the extractor now (the next embed builds it again)."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            had = self._extractor_obj is not None
            self._extractor_obj = None
        if had:
            return_freed_memory()

    def close(self) -> None:
        """Release the model and stop the timer for good (shutdown)."""
        self._closed = True
        self.release()

    def embed(self, samples: np.ndarray) -> np.ndarray:
        with self._lock:
            try:
                if self._extractor_obj is None:
                    self._extractor_obj = self._build()
                extractor = self._extractor_obj
                stream = extractor.create_stream()
                stream.accept_waveform(SAMPLE_RATE, np.asarray(samples, dtype=np.float32))
                stream.input_finished()
                if not extractor.is_ready(stream):
                    raise ValueError("not enough audio for a voice embedding")
                return normalize(np.asarray(extractor.compute(stream), dtype=np.float32))
            finally:
                self._arm()
