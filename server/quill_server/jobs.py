"""Filesystem-backed transcription queue.

The ``jobs`` table plus the session directories are the queue: after a crash,
:meth:`JobRunner.recover` re-queues interrupted work and repairs live meetings.
Browser recorders get time to rejoin before finalization. Jobs run one at a time;
the recognizer thread is the real bottleneck anyway.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import contextmanager
from typing import Any, Callable

from .asr.worker import RecognizerWorker
from .audio import SpeechCutter
from .config import Config
from .db import Database
from .errors import ApiError
from .meetings import MeetingService
from .models import ModelManager
from .offline import shift, transcribe_file
from .storage import SAMPLE_RATE, recover_piece
from .util import iso, new_id

log = logging.getLogger("quill.jobs")


class JobRunner:
    def __init__(
        self, config: Config, db: Database, meetings: MeetingService, worker: RecognizerWorker, models: ModelManager
    ) -> None:
        self.config = config
        self.db = db
        self.meetings = meetings
        self.worker = worker
        self.models = models
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self.resume_browser: Callable[[str], None] | None = None

    # --- queue ---

    def start(self) -> None:
        self.recover()
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def depth(self) -> int:
        return self.db.scalar("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')") + self.worker.pending()

    def enqueue(self, meeting_id: str, kind: str = "transcribe") -> str:
        job_id = new_id("job")
        now = iso()
        self.db.execute(
            "INSERT INTO jobs(id, meeting_id, kind, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (job_id, meeting_id, kind, "queued", now, now),
        )
        self._wake.set()
        return job_id

    def queue_transcription(self, meeting_id: str) -> None:
        """Mark the meeting `processing` and queue a pass over all its audio."""
        self.meetings.set_status(meeting_id, "processing")
        self.enqueue(meeting_id)

    def _set_job(self, job_id: str, status: str, error: str | None = None, attempts: int | None = None) -> None:
        self.db.execute(
            "UPDATE jobs SET status=?, error=?, updated_at=?, attempts=COALESCE(?, attempts) WHERE id=?",
            (status, error, iso(), attempts, job_id),
        )

    async def _loop(self) -> None:
        while not self._stopping:
            job = self.db.one("SELECT * FROM jobs WHERE status='queued' ORDER BY created_at, id LIMIT 1")
            if job is None:
                self._wake.clear()
                await self._wake.wait()
                continue
            self._set_job(job["id"], "running", attempts=job["attempts"] + 1)
            try:
                await self._transcribe(job["meeting_id"])
                self._set_job(job["id"], "done")
            except asyncio.CancelledError:
                raise
            except ApiError as exc:  # meeting vanished mid-job
                self._set_job(job["id"], "failed", exc.message)
            except Exception as exc:
                log.exception("job %s failed", job["id"])
                self._set_job(job["id"], "failed", str(exc))
                try:
                    self.meetings.fail(job["meeting_id"], f"transcription failed: {exc}")
                except ApiError:
                    pass

    # --- the work ---

    async def _transcribe(self, meeting_id: str) -> None:
        meetings = self.meetings
        row = meetings.row(meeting_id)
        if row is None:
            return
        directory = meetings.session_path(row)
        tracks = meetings.tracks(row["id"])
        items: list[dict[str, Any]] = []
        duration = 0
        transcribed = 0
        cutter: Callable[[], SpeechCutter] = lambda: SpeechCutter(self.models.vad_path, gain=self.config.input_gain)  # noqa: E731
        if not self.models.vad_ready:
            raise RuntimeError("voice-activity model is not installed yet")

        gapped = {gap['track'] for gap in meetings.gaps(row)}
        for track in tracks:
            files = []
            read: list[tuple[int, int]] = []  # the stretches of the meeting whose audio was read again
            for seg in track["segments"]:
                path = directory / seg["file"]
                if not path.is_file():
                    log.warning("missing audio %s for %s", seg["file"], row["id"])
                    files.append(seg)
                    continue
                result = await asyncio.to_thread(transcribe_file, path, self.worker, cutter)
                transcribed += 1
                offset = seg["start_offset_ms"]
                for utt in (shift(u, offset) for u in result.utterances):
                    items.append(
                        {
                            "track_id": track["id"], "speaker": track["label"] or track["speaker"],
                            "start_ms": utt.start_ms, "end_ms": utt.end_ms, "text": utt.text,
                            "words": [{"w": w.w, "s": w.s, "e": w.e} for w in utt.words] or None,
                        }
                    )  # fmt: skip
                end = offset + result.duration_ms
                duration = max(duration, end)
                read.append((offset, end))
                # Browser WAVs already have an exact replay cursor. Rounding it
                # through milliseconds would resend part of a confirmed frame.
                frames = seg["frames_written"] if row["source"] == "browser" else result.duration_ms * SAMPLE_RATE // 1000
                files.append({**seg, "end_offset_ms": end, "frames_written": frames})
            if len(read) < len(files) or track['id'] in gapped:
                # Audio that is gone (retention, a power cut) cannot be read again. Its words can only be
                # kept: the replacement of the transcript below would otherwise delete them.
                for s in meetings.segments(row["id"]):
                    middle = (s["start_ms"] + s["end_ms"]) // 2
                    if s["track_id"] == track["id"] and not any(a <= middle < b for a, b in read):
                        items.append(s)
                        duration = max(duration, s["end_ms"])
            meetings.save_track_segments(
                row["id"], track["id"], files, "complete", max((f["end_offset_ms"] for f in files), default=0)
            )
        if not tracks or not transcribed:
            meetings.fail(row["id"], "no audio files to transcribe")
            return
        meetings.replace_segments(row["id"], items, from_audio=True)
        engine = self.worker.engine
        meetings.complete(row["id"], engine=engine.name, model=engine.model, duration_ms=duration)

    # --- crash recovery ---

    @contextmanager
    def recovering(self, meeting_id: str):
        try:
            yield
        except Exception:
            log.exception('Could not recover meeting %s; keeping its files', meeting_id)
            try:
                # Do not parse possibly damaged meeting metadata again.
                self.db.execute("UPDATE meetings SET capture_status='incomplete', status='failed', "
                                "error='Recording recovery failed. Check the saved files.' WHERE id=?", (meeting_id,))
            except Exception:
                log.exception('Could not mark meeting %s incomplete', meeting_id)

    def recover(self) -> None:
        """Re-queue interrupted work and recover meetings left `live` by a crash."""
        self.db.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        for row in self.db.query("SELECT id FROM meetings WHERE status='live'"):
            with self.recovering(row['id']):
                self._recover_live(row['id'])
        # A bot that was still waiting (for the host, in the lobby) went down with the old process.
        for row in self.db.query("SELECT id FROM meetings WHERE status='scheduled' AND source='bot'"):
            with self.recovering(row['id']):
                self.meetings.fail(row["id"], "interrupted by a restart before the notetaker had joined the call")
        queued = {r["meeting_id"] for r in self.db.query("SELECT meeting_id FROM jobs WHERE status='queued'")}
        for row in self.db.query("SELECT id FROM meetings WHERE status='processing'"):
            if row["id"] not in queued:
                with self.recovering(row['id']):
                    self.enqueue(row["id"])

    def _recover_live(self, mid: str) -> None:
        meeting = self.meetings.require(mid)
        directory = self.meetings.session_path(meeting).resolve()
        if directory.parent != self.config.sessions_dir.resolve():
            raise ValueError('invalid session directory')
        usable = False
        resumable = meeting['source'] == 'browser' and self.resume_browser is not None
        tails = json.loads(meeting['replay_tails'] or '{}')
        for track in self.meetings.tracks(mid):
            tid = track['id']
            pieces = []
            logical = 0
            for seg in track['segments']:
                path = directory / seg['file']
                # Keep later pieces on their original sample clock, even for
                # older browser recordings without explicit sample indices.
                if meeting['source'] == 'browser':
                    seg.setdefault('first_sample', logical)
                try:
                    repaired = recover_piece(path, seg) if path.name == seg['file'] else []
                except (OSError, EOFError):
                    log.exception('Could not repair a recording file in %s', mid)
                    repaired = []
                saved = sum(p['frames_written'] for p in repaired)
                logical = seg.get('first_sample', logical) + max(saved, seg['frames_written'])
                if saved < seg['frames_written']:
                    at = seg['start_offset_ms'] + saved * 1000 // SAMPLE_RATE
                    if resumable and seg is track['segments'][-1]:
                        # The browser can still fill this suffix. Never lower the
                        # confirmed cursor on a second crash during replay.
                        confirmed = max(logical, tails.get(tid, {}).get('confirmed', 0))
                        tails[tid] = {'confirmed': confirmed, 'at_ms': at}
                    else:
                        self.meetings.record_gap(mid, {'track': tid, 'at_ms': at})
                pieces.extend(repaired)
            usable |= bool(pieces)
            with self.db.transaction():
                if tid in tails:
                    # A checkpoint can reach the WAV before the database.
                    if pieces:
                        self.meetings.advance_replay(tails, tid, pieces[-1])
                    self.meetings.save_replay_tails(mid, tails)
                self.meetings.save_track_segments(mid, tid, pieces, 'complete',
                                                  max((s['end_offset_ms'] for s in pieces), default=0))
        # Repair lengths before resuming: they are the deduplication cursors.
        self.db.execute("UPDATE meetings SET capture_status=COALESCE(capture_status,'recovered') WHERE id=?", (mid,))
        if meeting['source'] == 'browser' and self.resume_browser:
            self.resume_browser(mid)
        elif usable:
            self.queue_transcription(mid)
        else:
            self.meetings.fail(mid, 'interrupted by a restart before any audio was saved')
