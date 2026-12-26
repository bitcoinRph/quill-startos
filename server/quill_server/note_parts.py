"""Token budgets and ordered, line-aligned partitions for notes."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import accumulate

from .config import Config
from .errors import ApiError

FRAMING = 256
CONTEXT = "Context (already covered):\n"


def _units(text: str) -> int:
    # Sixths of a token. Keep fractional costs until the whole message is
    # assembled. ASCII / 3 leaves headroom over the observed 3.25–3.73
    # bytes/token. Charge other UTF-8 bytes at / 2, not per character.
    ascii_bytes = len(text.encode("ascii", "ignore"))
    return 2 * ascii_bytes + 3 * (len(text.encode()) - ascii_bytes)


def estimate_tokens(text: str) -> int:
    return (_units(text) + 5) // 6


def too_large() -> ApiError:
    return ApiError(413, "notes_too_large", "Not enough room for notes. Shorten the template or background.")


@dataclass(frozen=True)
class Budget:
    context: int
    reply: int

    @classmethod
    def read(cls, config: Config) -> Budget:
        def setting(name: str, default: int) -> int:
            raw = config.extra(name).strip() or str(default)
            if not raw.isdecimal() or int(raw) <= 0:
                raise ValueError(f"QUILL_{name} must be a positive number of tokens")
            return int(raw)

        context = setting("LLM_CONTEXT_TOKENS", 4096)
        default = min(4096, context // 8) if context >= 16000 else 1024
        reply = setting("LLM_REPLY_TOKENS", default)
        if reply + FRAMING >= context:
            raise ValueError("QUILL_LLM_REPLY_TOKENS leaves no room in QUILL_LLM_CONTEXT_TOKENS")
        return cls(context, reply)

    def room(self, system: str, prefix: str = "") -> int:
        return self.context - FRAMING - self.reply - estimate_tokens(system) - estimate_tokens(prefix)


def quote(text: str) -> str:
    return "> " + text.replace("\n", "\n> ")


def preceding(lines: list[str]) -> str:
    return CONTEXT + quote("\n".join(lines[-2:])) + "\n\n" if lines else ""


def _fragments(line: str, limit: int) -> list[str]:
    """Repeat the speaker and time on each piece of an unusually long utterance."""
    label, sep, text = line.partition(": ")
    prefix = label + sep if sep else ""
    if not sep:
        text = line
    available = limit - estimate_tokens(prefix)
    if available < 2:
        raise too_large()
    parts = []
    while text:
        # A sentence can itself exceed the limit. Fall back to a word, then
        # a Unicode character (including for text with no spaces).
        hi = min(len(text), 3 * available)
        lo = 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if estimate_tokens(text[:mid]) <= available:
                lo = mid
            else:
                hi = mid - 1
        if lo < len(text):
            sentence = max((m.end() for m in re.finditer(r"[.!?](?=\s)|[。！？]", text[:lo + 1]) if m.end() <= lo), default=0)
            lo = sentence or max(text.rfind(" ", 0, lo), 0) or lo
        parts.append(prefix + text[:lo].rstrip())
        text = text[lo:].lstrip()
    return parts


def partition(lines: list[str], room: int, *, overlap: bool = False) -> list[list[str]]:
    """Return new material only. Reserve room for exactly two earlier lines on digest requests."""
    if not lines or room <= 0:
        raise too_large()
    # Cost of the heading, quotation marks and blank separator beyond the
    # two lines (already counted with their trailing newlines).
    extra = _units(preceding(["", ""])) - _units("\n\n") if overlap else 0
    capacity = room * 6 + _units("\n")  # no trailing newline on the last line
    costs = [_units(line + "\n") for line in lines]
    if overlap:
        # If two prior lines and a new one can't coexist, split only the
        # oversized utterances before balancing the pieces.
        limit = (capacity - extra) // 3
        if any(sum(costs[max(0, i-2):i+1]) + extra > capacity for i in range(len(lines))):
            lines = [part for line, cost in zip(lines, costs) for part in
                     (_fragments(line, (limit - 2) // 6) if cost > limit else [line])]
            costs = [_units(line + "\n") for line in lines]
    sums = list(accumulate(costs, initial=0))
    # First find the fewest feasible pieces (ceil(total / room) unless
    # a line boundary or overlap costs more). Each cut is an upper bound.
    cuts = [0]
    while cuts[-1] < len(lines):
        start = cuts[-1]
        prior = max(0, start - 2) if overlap else start
        end = bisect_right(sums, sums[prior] + capacity - (extra if start else 0)) - 1
        if end <= start:
            raise too_large()
        cuts.append(end)
    # Work back from the tail, drawing lines from earlier pieces until the
    # current piece is near the mean, never exceeding the actual budget.
    for i in range(len(cuts) - 2, 0, -1):
        end = cuts[i + 1]
        lower = bisect_left(sums, sums[end] - capacity + extra) + (2 if overlap else 0)
        target = sums[end] * i / (i + 1)
        pos = bisect_left(sums, target)
        nearest = min((pos - 1, pos), key=lambda k: abs(sums[k] - target))
        cuts[i] = min(cuts[i], end - 1, max(i, lower, nearest))
    return [lines[a:b] for a, b in zip(cuts, cuts[1:])]
