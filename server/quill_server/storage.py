"""Session directories (spec section 4): naming, meta.json, crash-safe WAV.

``meta.json`` is the shared contract with the desktop apps. The writer always
emits schema v2; the reader also understands v1, exactly like
``SessionMeta.readInputs`` in the macOS app.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import struct
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from .util import atomic_write_json

SAMPLE_RATE = 16000
WAV_HEADER_BYTES = 44
# Leave ample room below both RIFF's byte limit and the VAD's sample counter.
PIECE_FRAMES = 6 * 3600 * SAMPLE_RATE


def session_dir_name(created: datetime, meeting_id: str) -> str:
    return f"{created.strftime('%Y.%m.%d-%H%M')}-{meeting_id[-8:].lower()}"


def create_session_dir(sessions_dir: Path, created: datetime, meeting_id: str) -> Path:
    path = sessions_dir / session_dir_name(created, meeting_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def remove_session_dir(path: Path, sessions_dir: Path) -> None:
    """Delete a session directory, refusing anything outside ``sessions_dir``."""
    resolved = path.resolve()
    if sessions_dir.resolve() not in resolved.parents:
        raise ValueError(f"{path} is not inside the sessions directory")
    shutil.rmtree(resolved, ignore_errors=True)


def safe_child(directory: Path, name: str) -> Path:
    """Join a client-supplied file name to ``directory`` without escaping it."""
    base = Path(name.replace("\\", "/")).name
    if not base or base.startswith("."):
        raise ValueError(f"unsafe file name: {name!r}")
    return directory / base


# --- WAV ---------------------------------------------------------------------


def _wav_header(data_bytes: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    return (
        b"RIFF"
        + struct.pack("<I", 36 + data_bytes)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
        + b"data"
        + struct.pack("<I", data_bytes)
    )


def _write_exact(fh: BinaryIO, data: bytes) -> None:
    if fh.write(data) != len(data):
        raise OSError('short recording write')


class WavWriter:
    """Append-only mono PCM16 WAV whose header can be refreshed while open.

    The header is rewritten by :meth:`update_header` on a timer, so a crash
    loses at most one interval of header accuracy; :func:`repair_wav` fixes the
    sizes from the file length afterwards.
    """

    def __init__(self, path: Path, sample_rate: int = SAMPLE_RATE) -> None:
        self.path = path
        self.sample_rate = sample_rate
        self.data_bytes = 0
        # A buffered writer can retry a failed flush during truncate, before
        # we get a chance to roll back the partial write on a full disk.
        self._fh: BinaryIO | None = open(path, 'wb', buffering=0)
        _write_exact(self._fh, _wav_header(0, sample_rate))

    @property
    def frames(self) -> int:
        return self.data_bytes // 2

    def write(self, pcm: bytes) -> None:
        if self._fh is None:
            raise ValueError("WAV writer is closed")
        usable = len(pcm) - (len(pcm) % 2)
        if usable:
            _write_exact(self._fh, pcm[:usable])
            self.data_bytes += usable

    def update_header(self) -> None:
        if self._fh is None:
            return
        end = self._fh.tell()
        self._fh.seek(0)
        _write_exact(self._fh, _wav_header(self.data_bytes, self.sample_rate))
        self._fh.seek(end)

    def checkpoint(self, pcm: bytes, database: Path) -> None:
        """Append one replayable frame or leave the confirmed prefix intact.

        Even a failed flush can have written bytes. Never advance the next
        write position on error. If the process dies here instead, recovery
        uses the actual file length and the client resends the missing suffix.
        """
        if self._fh is None:
            raise ValueError("WAV writer is closed")
        before = self.data_bytes
        try:
            self._fh.seek(WAV_HEADER_BYTES + before)
            self.write(pcm)
            self.update_header()
            os.fsync(self._fh.fileno())
            if not before:
                # A durable file is useless if its name or the track-to-file
                # mapping disappears. SQLite normally runs in WAL/NORMAL.
                for directory in (self.path.parent, self.path.parent.parent):
                    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                with closing(sqlite3.connect(database)) as db:
                    # Concurrent checkpoints (both inputs starting together)
                    # can return BUSY without invoking SQLite's busy handler.
                    deadline = time.monotonic() + 5
                    while db.execute('PRAGMA wal_checkpoint(FULL)').fetchone()[0]:
                        if time.monotonic() < deadline:
                            time.sleep(0.01)
                            continue
                        raise OSError('track metadata checkpoint busy')
        except BaseException:
            self.data_bytes = before
            self._fh.truncate(WAV_HEADER_BYTES + before)
            self._fh.seek(0)
            _write_exact(self._fh, _wav_header(before, self.sample_rate))
            self._fh.seek(WAV_HEADER_BYTES + before)
            os.fsync(self._fh.fileno())
            raise

    def close(self) -> None:
        if self._fh is None:
            return
        self.update_header()
        self._fh.close()
        self._fh = None


def repair_wav(path: Path) -> int:
    """Rewrite a WAV header from the real file size; returns the sample count."""
    size = path.stat().st_size
    if size < WAV_HEADER_BYTES:
        return 0
    data = (size - WAV_HEADER_BYTES) // 2 * 2
    with open(path, "r+b") as fh:
        fh.write(_wav_header(data))
        fh.truncate(WAV_HEADER_BYTES + data)
        fh.flush()
        os.fsync(fh.fileno())
    return data // 2


def recover_piece(path: Path, segment: dict[str, Any]) -> list[dict[str, Any]]:
    """Recover a live PCM file. Never truncate an oversized original: a crash
    before SQLite commits the new file list must leave the whole input usable.
    """
    if path.is_symlink() or not path.is_file():
        return []
    ext = path.suffix.lower().lstrip('.')
    if ext != 'wav':
        # Finished pieces have their own sample counts and no PCM header to repair.
        return [segment] if ext in AUDIO_EXTENSIONS else []
    # A newly registered file may not even have a durable header yet.
    # Only the length fields may be stale, including on oversized WAVs.
    frames = (path.stat().st_size - WAV_HEADER_BYTES) // 2
    if frames <= 0:
        return []
    with path.open('rb') as src:
        header = src.read(WAV_HEADER_BYTES)
    if header[:4] != b'RIFF' or header[8:40] != _wav_header(0)[8:40]:
        return []
    start = segment['start_offset_ms']
    if 36 + 2 * frames < 2**32:
        count = repair_wav(path)
        return [{**segment, 'frames_written': count, 'end_offset_ms': start + count * 1000 // SAMPLE_RATE}]

    pieces = []
    zeros = bytes(1024 * 1024)
    with path.open('rb') as src:
        src.seek(WAV_HEADER_BYTES)
        for first in range(0, frames, PIECE_FRAMES):
            count = min(PIECE_FRAMES, frames - first)
            name = next_segment_file(path.parent, path.stem + '-recovered')
            with (path.parent / name).open('xb') as dest:
                dest.write(_wav_header(count * 2))
                remaining = count * 2
                while remaining:
                    block = src.read(min(remaining, len(zeros)))
                    if not block:
                        raise EOFError('recording changed during repair')
                    if block == zeros:
                        dest.seek(len(block), os.SEEK_CUR)  # keep sparse silence sparse
                    else:
                        dest.write(block)
                    remaining -= len(block)
                dest.truncate()
                dest.flush()
                os.fsync(dest.fileno())
            piece: dict[str, Any] = {
                **segment, 'file': name, 'frames_written': count,
                'start_offset_ms': start + first * 1000 // SAMPLE_RATE,
                'end_offset_ms': start + (first + count) * 1000 // SAMPLE_RATE,
            }
            if 'first_sample' in piece:
                piece['first_sample'] += first
            pieces.append(piece)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return pieces


# --- meta.json ---------------------------------------------------------------


@dataclass(frozen=True)
class TrackInput:
    """One audio file to transcribe, who speaks on it, and its session offset."""

    file: str
    speaker: str
    offset_ms: int
    track_id: str = ""
    kind: str = "upload"


class MetaError(Exception):
    pass


def _session_file(name: Any) -> str:
    """A file name from meta.json. It is later joined to the session folder to serve, transcribe,
    compress and delete audio, so it must name a file of that folder itself."""
    name = str(name)
    if safe_child(Path(), name).name != name:
        raise MetaError(f"meta.json names a file outside the session: {name!r}")
    return name


def read_inputs(session_dir: Path) -> tuple[list[TrackInput], str | None]:
    """Parse a Quill ``meta.json`` (v1 or v2) into ordered transcription inputs.

    Returns the inputs and the capture status (None for v1, which predates
    completeness tracking).
    """
    meta_path = session_dir / "meta.json"
    try:
        doc = json.loads(meta_path.read_text("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("meta.json is not an object")
    except (OSError, ValueError) as exc:
        raise MetaError(f"can't parse {meta_path}: {exc}") from exc

    if int(doc.get("schema_version") or 0) >= 2:
        inputs: list[TrackInput] = []
        tracks = doc.get("tracks") or []
        kinds = [str(t.get("kind") or "track") for t in tracks]
        for ti, track in enumerate(tracks):
            # Desktop sessions have one track per kind ("mic", "system"); keep those as ids.
            tid = str(track.get("track_id") or (kinds[ti] if kinds.count(kinds[ti]) == 1 else f"{kinds[ti]}-{ti}"))
            for seg in track.get("segments") or []:
                inputs.append(
                    TrackInput(
                        file=_session_file(seg["file"]),
                        speaker=str(track.get("label") or track.get("speaker") or "them"),
                        offset_ms=int(seg.get("start_offset_ms") or 0),
                        track_id=tid,
                        kind=str(track.get("kind") or "upload"),
                    )
                )
        return inputs, doc.get("status")

    files = doc.get("files")
    if not isinstance(files, dict):
        raise MetaError(f"can't parse {meta_path}: no files map")
    offsets = doc.get("start_offset_ms") if isinstance(doc.get("start_offset_ms"), dict) else {}
    speakers = {"mic": "me", "system": "them"}
    inputs = [
        TrackInput(_session_file(files[kind]), speakers[kind], int(offsets.get(kind) or 0), kind, kind)
        for kind in ("mic", "system")
        if kind in files
    ]
    return inputs, None


def write_meta(
    session_dir: Path,
    *,
    started: str | None,
    ended: str | None,
    duration_ms: int,
    status: str,
    tracks: list[dict[str, Any]],
) -> None:
    """Write schema v2 ``meta.json`` atomically. ``tracks`` rows come from the DB."""
    out_tracks = []
    for t in tracks:
        entry: dict[str, Any] = {
            "track_id": t["id"],
            "kind": t["kind"],
            "speaker": t["speaker"],
            "status": t.get("capture_status", "complete"),
            "segments": [
                {
                    "file": s["file"],
                    "start_offset_ms": s["start_offset_ms"],
                    "end_offset_ms": s["end_offset_ms"],
                    "frames_written": s["frames_written"],
                    "sample_rate_hz": s.get("sample_rate_hz", SAMPLE_RATE),
                    "channels": s.get("channels", 1),
                }
                for s in t["segments"]
            ],
            "interruptions": [],
            "warnings": [],
        }
        if t.get("label"):
            entry["label"] = t["label"]
        if t.get("participant_id"):
            entry["participant_id"] = t["participant_id"]
        out_tracks.append(entry)
    atomic_write_json(
        session_dir / "meta.json",
        {
            "schema_version": 2,
            "started": started or "",
            "ended": ended or "",
            "duration_seconds": round(duration_ms / 1000),
            "status": status,
            "tracks": out_tracks,
        },
    )


AUDIO_EXTENSIONS = ("wav", "ogg", "caf", "m4a", "mp3", "flac", "opus", "webm")


def next_segment_file(session_dir: Path, base: str, ext: str = "wav") -> str:
    """``base.wav``, then ``base-002.wav``, ... never reusing a name, even after
    a finished segment was transcoded to another extension."""
    n = 1
    while True:
        stem = base if n == 1 else f"{base}-{n:03d}"
        if not any(os.path.lexists(session_dir / f"{stem}.{e}") for e in AUDIO_EXTENSIONS):
            return f"{stem}.{ext}"
        n += 1
