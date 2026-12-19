"""Vocabulary (docs/quill-0.2.md 3.3): a list of corrections applied to text before it is stored.

The recognizer has no hotword support that Quill could verify (``hotwords_file``
had no visible effect with the NeMo transducer), so names and jargon it
mishears are fixed afterwards: whole-word, case-insensitive replacement of
what it ``heard`` by what should be ``written``.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from ..api.deps import get_state, require_auth
from ..errors import ApiError, conflict, not_found
from ..state import AppState
from ..util import iso, new_id

__all__ = ["router", "setup", "apply_corrections", "Vocabulary"]

SCHEMA = """
CREATE TABLE vocabulary (
    id TEXT PRIMARY KEY,
    heard TEXT NOT NULL,
    written TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX vocabulary_heard ON vocabulary(lower(heard));
"""

MAX_LEN = 80
router = APIRouter(prefix="/api/v1/vocabulary", tags=["vocabulary"], dependencies=[Depends(require_auth)])


def compile_corrections(pairs: list[tuple[str, str]]) -> tuple[re.Pattern[str], dict[str, str]] | None:
    """One pass over the text, longest phrase first, so a replacement is never corrected again.

    A phrase matches as a whole: no letter or digit may touch it, so ``cat`` does
    not match inside ``concatenate``. Phrases may hold spaces and punctuation
    (``open a i``, ``k 8 s``).
    """
    table = {heard.lower(): written for heard, written in pairs}
    if not table:
        return None
    phrases = sorted(table, key=len, reverse=True)
    pattern = r"(?<!\w)(?:" + "|".join(re.escape(p) for p in phrases) + r")(?!\w)"
    return re.compile(pattern, re.IGNORECASE), table


def apply_corrections(text: str, compiled: tuple[re.Pattern[str], dict[str, str]] | None) -> str:
    if compiled is None or not text:
        return text
    pattern, table = compiled
    return pattern.sub(lambda m: table[m.group(0).lower()], text)


class Vocabulary:
    def __init__(self, state: AppState) -> None:
        self.db = state.db
        self.db.apply("vocabulary_001", SCHEMA)
        self._compiled: tuple[re.Pattern[str], dict[str, str]] | None = None
        self._loaded = False

    def entries(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT id, heard, written FROM vocabulary ORDER BY lower(heard)")
        return [{"id": r["id"], "heard": r["heard"], "written": r["written"]} for r in rows]

    def terms(self) -> list[str]:
        """The ``written`` values, once each, for the prompts of the LLM features."""
        seen: dict[str, None] = {}
        for r in self.db.query("SELECT written FROM vocabulary ORDER BY lower(written)"):
            seen.setdefault(r["written"], None)
        return list(seen)

    def _invalidate(self) -> None:
        self._loaded = False

    def correct(self, text: str, meeting_id: str | None = None) -> str:
        """The ``segment.text`` filter."""
        if not self._loaded:
            pairs = [(r["heard"], r["written"]) for r in self.db.query("SELECT heard, written FROM vocabulary")]
            self._compiled, self._loaded = compile_corrections(pairs), True
        return apply_corrections(text, self._compiled)

    def add(self, heard: str, written: str) -> dict[str, Any]:
        heard, written = self._clean(heard, "heard"), self._clean(written, "written")
        if self.db.one("SELECT 1 FROM vocabulary WHERE lower(heard)=lower(?)", (heard,)):
            raise conflict(f"{heard!r} already has a correction", "entry_exists")
        entry_id = new_id("voc")
        self.db.execute(
            "INSERT INTO vocabulary(id, heard, written, created_at) VALUES (?,?,?,?)", (entry_id, heard, written, iso())
        )
        self._invalidate()
        return {"id": entry_id, "heard": heard, "written": written}

    def delete(self, entry_id: str) -> None:
        if not self.db.scalar("SELECT COUNT(*) FROM vocabulary WHERE id=?", (entry_id,)):
            raise not_found("vocabulary entry")
        self.db.execute("DELETE FROM vocabulary WHERE id=?", (entry_id,))
        self._invalidate()

    @staticmethod
    def _clean(value: str, field: str) -> str:
        cleaned = (value or "").strip()
        if not 1 <= len(cleaned) <= MAX_LEN:
            raise ApiError(422, "validation_error", f"{field}: must be 1 to {MAX_LEN} characters")
        return cleaned


class NewEntry(BaseModel):
    heard: str
    written: str


def _vocab(state: AppState) -> Vocabulary:
    return state.features["vocabulary"]


@router.get("")
def list_entries(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"entries": _vocab(state).entries()}


@router.post("", status_code=201)
def add_entry(body: NewEntry, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return _vocab(state).add(body.heard, body.written)


@router.delete("/{entry_id}", status_code=204)
def delete_entry(entry_id: str, state: AppState = Depends(get_state)) -> Response:
    _vocab(state).delete(entry_id)
    return Response(status_code=204)


def setup(state: AppState) -> None:
    vocabulary = Vocabulary(state)
    state.features["vocabulary"] = vocabulary
    state.hooks.add_filter("segment.text", vocabulary.correct)
