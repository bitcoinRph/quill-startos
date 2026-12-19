"""Cut the audio of utterances out of a track's stored files (for meetings that were not live)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Sequence

import numpy as np

from ...audio import AudioError, iter_pcm16

SAMPLE_RATE = 16000


def read_spans(path: Path, spans: Sequence[tuple[int, int, int]]) -> Iterator[tuple[int, np.ndarray]]:
    """Yield ``(key, float32 samples)`` for each ``(key, start, end)`` span, in samples of the decoded file.

    The file is decoded once, as a stream, and only the audio that a pending
    span still needs is kept, so a multi-hour recording costs a few seconds of
    memory. A span that reaches past the end of the audio is cut short.
    """
    queue = sorted(spans, key=lambda s: s[1])
    active: list[tuple[int, int, int]] = []
    buffer = np.zeros(0, dtype=np.int16)
    start = 0  # sample index of buffer[0]
    nxt = 0

    def emit(a: int, b: int) -> np.ndarray:
        return buffer[max(0, a - start) : max(0, b - start)].astype(np.float32) / 32768.0

    for chunk in iter_pcm16(path):
        buffer = np.concatenate([buffer, chunk])
        end = start + len(buffer)
        while nxt < len(queue) and queue[nxt][1] < end:
            active.append(queue[nxt])
            nxt += 1
        still: list[tuple[int, int, int]] = []
        for key, a, b in active:
            if b <= end:
                yield key, emit(a, b)
            else:
                still.append((key, a, b))
        active = still
        keep_from = min([a for _, a, _ in active] + [queue[nxt][1] if nxt < len(queue) else end] + [end])
        if keep_from > start:
            buffer = buffer[keep_from - start :]
            start = keep_from
    for key, a, b in active:  # the audio ended inside this span
        yield key, emit(a, b)


def file_for(files: Sequence[dict[str, Any]], start_ms: int) -> dict[str, Any] | None:
    """The stored file of a track that holds the session time ``start_ms``."""
    best = None
    for f in sorted(files, key=lambda f: f.get("start_offset_ms", 0)):
        if f.get("start_offset_ms", 0) <= start_ms + 50:
            best = f
    return best or (files[0] if files else None)


def track_spans(
    directory: Path, files: Sequence[dict[str, Any]], utterances: Sequence[tuple[int, int, int]]
) -> dict[Path, list[tuple[int, int, int]]]:
    """Group ``(seq, start_ms, end_ms)`` utterances by the file they are in, as sample spans of that file."""
    out: dict[Path, list[tuple[int, int, int]]] = {}
    for seq, start_ms, end_ms in utterances:
        f = file_for(files, start_ms)
        if f is None:
            continue
        offset = f.get("start_offset_ms", 0)
        a = max(0, start_ms - offset) * SAMPLE_RATE // 1000
        b = max(0, end_ms - offset) * SAMPLE_RATE // 1000
        out.setdefault(directory / f["file"], []).append((seq, a, b))
    return out


__all__ = ["AudioError", "read_spans", "track_spans", "file_for"]
