"""Export the library as a zip (docs/quill-0.2.md section 5.5).

``GET /api/v1/export?since=<date>`` streams one folder per finished meeting:
``notes.md``, ``transcript.md``, ``transcript.json``, ``meta.json`` (and
``user-notes.md`` when there are user notes). The zip is produced while it is
sent, one file at a time, so a large library never sits in memory.

Published notes come from the committed meeting row. Other files are copied
from the session directory or made from the database when missing.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from .. import transcripts
from ..api.deps import get_state, require_auth
from ..meetings import date_bound
from ..state import AppState
from ..util import slug, utcnow

BATCH = 50
COPY_CHUNK = 64 * 1024

router = APIRouter(prefix="/api/v1/export", tags=["export"], dependencies=[Depends(require_auth)])


class _Sink(io.RawIOBase):
    """What ZipFile writes into: it only collects bytes, and the caller drains them after each step.

    Not seekable, so ZipFile writes data descriptors instead of going back to fix headers.
    """

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def drain(self) -> Iterator[bytes]:
        chunks, self._chunks = self._chunks, []
        if chunks:
            yield b"".join(chunks)


def _stamp(value: str | None) -> tuple[int, int, int, int, int, int]:
    """ZipInfo wants 1980 or later."""
    try:
        dt = datetime.fromisoformat((value or "").replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        dt = utcnow()
    dt = max(dt, datetime(1980, 1, 1, tzinfo=timezone.utc))
    return (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)


def _file_chunks(path: Path) -> Iterator[bytes]:
    with open(path, "rb") as fh:
        while chunk := fh.read(COPY_CHUNK):
            yield chunk


def _add(zf: zipfile.ZipFile, sink: _Sink, name: str, when: str | None, chunks: Iterable[bytes]) -> Iterator[bytes]:
    info = zipfile.ZipInfo(name, _stamp(when))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    with zf.open(info, "w") as dest:
        for chunk in chunks:
            dest.write(chunk)
            yield from sink.drain()
    yield from sink.drain()


def _meeting_ids(state: AppState, since: str | None) -> Iterator[str]:
    """Ids of finished meetings, oldest first, read a batch at a time."""
    ts = "COALESCE(started_at, created_at)"
    after = ("", "")
    while True:
        rows = state.db.query(
            f"SELECT id, {ts} AS ts FROM meetings WHERE status='ready' AND {ts} >= ? AND ({ts}, id) > (?, ?) "
            f"ORDER BY {ts}, id LIMIT ?",
            (since or "", after[0], after[1], BATCH),
        )
        for row in rows:
            yield row["id"]
        if len(rows) < BATCH:
            return
        after = (rows[-1]["ts"], rows[-1]["id"])


def _folder(row: dict[str, Any]) -> str:
    day = (row["started_at"] or row["created_at"])[:10]
    title = re.sub(r"\.{2,}", "-", slug(row["title"], "meeting"))  # slug keeps dots; ".." has no business in a path
    return f"{day}-{title}-{row['id']}"


def _meeting_files(state: AppState, row: dict[str, Any]) -> Iterator[tuple[str, Iterable[bytes]]]:
    """(file name, content chunks) for one meeting. Stored session files first, then the database."""
    directory = state.meetings.session_path(row)

    def stored(name: str) -> Path | None:
        path = directory / name
        return path if path.is_file() else None

    # The session mirror can be ahead of SQLite during a save or after a crash.
    if row["ai_notes_md"]:
        yield "notes.md", [row["ai_notes_md"].encode()]
    if path := stored("user-notes.md"):
        yield "user-notes.md", _file_chunks(path)
    elif row["user_notes_md"]:
        yield "user-notes.md", [row["user_notes_md"].encode()]

    engine, model = row["engine"] or "", row["model"] or ""
    segments: list[dict[str, Any]] | None = None  # read only when a transcript file has to be made

    def db_segments() -> list[dict[str, Any]]:
        nonlocal segments
        if segments is None:
            segments = state.meetings.segments(row["id"])
        return segments

    if path := stored("transcript.md"):
        yield "transcript.md", _file_chunks(path)
    else:
        text = transcripts.render_md(row["title"], engine, model, db_segments(), row["capture_status"])
        yield "transcript.md", [text.encode()]
    if path := stored("transcript.json"):
        yield "transcript.json", _file_chunks(path)
    else:
        doc = transcripts.canonical_json(db_segments(), engine, model, row["updated_at"])
        yield "transcript.json", [json.dumps(doc, indent=2, ensure_ascii=False).encode()]

    recording = None
    if path := stored("meta.json"):
        try:
            recording = json.loads(path.read_text())
        except (OSError, ValueError):
            recording = None
    meta = state.meetings.view(row)
    meta.update(recording=recording)
    yield "meta.json", [json.dumps(meta, indent=2, ensure_ascii=False).encode()]


def stream_export(state: AppState, since: str | None) -> Iterator[bytes]:
    """The zip, in pieces. Each meeting is read when its turn comes."""
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED) as zf:
        for meeting_id in _meeting_ids(state, since):
            row = state.meetings.row(meeting_id)
            if row is None:  # deleted while the export ran
                continue
            folder = _folder(row)
            for name, chunks in _meeting_files(state, row):
                # A file that vanishes mid-copy raises and cuts the response short: better than a zip that only looks complete.
                yield from _add(zf, sink, f"{folder}/{name}", row["updated_at"], chunks)
    yield from sink.drain()  # the central directory, written when the zip closes


@router.get("")
def export(
    since: str | None = Query(None, description="only meetings that started on or after this date"),
    state: AppState = Depends(get_state),
) -> StreamingResponse:
    bound = date_bound(since) if since else None
    filename = f"quill-export-{utcnow():%Y%m%d}.zip"
    return StreamingResponse(
        stream_export(state, bound),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )
