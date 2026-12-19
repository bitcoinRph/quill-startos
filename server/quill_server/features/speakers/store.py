"""Tables of the speakers feature (``speakers_001``) and the queries on them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from ...db import Database
from ...util import iso
from .matching import from_blob, to_blob

SCHEMA = """
CREATE TABLE voices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    embedding BLOB NOT NULL,
    samples INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- One name, one voice: remembering "Alice" twice improves her profile instead of adding a second one.
CREATE UNIQUE INDEX voices_name ON voices(lower(name));

-- start_ms/end_ms say which segment the row was computed for: a re-transcription
-- renumbers seq, and a stale row must not be taken for the new segment's voice.
-- label is the speaker name this feature last gave the segment (NULL: it never relabelled it),
-- which is how a name the user typed later is told apart and kept.
CREATE TABLE segment_voices (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    embedding BLOB NOT NULL,
    voice_id TEXT REFERENCES voices(id) ON DELETE SET NULL,
    cluster INTEGER,
    start_ms INTEGER NOT NULL DEFAULT 0,
    end_ms INTEGER NOT NULL DEFAULT 0,
    label TEXT,
    PRIMARY KEY (meeting_id, seq)
);
CREATE INDEX segment_voices_voice ON segment_voices(voice_id);
"""


@dataclass
class Voice:
    id: str
    name: str
    vector: np.ndarray
    samples: int
    created_at: str
    updated_at: str

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "samples": self.samples,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }  # fmt: skip


@dataclass
class SegmentVoice:
    seq: int
    vector: np.ndarray
    voice_id: str | None
    cluster: int | None
    start_ms: int
    end_ms: int
    label: str | None


def _voice(row: dict[str, Any]) -> Voice:
    return Voice(
        row["id"], row["name"], from_blob(row["embedding"]), row["samples"], row["created_at"], row["updated_at"]
    )


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.apply("speakers_001", SCHEMA)

    # --- voices ---

    def voices(self) -> list[Voice]:
        return [_voice(r) for r in self.db.query("SELECT * FROM voices ORDER BY lower(name)")]

    def voice(self, voice_id: str) -> Voice | None:
        row = self.db.one("SELECT * FROM voices WHERE id=?", (voice_id,))
        return _voice(row) if row else None

    def voice_named(self, name: str) -> Voice | None:
        row = self.db.one("SELECT * FROM voices WHERE lower(name)=lower(?)", (name,))
        return _voice(row) if row else None

    def insert_voice(self, voice_id: str, name: str, vector: np.ndarray, samples: int) -> None:
        now = iso()
        self.db.execute(
            "INSERT INTO voices(id, name, embedding, samples, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (voice_id, name, to_blob(vector), samples, now, now),
        )

    def update_voice(self, voice_id: str, *, name: str | None = None, vector: np.ndarray | None = None,
                     samples: int | None = None) -> None:  # fmt: skip
        sets: dict[str, Any] = {"updated_at": iso()}
        if name is not None:
            sets["name"] = name
        if vector is not None:
            sets["embedding"] = to_blob(vector)
        if samples is not None:
            sets["samples"] = samples
        cols = ", ".join(f"{k}=?" for k in sets)
        self.db.execute(f"UPDATE voices SET {cols} WHERE id=?", (*sets.values(), voice_id))

    def delete_voice(self, voice_id: str) -> bool:
        """Removes the voice; ``segment_voices.voice_id`` goes to NULL through its foreign key."""
        before = self.db.scalar("SELECT COUNT(*) FROM voices WHERE id=?", (voice_id,))
        self.db.execute("DELETE FROM voices WHERE id=?", (voice_id,))
        return bool(before)

    # --- per-segment voice data ---

    def segment_voices(self, meeting_id: str) -> dict[int, SegmentVoice]:
        rows = self.db.query("SELECT * FROM segment_voices WHERE meeting_id=?", (meeting_id,))
        return {
            r["seq"]: SegmentVoice(
                r["seq"], from_blob(r["embedding"]), r["voice_id"], r["cluster"], r["start_ms"], r["end_ms"], r["label"]
            )
            for r in rows
        }

    def put_segment_voice(self, meeting_id: str, sv: SegmentVoice) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO segment_voices(meeting_id, seq, embedding, voice_id, cluster, start_ms, end_ms, label) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (meeting_id, sv.seq, to_blob(sv.vector), sv.voice_id, sv.cluster, sv.start_ms, sv.end_ms, sv.label),
        )

    def drop_segment_voices(self, meeting_id: str, seqs: Sequence[int]) -> None:
        for seq in seqs:
            self.db.execute("DELETE FROM segment_voices WHERE meeting_id=? AND seq=?", (meeting_id, seq))

    def embeddings_of_speaker(self, meeting_id: str, speaker: str) -> list[tuple[np.ndarray, str | None]]:
        """``(embedding, voice_id)`` of each utterance a speaker has in a meeting."""
        rows = self.db.query(
            "SELECT sv.embedding, sv.voice_id FROM segment_voices sv JOIN segments s ON s.meeting_id=sv.meeting_id AND s.seq=sv.seq "
            "WHERE sv.meeting_id=? AND s.speaker=?",
            (meeting_id, speaker),
        )
        return [(from_blob(r["embedding"]), r["voice_id"]) for r in rows]

    def tag_speaker_voice(self, meeting_id: str, speaker: str, voice_id: str) -> None:
        self.db.execute(
            "UPDATE segment_voices SET voice_id=? WHERE meeting_id=? AND seq IN "
            "(SELECT seq FROM segments WHERE meeting_id=? AND speaker=?)",
            (voice_id, meeting_id, meeting_id, speaker),
        )

    def voice_by_speaker(self, meeting_id: str) -> dict[str, str]:
        """The stored voice each speaker of a meeting was most often matched to."""
        rows = self.db.query(
            "SELECT s.speaker AS speaker, sv.voice_id AS voice_id, COUNT(*) AS n "
            "FROM segment_voices sv JOIN segments s ON s.meeting_id=sv.meeting_id AND s.seq=sv.seq "
            "WHERE sv.meeting_id=? AND sv.voice_id IS NOT NULL GROUP BY s.speaker, sv.voice_id ORDER BY n",
            (meeting_id,),
        )
        return {r["speaker"]: r["voice_id"] for r in rows}  # the largest count comes last and wins
