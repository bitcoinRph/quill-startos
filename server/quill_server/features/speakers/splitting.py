"""Giving each word of a transcript to the speaker who said it, and cutting segments where the speaker changes.

Pure logic: no models, no database. Times are milliseconds on one clock (the session's).
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Any, Sequence

from .diarize import Turn

# A lone word between two turns that is shorter than this is more likely a boundary error than a speaker.
MIN_RUN_MS = 500
_LOOKBACK = 6  # turns that start before a word are checked this far back for one that still covers it


@dataclass(frozen=True)
class Piece:
    """Part of a segment said by one speaker."""

    speaker: int | None  # None: no turn is near enough to say
    start_ms: int
    end_ms: int
    text: str
    words: list[dict[str, Any]] | None


class Timeline:
    def __init__(self, turns: Sequence[Turn]) -> None:
        self.turns = sorted(turns, key=lambda t: (t.start_ms, t.end_ms))
        self._starts = [t.start_ms for t in self.turns]

    def at(self, ms: float) -> int | None:
        """The speaker talking at ``ms``: the turn that covers it (the latest started if several), else the nearest."""
        if not self.turns:
            return None
        i = bisect_right(self._starts, ms) - 1
        for j in range(i, max(-1, i - _LOOKBACK), -1):
            if self.turns[j].start_ms <= ms < self.turns[j].end_ms:
                return self.turns[j].speaker
        near = [self.turns[k] for k in (i, i + 1) if 0 <= k < len(self.turns)]
        return min(near, key=lambda t: min(abs(ms - t.start_ms), abs(ms - t.end_ms))).speaker

    def dominant(self, start_ms: int, end_ms: int) -> int | None:
        """The speaker with the most speech inside the span, or the one at its middle when nobody speaks in it."""
        share: dict[int, int] = {}
        for t in self.turns:
            if t.start_ms >= end_ms:
                break
            overlap = min(end_ms, t.end_ms) - max(start_ms, t.start_ms)
            if overlap > 0:
                share[t.speaker] = share.get(t.speaker, 0) + overlap
        if share:
            return max(share, key=lambda s: share[s])
        return self.at((start_ms + end_ms) / 2)


def _runs(words: Sequence[dict[str, Any]], timeline: Timeline) -> list[list[Any]]:
    """Consecutive words by one speaker: ``[speaker, first, last]`` (indexes into ``words``)."""
    runs: list[list[Any]] = []
    for i, w in enumerate(words):
        speaker = timeline.at((w["s"] + w["e"]) / 2)
        if runs and runs[-1][0] == speaker:
            runs[-1][2] = i
        else:
            runs.append([speaker, i, i])
    return runs


def _smooth(runs: list[list[Any]], words: Sequence[dict[str, Any]]) -> list[list[Any]]:
    """A one-word run that is very short joins the run before it (or after it, at the start)."""
    out: list[list[Any]] = []
    for k, run in enumerate(runs):
        short = run[1] == run[2] and words[run[2]]["e"] - words[run[1]]["s"] < MIN_RUN_MS and len(runs) > 1
        if short and out:
            out[-1][2] = run[2]
        elif short and k + 1 < len(runs):
            runs[k + 1][1] = run[1]
        else:
            out.append(run)
    merged: list[list[Any]] = []
    for run in out:
        if merged and merged[-1][0] == run[0]:
            merged[-1][2] = run[2]
        else:
            merged.append(run)
    return merged


def split_segment(
    start_ms: int, end_ms: int, text: str, words: Sequence[dict[str, Any]] | None, timeline: Timeline
) -> list[Piece]:
    """Cut a segment at the points where its speaker changes.

    Words that carry timings are assigned one by one, by the speaker at the middle of the word. A segment
    that cannot be cut (no word timings, or its text no longer matches its words because the vocabulary
    corrected it) goes whole to the speaker with the most speech in it. The pieces keep every word, in order.
    """
    tokens = text.split()
    if not words or len(tokens) != len(words):
        return [Piece(timeline.dominant(start_ms, end_ms), start_ms, end_ms, text, list(words) if words else None)]
    runs = _smooth(_runs(words, timeline), words)
    pieces: list[Piece] = []
    for n, (speaker, first, last) in enumerate(runs):
        a = start_ms if n == 0 else words[first]["s"]
        b = end_ms if n == len(runs) - 1 else words[last]["e"]
        pieces.append(Piece(speaker, a, max(b, a), " ".join(tokens[first : last + 1]), list(words[first : last + 1])))
    return pieces
