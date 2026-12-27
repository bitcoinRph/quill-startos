"""Meeting records: lifecycle, segments, tracks, notes, and the session files.

The database is the source of truth; ``transcript.json``/``.md``, ``meta.json``
and the notes files are written beside the audio so a session directory stays a
self-contained, desktop-compatible artifact.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import transcripts
from .config import Config
from .db import Database, fts_query
from .errors import ApiError, bad_request, conflict, not_found
from .events import EventBus
from .features import notecheck
from .features._note_repair import remaining_repairs
from .folders import Folders
from .hooks import Hooks
from .storage import create_session_dir, remove_session_dir, write_meta
from .util import atomic_write, atomic_write_json, iso, new_id, normalize_id, normalize_iso, parse_iso, utcnow
from .webhooks import Webhooks

log = logging.getLogger("quill.meetings")

STATUSES = ("scheduled", "live", "processing", "ready", "failed")
SOURCES = ("bot", "browser", "upload", "import", "api")
SORT_TS = "COALESCE(m.started_at, m.created_at)"

Row = dict[str, Any]
REVIEW_NOTICE = "Unpublished AI draft waiting for review in Quill. Ask the person to sign in and review it there."


def _named_turns(old: list[Row], recognized: list[Row], mixed: set[str]) -> list[Row]:
    """Only the audio job supplies provisional names. Match within a track, never by seq.

    Diarization may have cut one utterance into several turns. Reuse those
    cuts only if the outer bounds, filtered text and every timed word agree.
    """
    tracks = defaultdict(list)
    for turn in old:
        if turn['track_id'] in mixed:
            tracks[turn['track_id']].append(turn)
    positions = defaultdict(int)
    result = []
    for item in recognized:
        tid = item.get('track_id', '')
        turns = tracks[tid]
        first = positions[tid]
        while first < len(turns) and turns[first]['start_ms'] < item['start_ms']:
            first += 1
        end = first
        while end < len(turns) and turns[end]['end_ms'] <= item['end_ms']:
            end += 1
            if turns[end-1]['end_ms'] == item['end_ms']:
                break
        parts = turns[first:end]
        if (parts and parts[0]['start_ms'] == item['start_ms'] and parts[-1]['end_ms'] == item['end_ms']
                and all(a['words'] and b['words'] and a['end_ms'] == a['words'][-1]['e']
                        and b['start_ms'] == b['words'][0]['s'] for a, b in zip(parts, parts[1:]))
                and ' '.join(p['text'] for p in parts) == item['text']
                and [w for p in parts for w in p['words'] or []] == (item.get('words') or [])):
            result.extend(parts)
        else:
            result.append(item)
        positions[tid] = end
    return sorted(result, key=lambda s: (s['start_ms'], s['end_ms']))


def normalize_attendees(value: Sequence[Any] | None) -> list[dict[str, str]]:
    """Accept names, emails or ``{name, email}`` objects; store ``{name, email}``."""
    out: list[dict[str, str]] = []
    for item in value or []:
        if isinstance(item, dict):
            name, email = str(item.get("name") or ""), str(item.get("email") or "")
        else:
            text = str(item).strip()
            name, email = ("", text) if "@" in text and " " not in text else (text, "")
        if name or email:
            out.append({"name": name, "email": email})
    return out


def encode_cursor(*parts: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(parts)).encode()).decode().rstrip("=")


def decode_cursor(cursor: str, arity: int) -> list[Any]:
    try:
        parts = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if isinstance(parts, list) and len(parts) == arity:
            return parts
    except ValueError:
        pass
    raise bad_request("invalid cursor", "bad_cursor")


def date_bound(value: str) -> str:
    try:
        return normalize_iso(value)
    except ValueError as exc:
        raise bad_request(f"invalid date: {value!r}") from exc


class MeetingService:
    def __init__(
        self, config: Config, db: Database, bus: EventBus, webhooks: Webhooks, folders: Folders
    ) -> None:
        self.config = config
        self.db = db
        db.apply('call_parts_001', '''
            CREATE TABLE call_parts (
                previous TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
                following TEXT NOT NULL UNIQUE REFERENCES meetings(id) ON DELETE CASCADE
            );
        ''')
        db.apply('replay_tails_001', 'ALTER TABLE meetings ADD COLUMN replay_tails TEXT;')
        self.bus = bus
        self.webhooks = webhooks
        self.folders = folders
        try:
            self.zone = ZoneInfo(config.extra('TIMEZONE').strip() or 'UTC')
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError('QUILL_TIMEZONE must be an IANA time zone, such as America/Chicago') from None
        self.note_context: Callable[[str], list[str]] = lambda mid: []
        self._scan_key = None
        self._scanned: dict[str, notecheck.Facts] = {}
        # Set by the app. Features react to events and filter text through it.
        self.hooks: Hooks | None = None
        # Set by the app: runs after a transcript becomes ready (auto notes).
        self.after_ready: Callable[[str], Awaitable[None]] | None = None
        self._background: set[asyncio.Task] = set()

    # --- lookup ---

    def row(self, meeting_id: str) -> Row | None:
        cid = normalize_id(meeting_id, "not")
        return self.db.one("SELECT * FROM meetings WHERE id=?", (cid,)) if cid else None

    def require(self, meeting_id: str) -> Row:
        row = self.row(meeting_id)
        if row is None:
            raise not_found("meeting")
        return row

    def session_path(self, row: Row) -> Path:
        return self.config.sessions_dir / row["session_dir"]

    # --- create / update / delete ---

    def create(
        self,
        title: str | None = None,
        source: str = "api",
        attendees: Sequence[Any] | None = None,
        calendar_url: str | None = None,
        started_at: str | None = None,
        *, fallback_title: str = "",
    ) -> Row:
        if source not in SOURCES:
            raise bad_request(f"source must be one of {', '.join(SOURCES)}")
        now = utcnow()
        meeting_id = new_id("not")
        directory = create_session_dir(self.config.sessions_dir, now, meeting_id)
        self.db.execute(
            "INSERT INTO meetings(id, title, status, source, started_at, session_dir, created_at, updated_at, "
            "calendar_url, attendees_json, default_title) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                meeting_id,
                (title or "").strip() or fallback_title or f"Meeting {now.strftime('%Y-%m-%d %H:%M')}",
                "scheduled",
                source,
                started_at,
                directory.name,
                iso(now),
                iso(now),
                calendar_url,
                json.dumps(normalize_attendees(attendees)),
                not (title or "").strip(),
            ),
        )
        return self.require(meeting_id)

    def continue_browser(self, previous: str, run: str, title: str | None, fallback: str) -> Row:
        with self.db.transaction():
            old = self.require(previous)
            mid = old['id']
            owner = self.db.scalar('SELECT run_id FROM browser_recorders WHERE meeting_id=?', (mid,))
            if old['source'] != 'browser' or old['capture_end'] != 'expired' or (owner and owner != run):
                raise conflict('Only the original recorder can continue an expired call.')
            following = self.db.scalar('SELECT following FROM call_parts WHERE previous=?', (mid,))
            if following:  # a lost response must not create an extra part
                return self.require(following)
            row = self.create(title, 'browser', fallback_title=fallback)
            self.db.execute('INSERT INTO call_parts VALUES (?, ?)', (mid, row['id']))
            if owner:
                self.db.execute('INSERT INTO browser_recorders VALUES (?, ?)', (row['id'], owner))
            return row

    @staticmethod
    def gaps(row: Row, *, pending: bool = True) -> list[Row]:
        """Disk coverage includes missing tails. Only permanent holes are public."""
        value = json.loads(row['capture_gap']) if row.get('capture_gap') else []
        gaps = [value] if isinstance(value, dict) else value  # older calls have one object
        if pending and row.get('replay_tails'):
            for tid, tail in json.loads(row['replay_tails']).items():
                gaps.append({'track': tid, 'at_ms': tail['at_ms']})
            gaps.sort(key=lambda g: g['at_ms'])
        return gaps

    @staticmethod
    def capture_status(row: Row) -> str | None:
        if row['status'] == 'live' and row.get('replay_tails') and not row.get('capture_gap'):
            return 'recovered'
        return row['capture_status']

    def record_gap(self, mid: str, gap: Row) -> None:
        with self.db.transaction():
            gaps = self.gaps(self.require(mid), pending=False)
            if gap not in gaps:
                gaps.append(gap)
                gaps.sort(key=lambda g: g['at_ms'])
                self.db.execute("UPDATE meetings SET capture_gap=?,capture_status='incomplete' WHERE id=?",
                                (json.dumps(gaps), mid))

    @staticmethod
    def advance_replay(tails: dict[str, Row], tid: str, piece: Row) -> None:
        if piece['first_sample'] + piece['frames_written'] >= tails[tid]['confirmed']:
            del tails[tid]
        else:
            # A whole file may be missing after a pause. The preceding
            # piece's end then predates the start of the missing sound.
            tails[tid]['at_ms'] = max(tails[tid]['at_ms'], piece['end_offset_ms'])

    def save_replay_tails(self, mid: str, tails: dict[str, Row]) -> None:
        # Keep the disk diagnosis separate from capture_gap until Stop.
        self.db.execute("UPDATE meetings SET replay_tails=?, capture_status=CASE WHEN capture_gap IS NULL "
                        "THEN ? ELSE 'incomplete' END WHERE id=?",
                        (json.dumps(tails) if tails else None, 'incomplete' if tails else 'recovered', mid))

    def update(self, meeting_id: str, **fields: Any) -> Row:
        row = self.require(meeting_id)
        sets: dict[str, Any] = {}
        if fields.get("title") is not None:
            title = str(fields["title"]).strip()
            if not title:
                raise bad_request("title cannot be empty")
            sets["title"] = title
            sets["default_title"] = 0
            sets["notes_revision"] = new_id("rev")
        if fields.get("user_notes_md") is not None:
            sets["user_notes_md"] = str(fields["user_notes_md"])
            sets["notes_revision"] = new_id("rev")
        if fields.get("attendees") is not None:
            sets["attendees_json"] = json.dumps(normalize_attendees(fields["attendees"]))
            sets["notes_revision"] = new_id("rev")
        if fields.get("calendar_url") is not None:
            sets["calendar_url"] = fields["calendar_url"]
        if sets:
            self._set(row["id"], sets)
            if "user_notes_md" in sets:
                atomic_write(self.session_path(row) / "user-notes.md", sets["user_notes_md"])
            if row["status"] == "ready":
                self.write_files(row["id"])
        return self.require(row["id"])

    def _set(self, meeting_id: str, sets: dict[str, Any]) -> None:
        sets = {**sets, "updated_at": iso()}
        cols = ", ".join(f"{k}=?" for k in sets)
        self.db.execute(f"UPDATE meetings SET {cols} WHERE id=?", (*sets.values(), meeting_id))

    def delete(self, meeting_id: str, *, protect_draft: bool = False) -> None:
        row = self.require(meeting_id)
        with self.db.transaction():
            if protect_draft and self.has_draft(row['id']):
                raise ApiError(401, 'session_required', REVIEW_NOTICE)
            self.db.execute("DELETE FROM meetings WHERE id=?", (row["id"],))
            self._scanned.clear()
        remove_session_dir(self.session_path(row), self.config.sessions_dir)
        if self.hooks is not None:
            self.hooks.emit("meeting.deleted", row["id"])

    def rename_speakers(self, meeting_id: str, mapping: dict[str, str]) -> Row:
        row = self.require(meeting_id)
        clean = {k: v.strip() for k, v in mapping.items() if isinstance(v, str) and v.strip()}
        with self.db.transaction():
            for old, new in clean.items():
                self.db.execute("UPDATE segments SET speaker=? WHERE meeting_id=? AND speaker=?", (new, row["id"], old))
                self.db.execute(
                    "UPDATE tracks SET speaker=CASE WHEN speaker=? THEN ? ELSE speaker END, "
                    "label=CASE WHEN label=? THEN ? ELSE label END WHERE meeting_id=?",
                    (old, new, old, new, row["id"]),
                )
            self._set(row["id"], {"notes_revision": new_id("rev")})
            self.speakers_changed(row['id'])
        if row["status"] == "ready":
            self.write_files(row["id"])
        return self.require(row["id"])

    # --- listing ---

    def list_meetings(
        self,
        *,
        q: str | None = None,
        status: str | Sequence[str] | None = None,
        source: str | None = None,
        folder_id: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
        updated_after: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[Row], str | None]:
        where, params = ["1=1"], []
        if q and q.strip():
            fts = fts_query(q)
            like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clause = " OR ".join(f"m.{field} LIKE ? ESCAPE '\\'" for field in ('title', 'ai_notes_md', 'user_notes_md'))
            params.extend([like] * 3)
            if fts:
                clause += (
                    " OR m.id IN (SELECT s.meeting_id FROM segments s WHERE s.id IN "
                    "(SELECT rowid FROM segments_fts WHERE segments_fts MATCH ?))"
                )
                params.append(fts)
            where.append(f"({clause})")
        if status:
            statuses = [status] if isinstance(status, str) else list(status)
            where.append(f"m.status IN ({','.join('?' * len(statuses))})")
            params += statuses
        if source:
            where.append("m.source=?")
            params.append(source)
        if folder_id:
            folder = self.folders.require(folder_id)
            ids = sorted(self.folders.descendants(folder["id"]))
            where.append(
                f"m.id IN (SELECT meeting_id FROM meeting_folders WHERE folder_id IN ({','.join('?' * len(ids))}))"
            )
            params += ids
        if created_after:
            where.append(f"{SORT_TS} > ?")
            params.append(date_bound(created_after))
        if created_before:
            where.append(f"{SORT_TS} < ?")
            params.append(date_bound(created_before))
        if updated_after:
            where.append("m.updated_at > ?")
            params.append(date_bound(updated_after))
        if cursor:
            ts, last_id = decode_cursor(cursor, 2)
            where.append(f"({SORT_TS} < ? OR ({SORT_TS} = ? AND m.id < ?))")
            params += [ts, ts, last_id]
        rows = self.db.query(
            f"SELECT m.*, {SORT_TS} AS sort_ts FROM meetings m WHERE {' AND '.join(where)} "
            f"ORDER BY {SORT_TS} DESC, m.id DESC LIMIT ?",
            (*params, limit + 1),
        )
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (encode_cursor(rows[-1]["sort_ts"], rows[-1]["id"]) if more and rows else None)

    # --- views ---

    def speakers(self, meeting_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT speaker FROM segments WHERE meeting_id=? GROUP BY speaker ORDER BY MIN(start_ms)", (meeting_id,)
        )
        return [r["speaker"] for r in rows]

    def speaker_stats(self, meeting_id: str) -> list[Row]:
        """Per speaker: talk time, segment count and (filled in by the speakers feature) the stored voice."""
        rows = self.db.query(
            "SELECT speaker, SUM(end_ms - start_ms) AS talk_ms, COUNT(*) AS segments FROM segments "
            "WHERE meeting_id=? GROUP BY speaker ORDER BY MIN(start_ms)",
            (meeting_id,),
        )
        stats = [
            {"speaker": r["speaker"], "talk_ms": r["talk_ms"], "segments": r["segments"], "voice_id": None} for r in rows
        ]
        return self.hooks.filter("speaker_stats", stats, meeting_id) if self.hooks is not None else stats

    def view(self, row: Row, include: Sequence[str] = (), *, stats: bool = False) -> Row:
        """``stats`` adds ``speaker_stats``: two more queries, so lists leave it out."""
        out: Row = {
            "id": row["id"],
            "title": row["title"],
            "status": row["status"],
            "source": row["source"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "duration_ms": row["duration_ms"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "calendar_url": row["calendar_url"],
            "attendees": json.loads(row["attendees_json"]),
            "speakers": self.speakers(row["id"]),
            "folder_ids": [f["id"] for f in self.folders.of_meeting(row["id"])],
            "has_user_notes": bool(row["user_notes_md"]),
            "has_ai_notes": bool(row["ai_notes_md"]),
            "ai_notes_source": row["ai_notes_source"],
            "engine": row["engine"],
            "model": row["model"],
            "capture_status": self.capture_status(row),
            "error": row["error"],
        }
        if row['source'] == 'browser':
            for link in self.db.query('SELECT * FROM call_parts WHERE previous=? OR following=?', (row['id'], row['id'])):
                if link['previous'] == row['id']:
                    out['continued_in'] = link['following']
                else:
                    out['continued_from'] = link['previous']
        if gaps := self.gaps(row, pending=False):
            out['capture_gaps'] = gaps
            out['capture_gap'] = gaps[0]
        if row.get("capture_end") == "expired":
            out["capture_end"] = "expired"
        if stats:
            out["speaker_stats"] = self.speaker_stats(row["id"])
        if "notes" in include:
            out["user_notes_md"] = row["user_notes_md"]
            out["ai_notes_md"] = row["ai_notes_md"]
        if "tracks" in include:
            out["tracks"] = self.tracks(row["id"])
            out['has_audio'] = any((self.session_path(row) / segment['file']).is_file()
                                   for track in out['tracks'] for segment in track['segments'])
        if "transcript" in include:
            out["transcript"] = self.segments(row["id"], with_words="words" in include)
        return out

    # --- tracks ---

    @staticmethod
    def _track(r: Row) -> Row:
        return {
            "id": r["id"],
            "kind": r["kind"],
            "speaker": r["speaker"],
            "label": r["label"],
            "participant_id": r["participant_id"],
            "status": r["status"],
            "started_offset_ms": r["started_offset_ms"],
            "ended_offset_ms": r["ended_offset_ms"],
            "segments": json.loads(r["segments_json"]),
        }

    def tracks(self, meeting_id: str) -> list[Row]:
        rows = self.db.query(
            "SELECT * FROM tracks WHERE meeting_id=? ORDER BY started_offset_ms, id", (meeting_id,)
        )
        return [self._track(r) for r in rows]

    def upsert_track(
        self,
        meeting_id: str,
        track_id: str,
        *,
        kind: str,
        speaker: str,
        label: str | None,
        participant_id: str | None,
        offset_ms: int,
        segment: dict[str, Any],
    ) -> None:
        """Create the track, or append a segment file when a participant rejoins."""
        with self.db.transaction():
            existing = self.db.one("SELECT segments_json FROM tracks WHERE meeting_id=? AND id=?", (meeting_id, track_id))
            if existing is None:
                self.db.execute(
                    "INSERT INTO tracks(meeting_id, id, kind, speaker, label, participant_id, status, "
                    "started_offset_ms, segments_json) VALUES (?,?,?,?,?,?,?,?,?)",
                    (meeting_id, track_id, kind, speaker, label, participant_id, "live", offset_ms, json.dumps([segment])),
                )
            else:
                files = json.loads(existing["segments_json"]) + [segment]
                self.db.execute(
                    "UPDATE tracks SET status='live', speaker=?, label=?, segments_json=? WHERE meeting_id=? AND id=?",
                    (speaker, label, json.dumps(files), meeting_id, track_id),
                )

    def save_track_segments(
        self, meeting_id: str, track_id: str, segments: list[dict[str, Any]], status: str, ended_ms: int | None
    ) -> None:
        self.db.execute(
            "UPDATE tracks SET segments_json=?, status=?, ended_offset_ms=COALESCE(?, ended_offset_ms) "
            "WHERE meeting_id=? AND id=?",
            (json.dumps(segments), status, ended_ms, meeting_id, track_id),
        )

    def update_track_identity(self, meeting_id: str, track_id: str, speaker: str, label: str | None) -> None:
        self.db.execute(
            "UPDATE tracks SET speaker=?, label=? WHERE meeting_id=? AND id=?", (speaker, label, meeting_id, track_id)
        )

    def add_uploaded_track(self, meeting_id: str, track_id: str, speaker: str, file: str, kind: str = "upload") -> None:
        segment = {
            "file": file, "start_offset_ms": 0, "end_offset_ms": 0,
            "frames_written": 0, "sample_rate_hz": 16000, "channels": 1,
        }  # fmt: skip
        self.upsert_track(
            meeting_id, track_id, kind=kind, speaker=speaker, label=None, participant_id=None,
            offset_ms=0, segment=segment,
        )  # fmt: skip
        self.db.execute("UPDATE tracks SET status='complete' WHERE meeting_id=? AND id=?", (meeting_id, track_id))

    # --- segments ---

    @staticmethod
    def _segment(r: Row) -> Row:
        return {
            "seq": r["seq"],
            "track_id": r["track_id"],
            "speaker": r["speaker"],
            "start_ms": r["start_ms"],
            "end_ms": r["end_ms"],
            "text": r["text"],
            "words": json.loads(r["words_json"]) if r.get("words_json") else None,
        }

    def segments(
        self,
        meeting_id: str,
        *,
        since_seq: int | None = None,
        by_seq: bool = False,
        start_ms: int | None = None,
        end_ms: int | None = None,
        with_words: bool = True,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Row]:
        """Transcript segments. ``start_ms``/``end_ms`` select segments overlapping the window.

        Filters and paging run in SQL, and word timings (most of a transcript's
        bytes) are read only when asked for, so a page of a long meeting costs
        a page, not the whole transcript.
        """
        cols = "seq, track_id, speaker, start_ms, end_ms, text" + (", words_json" if with_words else "")
        where, params = ["meeting_id=?", "seq>?"], [meeting_id, since_seq or 0]
        if start_ms is not None:
            where.append("end_ms>?")
            params.append(start_ms)
        if end_ms is not None:
            where.append("start_ms<?")
            params.append(end_ms)
        sql = f"SELECT {cols} FROM segments WHERE {' AND '.join(where)} ORDER BY {'seq' if by_seq else 'start_ms, seq'}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params += [limit, max(0, offset)]
        return [self._segment(r) for r in self.db.query(sql, params)]

    def segment_count(self, meeting_id: str) -> int:
        return self.db.scalar("SELECT COUNT(*) FROM segments WHERE meeting_id=?", (meeting_id,))

    def add_segment(
        self,
        meeting_id: str,
        *,
        track_id: str,
        speaker: str,
        start_ms: int,
        end_ms: int,
        text: str,
        words: list[dict[str, Any]] | None,
    ) -> Row:
        if self.hooks is not None:
            text = self.hooks.filter("segment.text", text, meeting_id)
        with self.db.transaction():
            seq = self.db.scalar("SELECT COALESCE(MAX(seq), 0) + 1 FROM segments WHERE meeting_id=?", (meeting_id,))
            self.db.execute(
                "INSERT INTO segments(meeting_id, track_id, seq, speaker, start_ms, end_ms, text, words_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (meeting_id, track_id, seq, speaker, start_ms, end_ms, text, json.dumps(words) if words else None),
            )
        segment = {
            "seq": seq, "track_id": track_id, "speaker": speaker,
            "start_ms": start_ms, "end_ms": end_ms, "text": text, "words": words,
        }  # fmt: skip
        if self.hooks is not None:
            self.hooks.emit("segment.added", meeting_id, segment)
        return segment

    def replace_segments(self, meeting_id: str, items: Sequence[Row], *, filter_text: bool = True,
                         from_audio: bool = False) -> None:
        """Replace the transcript, numbering ``seq`` in time order.

        ``filter_text=False`` stores the text as given (an imported transcript
        that another Quill already finished).
        """
        ordered = sorted(items, key=lambda s: (s["start_ms"], s["end_ms"]))
        if self.hooks is not None and filter_text:
            ordered = [{**s, "text": self.hooks.filter("segment.text", s["text"], meeting_id)} for s in ordered]
        def evidence(s: Row) -> tuple:
            words = tuple((w.get('w'), w.get('s'), w.get('e')) for w in s.get('words') or [])
            return s['start_ms'], s['end_ms'], s['speaker'], s['text'], words

        with self.db.transaction():
            self.inputs_changed(meeting_id)
            # Compare after vocabulary filters, ignoring sequence and track
            # identifiers. An import's first transcript accompanies its draft.
            reviewing = self.has_draft(meeting_id)
            if reviewing or from_audio:
                old = sorted(self.segments(meeting_id), key=lambda s: (s['start_ms'], s['end_ms']))
                if from_audio and old:
                    mixed = {t['id'] for t in self.tracks(meeting_id) if t['kind'] in transcripts.MIXED_KINDS}
                    ordered = _named_turns(old, ordered, mixed)
                if reviewing and old and (len(old) != len(ordered) or any(
                        evidence(a) != evidence(b) for a, b in zip(old, ordered))):
                    self.db.execute('UPDATE note_drafts SET stale=1 WHERE meeting_id=?', (meeting_id,))
            self.db.execute("DELETE FROM segments WHERE meeting_id=?", (meeting_id,))
            for seq, s in enumerate(ordered, start=1):
                words = s.get("words")
                self.db.execute(
                    "INSERT INTO segments(meeting_id, track_id, seq, speaker, start_ms, end_ms, text, words_json) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (meeting_id, s.get("track_id", ""), seq, s["speaker"], s["start_ms"], s["end_ms"], s["text"],
                     json.dumps(words) if words else None),
                )  # fmt: skip

    # --- status / completion ---

    def set_status(self, meeting_id: str, status: str, *, error: str | None = None, lag_ms: int = 0) -> None:
        sets: Row = {"status": status, "error": error}
        row = self.require(meeting_id)
        if status == "live" and not row["started_at"]:
            sets["started_at"] = iso()
        self._set(row["id"], sets)
        self.bus.publish(row["id"], {"type": "status", "status": status, "lag_ms": lag_ms})

    def event_data(self, row: Row, **extra: Any) -> Row:
        base = {"meeting_id": row["id"], "title": row["title"], "status": row["status"], "source": row["source"]}
        if self.config.public_url:
            base["url"] = f"{self.config.public_url}/#/meetings/{row['id']}"
        return {**base, **extra}

    def emit(self, event: str, meeting_id: str, *, first_notes: bool = False, **extra: Any) -> None:
        row = self.require(meeting_id)
        self.webhooks.emit(event, row["id"], self.event_data(row, **extra), first_notes=first_notes)
        if self.hooks is not None:
            if event == "notes.ready":
                self.hooks.emit(event, row["id"], first_notes=first_notes, **extra)
            else:
                self.hooks.emit(event, row["id"])

    def complete(
        self,
        meeting_id: str,
        *,
        engine: str,
        model: str,
        duration_ms: int | None = None,
        capture_status: str | None = None,
    ) -> None:
        """Transcript is final: write the session files, mark ready, notify."""
        row = self.require(meeting_id)
        if duration_ms is None:
            duration_ms = self.db.scalar("SELECT COALESCE(MAX(end_ms), 0) FROM segments WHERE meeting_id=?", (row["id"],))
        now = iso()
        # A reader must never see ready without the corresponding pending job.
        with self.db.transaction():
            self._set(row['id'], {
                "status": "ready", "error": None, "engine": engine, "model": model,
                "duration_ms": duration_ms,
                "started_at": row["started_at"] or row["created_at"],
                "ended_at": row["ended_at"] or now,
                "capture_status": capture_status or row["capture_status"] or "complete",
            })
            if self.config.auto_notes and self.config.llm_enabled and self.after_ready:
                self.db.execute(
                    "INSERT OR REPLACE INTO note_jobs(meeting_id,state,since) "
                    "SELECT id,'waiting',? FROM meetings WHERE id=? AND ai_notes_md='' "
                    "AND NOT EXISTS (SELECT 1 FROM note_drafts WHERE meeting_id=meetings.id) "
                    "AND NOT EXISTS (SELECT 1 FROM note_jobs WHERE meeting_id=meetings.id AND state='writing')",
                    (now, row['id']),
                )
        self.write_files(row["id"])
        self.bus.publish(row["id"], {"type": "status", "status": "ready", "lag_ms": 0})
        self.emit("transcript.ready", row["id"])
        if self.after_ready is not None:
            self._spawn(lambda: self.after_ready(row["id"]))  # type: ignore[misc]

    def fail(self, meeting_id: str, error: str) -> None:
        self.set_status(meeting_id, "failed", error=error)

    def _spawn(self, make: Callable[[], Awaitable[None]]) -> None:
        """Start a background task on the app loop; safe from sync endpoint threads."""

        def start() -> None:
            task = asyncio.get_running_loop().create_task(make())  # type: ignore[arg-type]
            self._background.add(task)
            task.add_done_callback(self._background.discard)

        self.bus.run_on_loop(start)

    async def drain_background(self) -> None:
        await asyncio.gather(*self._background, return_exceptions=True)

    # --- files ---

    def write_files(self, meeting_id: str) -> None:
        """(Re)write transcript.json/md, meta.json and the notes files atomically."""
        row = self.require(meeting_id)
        directory = self.session_path(row)
        segs = self.segments(row["id"])
        engine, model = row["engine"] or "", row["model"] or ""
        doc = transcripts.canonical_json(segs, engine, model, row["updated_at"])
        atomic_write_json(directory / "transcript.json", doc)
        atomic_write(
            directory / "transcript.md",
            transcripts.render_md(row["title"], engine, model, segs, row["capture_status"]),
        )
        tracks = [
            {**t, "capture_status": "complete" if t["status"] in ("live", "complete") else t["status"]}
            for t in self.tracks(row["id"])
        ]
        write_meta(
            directory,
            started=row["started_at"],
            ended=row["ended_at"],
            duration_ms=row["duration_ms"],
            status=row["capture_status"] or "complete",
            tracks=tracks,
        )
        if row["ai_notes_md"]:
            self._sync_published_file(row["id"])
        if row["user_notes_md"]:
            atomic_write(directory / "user-notes.md", row["user_notes_md"])

    # --- notes ---

    def _sync_published_file(self, meeting_id: str) -> None:
        # A transcript rewrite can overlap a review. Re-read under the same
        # lock as publication so an older snapshot can't overwrite the file.
        with self.db.transaction():
            row = self.row(meeting_id)
            if row is None:
                return
            path = self.session_path(row) / "notes.md"
            if row["ai_notes_md"]:
                atomic_write(path, row["ai_notes_md"])
            else:
                path.unlink(missing_ok=True)

    def inputs_changed(self, meeting_id: str) -> None:
        self.db.execute("UPDATE meetings SET notes_revision=? WHERE id=?", (new_id("rev"), meeting_id))

    def _review_changed(self, meeting_id: str) -> None:
        # Consume the job atomically with a successful draft. An intervening review,
        # even create-then-discard, also ends permission to retry an older job.
        self.inputs_changed(meeting_id)
        self.db.execute('DELETE FROM note_jobs WHERE meeting_id=?', (meeting_id,))

    def has_draft(self, meeting_id: str) -> bool:
        return bool(self.db.scalar('SELECT 1 FROM note_drafts WHERE meeting_id=?', (meeting_id,)))

    def speakers_changed(self, mid: str) -> None:
        """Recheck actual name decisions under the writer's lock, not ASR defaults.

        A new owner warning must reach even a reviewer with an older tab open.
        Don't invalidate a review just because an already flagged, unchecked
        line still has the same issue under a different display name.
        """
        old = self.db.one('SELECT * FROM note_drafts WHERE meeting_id=? AND stale=0', (mid,))
        if not old:
            return
        text = old['markdown']
        warnings = json.loads(old['warnings_json'])
        repairs = remaining_repairs(text, text, warnings)
        _, issues, omitted = self._check_draft(self.require(mid), text, repairs, old['digest_md'], fresh=False)
        result = json.loads(omitted)
        checked = json.loads(old['checked_json'])
        previous = json.loads(old['omissions_json'])
        updated = json.loads(issues)

        # The key includes the next two turns. A new name there need not
        # reopen an unchanged flag. Never carry a check to a new warning.
        def by_line(items):
            groups = defaultdict(list)
            for item in items:
                groups[str(item.get('line'))].append(item)
            return groups

        before, after = by_line(warnings), by_line(updated)
        accepted = set(checked)
        kept = sorted(key for line, key in result['review_keys'].items()
                      if previous.get('review_keys', {}).get(line) in accepted and before[line] == after[line])

        def flags(items):
            return [{k: v for k, v in w.items() if k != 'speaker'} for w in items]

        if (checked == kept and flags(warnings) == flags(updated)
                and flags(previous.get('left_out', [])) == flags(result['left_out'])
                and previous.get('left_out_more') == result['left_out_more']):
            return
        # Keep the edit token across any number of name decisions. Publication
        # and other destructive actions still require the entire version.
        version = old['version'].partition('.')[0] + '.' + new_id('spk')
        self.db.execute('UPDATE note_drafts SET version=?, warnings_json=?, omissions_json=?, checked_json=? '
                        'WHERE meeting_id=?', (version, issues, omitted, json.dumps(kept), mid))

    def note_draft(self, meeting_id: str, *, left_out_limit=notecheck.OMISSION_PAGE_SIZE) -> Row | None:
        row = self.require(meeting_id)
        draft = self.db.one("SELECT markdown, version, stale, warnings_json, checked_json, omissions_json, source, title "
                            "FROM note_drafts WHERE meeting_id=?", (row['id'],))
        if draft is None:
            return None
        draft['edit_version'], _, draft['speaker_version'] = draft['version'].partition('.')
        draft["warnings"] = json.loads(draft.pop("warnings_json"))
        draft.update(json.loads(draft.pop('omissions_json')))
        if items := draft.get('left_out'):
            draft['left_out'] = notecheck.omission_page(items, limit=left_out_limit)
            draft['left_out_more'] += len(items) - len(draft['left_out'])
        checked = json.loads(draft.pop('checked_json'))
        if checked:
            # A speaker or transcript can change without an edit to the notes.
            draft['review_keys'] = notecheck.review_keys(draft['markdown'], draft['warnings'],
                                                         self.segments(row['id'], with_words=False))
        draft['checked'] = [] if draft['stale'] else sorted(set(checked).intersection(draft['review_keys'].values()))
        if draft['title']:
            draft['keep_title'] = not row['default_title']
        return {**draft, "stale": bool(draft["stale"]), "status": "draft"}

    def notes_snapshot(self, meeting_id: str, version: str | None = None, *, require_fresh: bool = False,
                       editing: bool = False) -> Row:
        """None expects no draft. A stale draft may be replaced or discarded, not edited or published."""
        with self.db.transaction():
            row = self.require(meeting_id)
            draft = self.db.one("SELECT version, stale FROM note_drafts WHERE meeting_id=?", (row["id"],))
            if (draft["version"] if draft else None) != version:
                if version is None:
                    raise conflict(REVIEW_NOTICE, 'notes_conflict')
                if not editing or not draft or draft['version'].partition('.')[0] != version.partition('.')[0]:
                    raise conflict("Notes changed. Copy your edits before reloading the current draft.", "notes_conflict")
            if require_fresh and draft and draft["stale"]:
                raise conflict("This draft is out of date. Replace or discard it.", "notes_conflict")
            return row

    def meeting_day(self, row: Row) -> date:
        return parse_iso(row['started_at'] or row['created_at']).astimezone(self.zone).date()

    def _review_inputs(self, row):
        mid = row['id']
        segments = self.segments(mid, with_words=False)
        day = self.meeting_day(row)
        people = [a['name'] for a in json.loads(row['attendees_json'])]
        own = '\n'.join([row['title'], row['user_notes_md'], *self.note_context(mid)])
        return segments, day, people, own

    def more_omissions(self, meeting_id: str, version: str, offset: int) -> list[Row]:
        """Page the same ranked evidence that supplied the count, never a modified draft."""
        with self.db.transaction():
            row = self.notes_snapshot(meeting_id, version, require_fresh=True)
            draft = self.db.one('SELECT markdown, digest_md, omissions_json FROM note_drafts WHERE meeting_id=?',
                                (row['id'],))
            assert draft is not None
            result = json.loads(draft['omissions_json'])
            if not result.get('left_out_more'):
                return notecheck.omission_page(result.get('left_out', []), offset)
            # Older drafts only stored page one. Restore the missing tail once.
            inputs = self._review_inputs(row)
        _, full, _ = notecheck.preview(draft['markdown'], *inputs, digest=draft['digest_md'], omission_limit=None)
        items = full['left_out']
        if (items[:len(result['left_out'])] != result['left_out']
                or len(items) != len(result['left_out']) + result['left_out_more']):
            raise conflict('The list changed. Save the draft to check again.', 'notes_conflict')
        result.update(left_out=items, left_out_more=0)
        with self.db.transaction():
            self.notes_snapshot(meeting_id, version, require_fresh=True)
            self.db.execute('UPDATE note_drafts SET omissions_json=? WHERE meeting_id=?',
                            (json.dumps(result), row['id']))
        return notecheck.omission_page(items, offset)

    def _check_draft(self, row, markdown, repairs, digest, *, fresh):
        mid = row['id']
        segments, day, people, own = self._review_inputs(row)
        # Only cache the last call's parsed speech, never results. Refresh the
        # sources (including names, marks and notes) in the same transaction.
        previous = self._scanned if self._scan_key == (mid, day) else {}
        markdown, result, scanned = notecheck.preview(markdown, segments, day, people, own, digest=digest,
                                                      repairs=repairs, add_dates=fresh, previous=previous,
                                                      omission_limit=None)
        self._scanned, self._scan_key = scanned, (mid, day)
        result['review_keys'] = notecheck.review_keys(markdown, result['warnings'], segments)
        return markdown, json.dumps(result.pop('warnings')), json.dumps(result)

    def store_draft(self, snapshot: Row, markdown: str, *, warnings: list[Row] | None = None, digest: str = "",
                    source: str = 'llm', title: str = '') -> Row:
        """Compare after model I/O. Never put draft text in the session directory or event bus."""
        if not markdown.strip():
            raise bad_request("The draft cannot be empty.")
        mid = snapshot["id"]
        try:
            with self.db.transaction():
                current = self.require(mid)
                inputs = ("notes_revision", "status", "ai_notes_md", "ai_notes_source")
                if any(current[key] != snapshot[key] for key in inputs):
                    raise conflict("Notes changed during generation. Reload and try again.", "notes_conflict")
                version = new_id("drf")
                markdown, issues, omitted = self._check_draft(current, markdown, warnings or [], digest, fresh=True)
                self.db.execute(
                    "INSERT INTO note_drafts(meeting_id, version, markdown, warnings_json, omissions_json, digest_md, source, title) "
                    "VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(meeting_id) DO UPDATE SET version=excluded.version, markdown=excluded.markdown, stale=0, "
                    "omissions_json=excluded.omissions_json, checked_json='[]', "
                    "warnings_json=excluded.warnings_json, digest_md=excluded.digest_md, source=excluded.source, title=excluded.title",
                    (mid, version, markdown, issues, omitted, digest, source, title.strip()[:200]),
                )
                self._review_changed(mid)
                draft = self.note_draft(mid)
                assert draft is not None
                return draft
        except sqlite3.Error:
            raise ApiError(500, "draft_save_failed", "Could not save the draft. Check storage and try again.") from None

    def edit_draft(self, meeting_id: str, version: str, markdown: str, title: str | None = None,
                   checked: list[str] | None = None, *, left_out_limit=notecheck.OMISSION_PAGE_SIZE) -> Row:
        # Check the version and rotate it under the same write lock. Like a
        # replacement, an edit must also invalidate any model call in flight.
        if not markdown.strip():
            raise bad_request("The draft cannot be empty.")
        try:
            with self.db.transaction():
                row = self.notes_snapshot(meeting_id, version, require_fresh=True, editing=True)
                mid = row['id']
                old = self.db.one('SELECT version, markdown, warnings_json, checked_json, digest_md '
                                  'FROM note_drafts WHERE meeting_id=?', (mid,))
                assert old is not None
                _, sep, speakers = old['version'].partition('.')
                repairs = remaining_repairs(old['markdown'], markdown, json.loads(old['warnings_json']))
                _, issues, omitted = self._check_draft(row, markdown, repairs, old['digest_md'], fresh=False)
                requested = checked if checked is not None else json.loads(old['checked_json'])
                kept = sorted(set(requested).intersection(json.loads(omitted)['review_keys'].values()))
                self.db.execute('UPDATE note_drafts SET version=?, markdown=?, title=COALESCE(?,title), '
                                'warnings_json=?, omissions_json=?, checked_json=? WHERE meeting_id=?',
                                (new_id('drf') + sep + speakers, markdown, title, issues, omitted, json.dumps(kept), mid))
                self._review_changed(mid)
                draft = self.note_draft(mid, left_out_limit=left_out_limit)
                assert draft is not None
                return draft
        except sqlite3.Error:
            raise ApiError(500, "draft_save_failed", "Could not save the draft. Check storage and try again.") from None

    def discard_draft(self, meeting_id: str, version: str) -> None:
        with self.db.transaction():
            row = self.notes_snapshot(meeting_id, version)
            self.db.execute("DELETE FROM note_drafts WHERE meeting_id=?", (row["id"],))
            self._scanned.clear()
            self._review_changed(row["id"])

    def save_notes(self, meeting_id: str, markdown: str, source: str, *, title: str = "") -> Row | None:
        """Only an independent write by a signed-in user can skip the draft."""
        if source in ('llm', 'agent'):
            return self.store_draft(self.notes_snapshot(meeting_id), markdown, source=source, title=title)
        if source != 'user':
            raise bad_request("source must be agent, user or llm")
        self._publish_notes(meeting_id, markdown)
        return None

    def publish_draft(self, meeting_id: str, version: str, markdown: str, title: str | None = None) -> None:
        if not version or not markdown.strip():
            raise bad_request("Review the current draft and enter notes before saving.")
        self._publish_notes(meeting_id, markdown, version=version, title=title)

    def _publish_notes(self, meeting_id: str, markdown: str, *, version: str | None = None,
                       title: str | None = None) -> None:
        mirrored = False
        renamed = False
        source = 'user'
        try:
            with self.db.transaction():
                row = self.notes_snapshot(meeting_id, version, require_fresh=True)
                first = not row["ai_notes_md"]
                if version is not None:
                    draft = self.db.one('SELECT source, title FROM note_drafts WHERE meeting_id=?', (row['id'],))
                    assert draft is not None
                    source = draft['source']
                    suggested = (draft['title'] if title is None else title).strip()
                    if row['default_title'] and suggested:
                        self._set(row['id'], {'title': suggested, 'default_title': 0})
                        renamed = True
                    self.db.execute("DELETE FROM note_drafts WHERE meeting_id=?", (row["id"],))
                    self._scanned.clear()
                self._set(row["id"], {"ai_notes_md": markdown, "ai_notes_source": source})
                self._review_changed(row['id'])
                atomic_write(self.session_path(row) / "notes.md", markdown)
                mirrored = True
        except (OSError, sqlite3.Error):
            if mirrored:  # SQLite failed to commit after the atomic rename.
                try:
                    self._sync_published_file(meeting_id)
                except (OSError, sqlite3.Error):
                    log.error("Could not restore the published notes file after a failed commit")
            raise ApiError(500, "notes_save_failed", "Could not save notes. Check storage and try again.") from None
        # Consuming the version and updating published notes committed together.
        if renamed:
            try:
                self.write_files(row['id'])
            except OSError:
                log.error('Could not refresh the transcript title after review')
        self.bus.publish(row["id"], {"type": "notes", "source": source})
        self.emit("notes.ready", row["id"], source=source, first_notes=first)
