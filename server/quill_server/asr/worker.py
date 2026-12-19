"""The single recognizer thread.

Decoding is CPU-bound and the model is not safely shared, so every chunk, live
or offline, goes through one thread. Live chunks outrank offline ones so a long
upload cannot stall a meeting in progress. Partial results (the utterance still
being spoken) rank below both: they are a convenience that must never delay a
final transcript.

A loaded model holds about 1 GB of RAM. After ``idle_unload_s`` with no work
the thread asks the engine to release it, so an idle server stays small.
"""

from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from concurrent.futures import Future
from typing import Any, Hashable

import numpy as np

from . import AsrEngine, EngineError, Utterance

log = logging.getLogger("quill.asr")

LIVE, OFFLINE, PARTIAL = 0, 1, 2
# After a partial that took d seconds no partial may start for d * K seconds, so partial decoding uses
# at most 1/(K+1) of the thread. A running decode cannot be interrupted: this bounds how often a final
# can meet one, and so the latency partials add.
PARTIAL_DUTY_K = 5.0
_STOP = object()


class RecognizerWorker:
    def __init__(self, engine: AsrEngine, idle_unload_s: float = 0, partial_duty_k: float = PARTIAL_DUTY_K) -> None:
        """``idle_unload_s`` of 0 keeps the model loaded forever."""
        self.engine = engine
        self._duty_k = partial_duty_k
        self._partial_not_before = 0.0  # time.monotonic() before which no partial starts
        self._idle_unload_s = idle_unload_s
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._counter = itertools.count()
        self._thread = threading.Thread(target=self._run, name="quill-asr", daemon=True)
        self._stopping = threading.Event()
        self._lock = threading.RLock()  # Future callbacks re-enter it from cancel()
        self._finals = 0  # LIVE and OFFLINE items queued and not yet taken by the thread
        self._partials: dict[Hashable, "Future[list[Utterance]]"] = {}
        self._stats: dict[str, float] = self._empty_stats()

    @staticmethod
    def _empty_stats() -> dict[str, float]:
        return {"final_jobs": 0, "final_s": 0.0, "partial_jobs": 0, "partial_s": 0.0, "partial_skipped": 0}

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._queue.put((-1, next(self._counter), _STOP))
        self._thread.join(timeout=10)

    def pending(self) -> int:
        """Final work waiting for the thread (partials are not queue depth)."""
        with self._lock:
            return self._finals

    def stats(self, reset: bool = False) -> dict[str, float]:
        """Seconds the thread spent decoding, split into final and partial work."""
        with self._lock:
            out = dict(self._stats)
            if reset:
                self._stats = self._empty_stats()
        return out

    @property
    def supports_partials(self) -> bool:
        """Only a local engine: a remote one would cost an HTTP call every 1.5 s."""
        return bool(getattr(self.engine, "supports_partials", False))

    def submit(
        self, samples: np.ndarray, *, priority: int = OFFLINE, language: str | None = None
    ) -> "Future[list[Utterance]]":
        if priority >= PARTIAL:
            raise ValueError("partial work goes through submit_partial")
        fut: Future[list[Utterance]] = Future()
        with self._lock:
            self._finals += 1
        self._queue.put((priority, next(self._counter), (samples, language, fut)))
        return fut

    def submit_partial(
        self, key: Hashable, samples: np.ndarray, *, language: str | None = None
    ) -> "Future[list[Utterance]] | None":
        """Queue a partial decode for ``key`` (a track), or return None.

        None means: final work is waiting, or the previous partial for this key
        is decoding right now, or the duty-cycle pause after the last partial has not ended
        (it applies across tracks). A partial still waiting in the queue is replaced,
        so a slow thread never works through stale audio.
        """
        with self._lock:
            if self._finals > 0 or time.monotonic() < self._partial_not_before:
                self._stats["partial_skipped"] += 1
                return None
            old = self._partials.get(key)
            if old is not None and not old.done() and not old.cancel():
                return None
            fut: Future[list[Utterance]] = Future()
            self._partials[key] = fut
        fut.add_done_callback(lambda f, k=key: self._forget_partial(k, f))
        self._queue.put((PARTIAL, next(self._counter), (samples, language, fut)))
        return fut

    def cancel_partial(self, key: Hashable) -> None:
        """Drop the partial still waiting for ``key`` (its utterance just ended)."""
        with self._lock:
            old = self._partials.get(key)
        if old is not None:
            old.cancel()

    def _forget_partial(self, key: Hashable, fut: "Future[Any]") -> None:
        with self._lock:
            if self._partials.get(key) is fut:
                del self._partials[key]

    def _next(self) -> tuple[int, Any]:
        """The next queue item; while waiting, release an engine that sat idle too long."""
        release = getattr(self.engine, "release", None)
        if not self._idle_unload_s or release is None:
            priority, _, item = self._queue.get()
            return priority, item
        try:
            priority, _, item = self._queue.get(timeout=self._idle_unload_s)
        except queue.Empty:
            release()
            priority, _, item = self._queue.get()
        return priority, item

    def _run(self) -> None:
        while True:
            priority, item = self._next()
            if item is _STOP:
                return
            if priority < PARTIAL:
                with self._lock:
                    self._finals -= 1
            samples, language, fut = item
            if not fut.set_running_or_notify_cancel():
                continue
            if priority >= PARTIAL:
                # A partial never waits for a model that is still downloading.
                if not self.engine.ready():
                    fut.set_result([])
                    continue
            else:
                # Models can still be downloading when the first chunk arrives; the
                # chunk waits here instead of failing.
                while not self.engine.ready() and not self._stopping.wait(0.5):
                    pass
            if self._stopping.is_set():
                fut.set_exception(EngineError("shutting down"))
                return
            started = time.perf_counter()
            result: list[Utterance] = []
            error: BaseException | None = None
            try:
                result = self.engine.transcribe(samples, language)
            except BaseException as exc:  # surfaced to the awaiting caller
                log.warning("transcription failed: %s", exc)
                error = exc
            elapsed = time.perf_counter() - started
            kind = "partial" if priority >= PARTIAL else "final"
            with self._lock:  # booked before the future resolves, so a caller reading it sees the pause
                self._stats[f"{kind}_jobs"] += 1
                self._stats[f"{kind}_s"] += elapsed
                if kind == "partial":
                    self._partial_not_before = time.monotonic() + elapsed * self._duty_k
            if error is not None:
                fut.set_exception(error)
            else:
                fut.set_result(result)
