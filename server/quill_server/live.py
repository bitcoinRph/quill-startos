"""Live ingest (spec section 6): tracks, VAD, recognizer queue, fan-out.

One :class:`LiveMeeting` per meeting. Recognition and per-track browser
checkpoints run off the event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import struct
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol, Sequence

import numpy as np

from .asr import Utterance
from .asr.worker import LIVE, RecognizerWorker
from .audio import SAMPLE_RATE, Cut, SpeechCutter
from .config import Config
from .errors import ApiError, conflict
from .meetings import MeetingService
from .models import ModelManager
from .storage import PIECE_FRAMES, WavWriter, next_segment_file
from .util import parse_iso, slug, utcnow

log = logging.getLogger("quill.live")

KINDS = ("mic", "system", "participant", "upload")
MAINTENANCE_S = 5.0
# A meeting with no connected client and no activity is finalized after this
# long, so a crashed browser or bot cannot leave it `live` forever.
DISCONNECT_GRACE_S = 300.0
BROWSER_GRACE_S = 660.0  # ten minutes of PCM plus room for a last retry
MAX_FRAME_BYTES = 256 * 1024
# Live partial transcript (docs/quill-0.2.md 3.1): re-decode the utterance in
# progress at most this often, and only once it holds this much audio. Under
# about 1.5 s the recognizer is often wrong, which would flicker on screen.
PARTIAL_EVERY_MS = 1500
PARTIAL_MIN_MS = 1500
# A longer utterance gets no new partials (the last one stays until its final): a decode grows with the
# audio, and a final can meet it. Stitching a short window's text onto a frozen prefix was tried and
# dropped 17% of the words at the joins, so it was not shipped.
PARTIAL_MAX_MS = 8000
# An utterance shorter than this gets no voice embedding (3.2).
VOICE_MIN_MS = 1000
# The embedding thread is shared by every meeting; one stuck call must not hold
# a final segment back for long.
EMBED_TIMEOUT_S = 15.0

SendJson = Callable[[dict[str, Any]], Awaitable[None]]


def utterance_samples(cut: Cut, utt: Utterance) -> np.ndarray | None:
    """The audio of one utterance inside its cut, or None when it is too short for a voice embedding."""
    if utt.end_ms - utt.start_ms < VOICE_MIN_MS:
        return None
    return cut.samples[utt.start_ms * SAMPLE_RATE // 1000 : utt.end_ms * SAMPLE_RATE // 1000]


def one_line_name(value: Any) -> str:
    """A speaker name as sent by a client (for the bot: a guest's Jitsi display name), on one line.

    The name is printed in front of everything the track says, so a line break in it would let
    its owner write whole transcript lines, under any name.
    """
    return " ".join(str(value or "").split())[:200]


def display_speaker(config: Config, kind: str, speaker: str, label: str | None) -> str:
    """The name that appears in the transcript for a track."""
    if label:
        return label
    if kind == "mic" and speaker.lower() in ("", "me"):
        return config.speaker_name
    return speaker or kind


@dataclass
class VoiceTag:
    """What the voice feature learned about one utterance."""

    embedding: np.ndarray
    label: str | None = None  # speaker name for a mixed-voice track; None keeps the track's name
    voice_id: str | None = None
    cluster: int | None = None


class VoiceTagger(Protocol):
    """The speakers feature, seen from live ingest (set as ``LiveHub.voices``).

    ``embed`` runs on the feature's own thread; ``assign`` and ``record`` are
    quick and run on the event loop, in utterance order.
    """

    def can_embed(self) -> bool: ...

    def is_mixed(self, kind: str) -> bool: ...

    async def embed(self, samples: np.ndarray) -> np.ndarray | None: ...

    def assign(self, meeting_id: str, kind: str, embedding: np.ndarray) -> VoiceTag: ...

    def record(self, meeting_id: str, seq: int, start_ms: int, end_ms: int, tag: VoiceTag) -> None: ...


@dataclass
class Partial:
    """The newest partial text of a track (never stored: only held for late readers)."""

    start_ms: int
    end_ms: int
    text: str
    utterance_start_ms: int  # where the utterance's audio begins on the session clock


@dataclass
class Entry:
    """One VAD cut on its way to becoming segments; entries are stored in submission order."""

    track: "LiveTrack"
    cut: Cut
    utts: list[Utterance] = field(default_factory=list)
    embeddings: dict[int, np.ndarray] = field(default_factory=dict)
    ready: bool = False


class LiveTrack:
    def __init__(self, track_id: str, kind: str, speaker: str, label: str | None, participant_id: str | None,
                 wav: WavWriter, file: str, cutter: SpeechCutter, owner: "LiveConnection | None") -> None:  # fmt: skip
        self.id = track_id
        self.kind = kind
        self.speaker = speaker
        self.label = label
        self.participant_id = participant_id
        self.wav = wav
        self.file = file
        self.cutter = cutter
        self.owner = owner
        self.offset_ms: int | None = None  # set by the first frame
        self.first: int | None = None  # logical sample number, including any lost prefix
        self.partial: Partial | None = None
        self.epoch = 0  # counts VAD cuts: a partial decoded for an older epoch is stale
        self.next_partial_at = 0  # stream sample when the next partial may be queued


class LiveMeeting:
    def __init__(self, hub: "LiveHub", meeting_id: str) -> None:
        self.hub = hub
        self.id = meeting_id
        self.t0: float | None = None
        self.active: dict[str, LiveTrack] = {}
        self.connections: set["LiveConnection"] = set()
        self.pending_ms = 0
        self._order: deque[Entry] = deque()  # cuts not stored yet, oldest first
        self._side: set[asyncio.Task] = set()  # embeddings that follow a stored segment
        self.idle = asyncio.Event()
        self.idle.set()
        self.stopping = False
        self.stop_committed = asyncio.Event()
        self.dropped = 0  # cuts whose decoding failed: missing from the live transcript, their audio is saved
        self.finalized = asyncio.Event()
        self._maintenance: asyncio.Task | None = None
        self._grace: asyncio.TimerHandle | None = None
        self._finalizer: asyncio.Task | None = None
        row = hub.meetings.require(meeting_id)
        self.browser = row["source"] == "browser"
        self.replay_tails = json.loads(row['replay_tails'] or '{}')
        self.recovered = False
        self.stored = stored_samples(hub.meetings, meeting_id)
        self.prior_end = {t['id']: t['ended_offset_ms'] or 0 for t in hub.meetings.tracks(meeting_id)}
        self.writes: dict[str, TrackWrites] = {}

    # --- clock and tracks ---

    def clock_ms(self) -> int:
        return 0 if self.t0 is None else int((time.monotonic() - self.t0) * 1000)

    def register_track(self, msg: dict[str, Any], owner: "LiveConnection | None") -> None:
        """Register (or re-describe) a track; raises :class:`LiveError` on bad input."""
        hub = self.hub
        if self.stopping and str(msg.get('track_id')) not in self.writes:
            # The meeting was stopped while this client's socket stayed open. A track opened now would
            # set the finished meeting back to `live`, and nothing is left that would end it.
            raise LiveError("meeting_closed", "the meeting has been stopped and no longer accepts audio")
        track_id = str(msg.get("track_id") or "").strip()
        if not track_id or len(track_id) > 64:
            raise LiveError("bad_track", "track_id is required (max 64 characters)")
        kind = str(msg.get("kind") or "participant")
        if kind not in KINDS:
            raise LiveError("bad_track", f"kind must be one of {', '.join(KINDS)}")
        if int(msg.get("sample_rate") or SAMPLE_RATE) != SAMPLE_RATE:
            raise LiveError("bad_sample_rate", f"sample_rate must be {SAMPLE_RATE}")
        speaker = one_line_name(msg.get("speaker"))
        label = one_line_name(msg.get("label")) or None
        participant_id = str(msg["participant_id"]) if msg.get("participant_id") else None
        shown = display_speaker(hub.config, kind, speaker, label)

        existing = self.active.get(track_id)
        if existing is not None:
            existing.speaker, existing.label = shown, label
            # A client that reconnected feeds the track from its new socket: the old socket, which the
            # server may still hold for a while, must not end the track when it finally closes.
            existing.owner = owner
            hub.meetings.update_track_identity(self.id, track_id, shown, label)
            return
        if not hub.models.vad_ready:
            raise LiveError("model_not_ready", "the voice-activity model is still downloading")

        directory = hub.meetings.session_path(hub.meetings.require(self.id))
        file = next_segment_file(directory, slug(track_id))
        track = LiveTrack(
            track_id, kind, shown, label, participant_id,
            WavWriter(directory / file), file, SpeechCutter(hub.models.vad_path, gain=hub.config.input_gain), owner,
        )  # fmt: skip
        hub.meetings.upsert_track(
            self.id, track_id, kind=kind, speaker=shown, label=label, participant_id=participant_id,
            offset_ms=0,
            segment={"file": file, "start_offset_ms": 0, "end_offset_ms": 0, "frames_written": 0,
                     "sample_rate_hz": SAMPLE_RATE, "channels": 1},
        )  # fmt: skip
        if hub.meetings.require(self.id)["status"] != "live":
            hub.meetings.set_status(self.id, "live")
            hub.meetings.emit("meeting.started", self.id)
        self.active[track_id] = track

    async def on_frame(self, track_id: str, pcm: bytes, at_ms: int | None = None) -> None:
        track = self.active.get(track_id)
        if track is None:
            raise LiveError("unknown_track", f"track {track_id!r} is not registered")
        usable = pcm[: len(pcm) - len(pcm) % 2]
        if not usable:
            return
        start = at_ms
        if track.wav.frames and track.wav.frames + len(usable) // 2 > PIECE_FRAMES:
            # Rotate between batches. Pending recognition still references the
            # old track and its original clock; the next cutter starts at zero.
            start = self._segment_info(track)['end_offset_ms']
            self.end_track(track_id)
            self.register_track({'track_id': track.id, 'kind': track.kind, 'speaker': track.speaker,
                                 'label': track.label, 'participant_id': track.participant_id}, track.owner)
            track = self.active[track_id]
            if at_ms is not None:
                track.first = self.stored[track_id]
        if track.offset_ms is None:
            if self.t0 is None:
                self.t0 = time.monotonic() - self.prior_end.get(track_id, 0) / 1000
                self._start_maintenance()
            track.offset_ms = max(self.prior_end.get(track_id, 0), self.clock_ms()) if start is None else start
            try:
                self._persist(track)
            except Exception:
                track.offset_ms = None  # retry the offset before writing any samples
                raise
        if at_ms is None:
            track.wav.write(usable)
        else:
            await asyncio.to_thread(track.wav.checkpoint, usable, self.hub.config.db_path)
            first_write = not self.stored.get(track_id)
            self.stored[track_id] = (track.first or 0) + track.wav.frames
            if track_id in self.replay_tails:
                meetings = self.hub.meetings
                with meetings.db.transaction():
                    self._persist(track)
                    meetings.advance_replay(self.replay_tails, track_id, self._segment_info(track))
                    meetings.save_replay_tails(self.id, self.replay_tails)
            if first_write:
                # A link alone doesn't prove any sound made it across.
                self.hub.meetings.db.execute(
                    "UPDATE meetings SET capture_status='complete' WHERE capture_gap IS NULL AND capture_end='expired' "
                    'AND id=(SELECT previous FROM call_parts WHERE following=?)', (self.id,))
        self._submit(track, track.cutter.feed(np.frombuffer(usable, dtype=np.int16)))
        self._maybe_partial(track)

    def end_track(self, track_id: str) -> None:
        track = self.active.pop(track_id, None)
        if track is None:
            return
        cuts = track.cutter.flush()
        self._submit(track, cuts)
        if not cuts:
            self._clear_partial(track)
        track.wav.close()
        self._persist(track, closed=True)

    def _segment_info(self, track: LiveTrack) -> dict[str, Any]:
        start = track.offset_ms or 0
        return {
            "file": track.file,
            **({"first_sample": track.first} if track.first is not None else {}),
            "start_offset_ms": start,
            "end_offset_ms": start + track.wav.frames * 1000 // SAMPLE_RATE,
            "frames_written": track.wav.frames,
            "sample_rate_hz": SAMPLE_RATE,
            "channels": 1,
        }

    def _persist(self, track: LiveTrack, closed: bool = False) -> None:
        """Keep the track row current so a crash can be recovered from the DB."""
        row = next((t for t in self.hub.meetings.tracks(self.id) if t["id"] == track.id), None)
        if row is None:
            return
        info = self._segment_info(track)
        files = [info if s['file'] == track.file else s for s in row['segments']]
        self.hub.meetings.save_track_segments(
            self.id, track.id, files, "complete" if closed else "live", info["end_offset_ms"]
        )
        if track.offset_ms is not None and len(files) == 1:
            self.hub.meetings.db.execute(
                "UPDATE tracks SET started_offset_ms=? WHERE meeting_id=? AND id=?", (track.offset_ms, self.id, track.id)
            )

    # --- recognition ---

    def _submit(self, track: LiveTrack, cuts: Sequence[Cut]) -> None:
        loop = asyncio.get_running_loop()
        if cuts:
            track.epoch += 1
            self.hub.worker.cancel_partial((self.id, track.id))  # its utterance is final now
        for cut in cuts:
            entry = Entry(track, cut)
            self._order.append(entry)
            self.pending_ms += cut.duration_ms
            self.idle.clear()
            fut = self.hub.worker.submit(cut.samples, priority=LIVE)
            fut.add_done_callback(lambda f, e=entry: loop.call_soon_threadsafe(self._on_result, e, f))

    def _on_result(self, entry: Entry, fut: "Future[list[Utterance]]") -> None:
        if fut.cancelled() or fut.exception() is not None:
            log.warning("live chunk dropped: %s", fut.exception())
            self.dropped += 1
        else:
            entry.utts = fut.result()
        voices = self.hub.voices
        if entry.utts and voices is not None and voices.can_embed() and voices.is_mixed(entry.track.kind):
            # This track holds several voices: the label comes from the embedding,
            # so the segment waits for it (tens of milliseconds, on the voice thread).
            self._spawn_side(self._embed_entry(entry, voices))
            return
        entry.ready = True
        self._flush()

    async def _embed_entry(self, entry: Entry, voices: VoiceTagger) -> None:
        try:
            for i, utt in enumerate(entry.utts):
                samples = utterance_samples(entry.cut, utt)
                if samples is None:
                    continue
                emb = await asyncio.wait_for(voices.embed(samples), EMBED_TIMEOUT_S)
                if emb is not None:
                    entry.embeddings[i] = emb
        except Exception as exc:  # a missing label must never cost the transcript
            log.warning("voice embedding skipped: %s", exc)
        finally:
            entry.ready = True
            self._flush()

    def _flush(self) -> None:
        """Store finished cuts in the order they were submitted."""
        while self._order and self._order[0].ready:
            entry = self._order.popleft()
            self.pending_ms = max(0, self.pending_ms - entry.cut.duration_ms)
            try:
                self._finish(entry)
            except ApiError:  # meeting deleted while a chunk was in flight
                pass
            except Exception:  # not stored (a full disk): its audio is saved, and stopping must not wait for it
                log.exception("live chunk not stored")
                self.dropped += 1
        self._check_idle()
        self.publish_status()

    def _check_idle(self) -> None:
        if not self._order and not self._side:
            self.idle.set()

    def _finish(self, entry: Entry) -> None:
        track, cut = entry.track, entry.cut
        voices = self.hub.voices
        base = (track.offset_ms or 0) + cut.start_ms
        published = False
        for i, utt in enumerate(entry.utts):
            tag = voices.assign(self.id, track.kind, entry.embeddings[i]) if voices and i in entry.embeddings else None
            seg = self._store(track, utt, base, tag.label if tag else None)
            published = True
            if tag is not None:
                voices.record(self.id, seg["seq"], seg["start_ms"], seg["end_ms"], tag)  # type: ignore[union-attr]
            elif voices is not None and voices.can_embed() and utt.end_ms - utt.start_ms >= VOICE_MIN_MS:
                self._embed_after_store(voices, track, seg, utterance_samples(cut, utt))
        self._settle_partial(track, base + cut.duration_ms, published)

    def _embed_after_store(
        self, voices: VoiceTagger, track: LiveTrack, seg: dict[str, Any], samples: np.ndarray | None
    ) -> None:
        """A track with one voice keeps its name; its embedding (for enrolling it) comes later."""
        if samples is None:
            return

        async def run() -> None:
            try:
                emb = await asyncio.wait_for(voices.embed(samples), EMBED_TIMEOUT_S)
                if emb is not None:
                    voices.record(
                        self.id, seg["seq"], seg["start_ms"], seg["end_ms"], voices.assign(self.id, track.kind, emb)
                    )
            except Exception as exc:  # meeting deleted meanwhile, or the voice model failed
                log.debug("voice embedding skipped: %s", exc)

        self._spawn_side(run())

    def _spawn_side(self, coro: Awaitable[None]) -> None:
        """Background work that finalization must wait for (voice embeddings)."""
        task = asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]
        self._side.add(task)
        self.idle.clear()
        task.add_done_callback(lambda t: (self._side.discard(t), self._check_idle()))

    def _store(self, track: LiveTrack, utt: Utterance, base_ms: int, speaker: str | None = None) -> dict[str, Any]:
        words = [{"w": w.w, "s": w.s + base_ms, "e": w.e + base_ms} for w in utt.words] or None
        seg = self.hub.meetings.add_segment(
            self.id,
            track_id=track.id,
            speaker=speaker or track.speaker,
            start_ms=base_ms + utt.start_ms,
            end_ms=base_ms + utt.end_ms,
            text=utt.text,
            words=words,
        )
        public = {k: seg[k] for k in ("seq", "track_id", "speaker", "start_ms", "end_ms", "text")}
        self.hub.meetings.bus.publish(self.id, {"type": "segment", "segment": public})
        return seg

    # --- partial transcript (docs/quill-0.2.md 3.1) ---

    def _maybe_partial(self, track: LiveTrack) -> None:
        """Queue a decode of the utterance in progress, at most every 1.5 s of its audio."""
        hub = self.hub
        if not hub.partials_enabled or track.cutter.fed < track.next_partial_at or self.stopping:
            return
        if hub.worker.pending():  # final work waits: do not even copy the audio
            return
        cut = track.cutter.in_progress()
        if cut is None or not PARTIAL_MIN_MS <= cut.duration_ms <= PARTIAL_MAX_MS:
            return
        fut = hub.worker.submit_partial((self.id, track.id), cut.samples)
        if fut is None:  # the last partial still decodes: try again on the next frame
            return
        track.next_partial_at = track.cutter.fed + PARTIAL_EVERY_MS * SAMPLE_RATE // 1000
        loop = asyncio.get_running_loop()
        fut.add_done_callback(lambda f, t=track, c=cut, e=track.epoch: loop.call_soon_threadsafe(self._on_partial, t, c, e, f))

    def _on_partial(self, track: LiveTrack, cut: Cut, epoch: int, fut: "Future[list[Utterance]]") -> None:
        if fut.cancelled() or fut.exception() is not None or epoch != track.epoch or self.stopping:
            return  # replaced, failed, or its utterance has been cut and is being finalized
        utts = fut.result()
        text = " ".join(u.text for u in utts).strip()
        hooks = self.hub.meetings.hooks
        if text and hooks is not None:
            text = hooks.filter("segment.text", text, self.id)
        base = (track.offset_ms or 0) + cut.start_ms
        if not text:
            self._clear_partial(track)
            return
        partial = Partial(base + utts[0].start_ms, base + utts[-1].end_ms, text, base)
        if track.partial == partial:
            return
        track.partial = partial
        self._publish_partial(track)

    def _publish_partial(self, track: LiveTrack) -> None:
        p = track.partial
        self.hub.meetings.bus.publish(
            self.id,
            {
                "type": "partial", "track_id": track.id, "speaker": track.speaker,
                "start_ms": p.start_ms if p else 0, "end_ms": p.end_ms if p else 0, "text": p.text if p else "",
            },
        )  # fmt: skip

    def _clear_partial(self, track: LiveTrack) -> None:
        if track.partial is not None:
            track.partial = None
            self._publish_partial(track)

    def _settle_partial(self, track: LiveTrack, cut_end_ms: int, published: bool) -> None:
        """A cut was stored. Its partial is obsolete; a newer utterance's partial stays."""
        p = track.partial
        if p is None:
            return
        if p.utterance_start_ms >= cut_end_ms:
            if published:
                self._publish_partial(track)  # clients dropped it with the segment; show it again
            return
        track.partial = None
        if not published:  # no final segment will remove it, so say so
            self._publish_partial(track)

    def partials(self) -> list[dict[str, Any]]:
        """Current partials, oldest first (for the MCP live tool)."""
        live = [(t, t.partial) for t in self.active.values() if t.partial is not None]
        return [
            {"track_id": t.id, "speaker": t.speaker, "start_ms": p.start_ms, "text": p.text}
            for t, p in sorted(live, key=lambda tp: tp[1].start_ms)
        ]

    def publish_status(self, status: str | None = None) -> None:
        if self.stopping and not self.stop_committed.is_set():
            return  # don't announce closure with a tentative cursor or no reason
        self.hub.meetings.bus.publish(
            self.id,
            {"type": "status", "status": status or ("processing" if self.stopping else "live"), "lag_ms": self.pending_ms},
        )

    # --- maintenance, connections ---

    def _start_maintenance(self) -> None:
        if self._maintenance is None:
            self._maintenance = asyncio.get_running_loop().create_task(self._maintain())

    async def _maintain(self) -> None:
        """Every few seconds: fix WAV headers (crash safety), persist, report lag."""
        while True:
            await asyncio.sleep(MAINTENANCE_S)
            for track in list(self.active.values()):
                if track.first is not None:
                    if track.id in self.writes:
                        continue  # worker owns this writer until checkpoint completes
                else:
                    track.wav.update_header()
                try:
                    self._persist(track)
                except ApiError:
                    return
            self.publish_status()

    def attach(self, conn: "LiveConnection") -> None:
        if self.browser or conn.replay:
            # A run tag is not authorization: the socket has already passed
            # the normal auth checks. Keep it through drops and restarts.
            db = self.hub.meetings.db
            busy = LiveError('recorder_busy', 'This call is already being recorded on another device.')
            if self.connections and (not conn.run_id or any(c.run_id != conn.run_id for c in self.connections)):
                raise busy
            with db.transaction():
                owner = db.scalar('SELECT run_id FROM browser_recorders WHERE meeting_id=?', (self.id,))
                if owner and owner != conn.run_id:
                    raise busy
                if not owner and conn.run_id:
                    db.execute('INSERT INTO browser_recorders VALUES (?, ?)', (self.id, conn.run_id))
        if conn.replay:
            # A black-holed socket can deliver its old messages much later.
            # Only the replacement may append, re-register, pause or stop.
            for old in list(self.connections):
                if old.replay:
                    self.connections.remove(old)
        self.connections.add(conn)
        if self._grace is not None:
            self._grace.cancel()
            self._grace = None

    def detach(self, conn: "LiveConnection") -> None:
        self.connections.discard(conn)
        try:
            # Keep the cutter across brief drops: don't split words mid-syllable.
            for track in list(self.active.values()):
                if track.owner is conn:
                    if conn.replay:
                        track.owner = None  # release the socket and ASGI request
                    else:
                        self.end_track(track.id)
        finally:  # a track that cannot be closed (a full disk) must not cost the meeting its timer
            self._arm_grace()

    def _arm_grace(self) -> None:
        if not self.connections and not self.stopping and self._grace is None:
            self._grace = asyncio.get_running_loop().call_later(
                BROWSER_GRACE_S if self.browser else DISCONNECT_GRACE_S,
                lambda: asyncio.ensure_future(self.stop(expired=True)),
            )

    # --- stop ---

    async def drain(self, tid: str | None = None) -> None:
        writes = [w for key, w in self.writes.items() if tid is None or key == tid]
        for w in writes:
            w.flush.set()
        for w in writes:
            await asyncio.shield(w.task)

    async def stop(self, *, expired: bool = False) -> None:
        if self.stopping or (expired and self.connections):
            return
        self.stopping = True
        if self._grace is not None:
            self._grace.cancel()
            self._grace = None
        meetings = self.hub.meetings
        try:
            await self.drain()
            if meetings.require(self.id)["status"] == "live":
                meetings.emit("meeting.ended", self.id)
            with meetings.db.transaction():
                if self.browser:
                    if self.replay_tails:
                        for tid, tail in self.replay_tails.items():
                            meetings.record_gap(self.id, {'track': tid, 'at_ms': tail['at_ms']})
                        meetings.save_replay_tails(self.id, {})
                    meetings.db.execute(
                        "UPDATE meetings SET capture_end=?, capture_status=CASE WHEN ? THEN 'incomplete' "
                        "ELSE capture_status END WHERE id=?", ("expired" if expired else "stopped", expired, self.id)
                    )
                meetings.set_status(self.id, "processing", lag_ms=self.pending_ms)
            self.stop_committed.set()
        except Exception:
            # The status could not be written (a full disk). Stay stoppable, and try again later:
            # otherwise every later stop returns at once and the meeting is live until a restart.
            self.stopping = False
            self._arm_grace()
            raise
        self._finalizer = asyncio.get_running_loop().create_task(self._finalize())

    async def _finalize(self) -> None:
        meetings = self.hub.meetings
        try:
            for track_id in list(self.active):
                self.end_track(track_id)
            if self._maintenance is not None:
                self._maintenance.cancel()
            await self.idle.wait()
            tracks = meetings.tracks(self.id)
            if not tracks:
                meetings.fail(self.id, "no audio received")
                return
            if (self.recovered or self.dropped) and self.hub.retranscribe is not None:
                # Speech is missing from the live transcript, but its audio is saved: read the files
                # again (as after a crash) instead of calling a transcript with holes ready.
                log.info("%s: recovery or missing live chunks, transcribing saved audio", self.id)
                self.hub.retranscribe(self.id)
                return
            end = max((t["ended_offset_ms"] or 0 for t in tracks), default=0)
            engine = self.hub.worker.engine
            meetings.complete(self.id, engine=engine.name, model=engine.model, duration_ms=end)
        except Exception as exc:
            log.exception("finalizing %s failed", self.id)
            try:
                meetings.fail(self.id, f"finalization failed: {exc}")
            except ApiError:
                pass
        finally:
            self.hub.sessions.pop(self.id, None)
            self.finalized.set()

    def abandon(self) -> None:
        """Server shutdown: close files, keep status `live` so startup recovery finishes it."""
        if self._maintenance is not None:
            self._maintenance.cancel()
        if self._grace is not None:
            self._grace.cancel()
        for track_id in list(self.active):
            track = self.active.pop(track_id)
            track.wav.close()
            try:
                self._persist(track, closed=True)
            except ApiError:
                pass


class LiveError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def stored_samples(meetings: MeetingService, meeting_id: str) -> dict[str, int]:
    result = {}
    for t in meetings.tracks(meeting_id):
        cursor = 0
        for piece in t['segments']:
            if piece['frames_written']:
                cursor = max(cursor, piece.get('first_sample', cursor) + piece['frames_written'])
        result[t['id']] = cursor
    return result


class TrackWrites:
    """One ordered lane per track, independent of the lifetime of a socket."""

    def __init__(self, meeting: LiveMeeting, tid: str):
        self.meeting, self.tid = meeting, tid
        self.flush = asyncio.Event()
        self.pending = deque()
        self.size = 0
        self.task = asyncio.create_task(self.run())

    def add(self, conn: 'LiveConnection', first: int, at: int, pcm: bytes) -> None:
        if self.size > 4 * MAX_FRAME_BYTES or len(self.pending) >= 128:
            raise LiveError('busy', 'The disk is slow. Reconnect and try again.')
        self.pending.append((conn, first, at, pcm))
        self.size += len(pcm)
        if self.size >= SAMPLE_RATE * 2:
            self.flush.set()

    async def run(self) -> None:
        m, tid = self.meeting, self.tid
        try:
            while self.pending:
                try:
                    await asyncio.wait_for(self.flush.wait(), 1)
                except TimeoutError:
                    pass
                self.flush.clear()
                conn, first, at, pcm = self.pending.popleft()
                chunks = [pcm]
                size = len(pcm)
                while self.pending:
                    owner, index, ms, data = self.pending[0]
                    if owner is not conn or index != first + size // 2 or ms != at + size // 32:
                        break
                    self.pending.popleft()
                    chunks.append(data)
                    size += len(data)
                self.size -= size
                if self.pending or m.stopping:
                    self.flush.set()
                try:
                    await conn.append(tid, first, at, b''.join(chunks))
                except Exception:
                    # Never bridge a failed write with the following batch.
                    # The tab still owns the entire unconfirmed suffix.
                    log.exception('audio checkpoint failed')
                    for client in list(m.connections):
                        if client.replay:
                            m.detach(client)
                            await client.error('write_failed', 'Could not save audio. Trying again.')
                    return
        finally:
            m.writes.pop(tid, None)


class LiveConnection:
    """One WebSocket client's protocol state; transport-agnostic for testing."""

    def __init__(self, meeting: LiveMeeting, send: SendJson, *, replay: bool = False,
                 batch: bool = False, run_id: str | None = None) -> None:
        self.meeting = meeting
        self.run_id = run_id
        self.replay = replay
        self.batch = batch
        self.descriptions: dict[str, dict[str, Any]] = {}
        self._send = send
        self._reported: set[str] = set()
        meeting.attach(self)

    async def error(self, code: str, message: str) -> None:
        await self._send({"type": "error", "code": code, "message": message})

    async def _report_closed(self) -> None:
        m = self.meeting
        if m.stop_committed.is_set():
            await self._send({"type": "error", "code": "meeting_closed", **m.hub.closed_info(m.id)})

    async def on_text(self, raw: str, *, audio_only: bool = False) -> None:
        if self not in self.meeting.connections:
            return
        try:
            msg = json.loads(raw)
            kind = msg["type"]
        except (ValueError, KeyError, TypeError):
            await self.error("bad_message", "expected a JSON object with a type")
            return
        m = self.meeting
        if audio_only and kind not in ('track', 'gap', 'track_end', 'ping'):
            await self.error('session_required', 'Sign in again to see this call. It is still being recorded.')
            return
        try:
            if self.replay and m.stopping:
                await self._report_closed()
            elif kind == "track" and self.replay:
                # Open the WAV only for new samples, not empty retries.
                tid = str(msg.get("track_id") or "")
                if not tid.strip() or len(tid) > 64 or tid != tid.strip():
                    raise LiveError("bad_track", "invalid track id")
                elapsed = msg.get("elapsed_ms")
                if elapsed is not None:
                    if type(elapsed) is not int or not 0 <= elapsed < 2**32:
                        raise LiveError("bad_track", "invalid elapsed time")
                    m.t0 = time.monotonic() - elapsed / 1000
                    m._start_maintenance()
                self.descriptions[tid] = msg
            elif kind == "gap" and self.replay:
                gap = {"track": msg.get("track_id"), "at_ms": msg.get("at_ms")}
                if gap["track"] in ("mic", "system") and type(gap["at_ms"]) is int and 0 <= gap["at_ms"] < 2**32:
                    m.hub.meetings.record_gap(m.id, gap)
            elif kind == "track":
                m.register_track(msg, self)
            elif kind == "track_end":
                tid = str(msg.get("track_id") or "")
                await m.drain(tid)
                if self not in m.connections:
                    return
                self.descriptions.pop(tid, None)
                m.end_track(tid)
            elif kind == "note":
                m.hub.meetings.update(m.id, user_notes_md=str(msg.get("markdown") or ""))
            elif kind == "stop":
                await m.stop()
            elif kind == "ping":
                await self._send({"type": "pong"})
            else:
                await self.error("unknown_type", f"unknown message type {kind!r}")
        except LiveError as exc:
            await self.error(exc.code, exc.message)
        except ApiError as exc:
            await self.error(exc.code, exc.message)

    async def on_binary(self, data: bytes) -> None:
        if self not in self.meeting.connections:
            return
        if len(data) > MAX_FRAME_BYTES:
            await self.error("frame_too_large", f"frames are limited to {MAX_FRAME_BYTES} bytes")
            return
        n = data[0] if data else 0
        if n == 0 or len(data) < 1 + n:
            await self.error("bad_frame", "binary frame: byte 0 is the track id length")
            return
        track_id = data[1 : 1 + n].decode("utf-8", "replace")
        try:
            if self.replay:
                await self._replay_frame(track_id, data[1 + n :])
            else:
                await self.meeting.on_frame(track_id, data[1 + n :])
        except LiveError as exc:
            if track_id not in self._reported:  # one report per track, not one per 100 ms frame
                self._reported.add(track_id)
                await self.error(exc.code, exc.message)

    async def _replay_frame(self, tid: str, body: bytes) -> None:
        m = self.meeting
        if m.stopping:
            await self._report_closed()
            return
        if tid not in self.descriptions or len(body) <= 12 or len(body) % 2:
            raise LiveError("bad_frame", "expected a registered track, sample index, time and PCM16")
        first, at_ms = struct.unpack_from(">QI", body)
        if first > 2**53 - MAX_FRAME_BYTES:
            raise LiveError('bad_frame', 'invalid sample index')
        if self.batch:
            if tid not in m.writes:
                m.writes[tid] = TrackWrites(m, tid)
            m.writes[tid].add(self, first, at_ms, body[12:])
        else:
            await self.append(tid, first, at_ms, body[12:])

    async def append(self, tid: str, first: int, at_ms: int, pcm: bytes) -> None:
        m = self.meeting
        cursor = m.stored.get(tid, 0)
        skip = max(0, cursor - first)
        if skip < len(pcm) // 2:
            at_ms += skip * 1000 // SAMPLE_RATE
            track = m.active.get(tid)
            if first > cursor:
                gap = {'track': tid, 'at_ms': max(0, at_ms - (first // 16 - cursor // 16))}
                m.hub.meetings.record_gap(m.id, gap)
            if track and (first > cursor or at_ms != m._segment_info(track)["end_offset_ms"]):
                m.end_track(tid)  # pause or input gap, including during a drop
            if tid not in m.active:
                m.register_track(self.descriptions[tid], self)
                m.active[tid].first = first + skip
            await m.on_frame(tid, pcm[2 * skip :], at_ms)
        if self in m.connections:
            try:
                await self._send({"type": "ack", "track_id": tid, "samples": m.stored.get(tid, 0)})
            except (OSError, RuntimeError):
                self.close()

    def close(self) -> None:
        self.meeting.detach(self)


class LiveHub:
    """The live ingest service. Also what the Jitsi bot manager receives.

    Public surface for the bot: ``internal_token``, ``create_meeting`` and the
    WebSocket endpoint documented in the README; the bot does not call the
    other methods.
    """

    def __init__(
        self, config: Config, meetings: MeetingService, models: ModelManager, worker: RecognizerWorker
    ) -> None:
        self.config = config
        self.meetings = meetings
        self.models = models
        self.worker = worker
        self.sessions: dict[str, LiveMeeting] = {}
        self.waiting: dict[str, asyncio.TimerHandle] = {}
        meetings.db.apply('browser_recorders_001', '''
            CREATE TABLE browser_recorders (
                meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
                run_id TEXT NOT NULL
            );
        ''')
        # The speakers feature sets this (it is a plugin: core never imports it).
        self.voices: VoiceTagger | None = None
        # Queues a pass over a meeting's saved audio (the job runner's; set by AppState).
        self.retranscribe: Callable[[str], None] | None = None
        self._partials_flag = config.extra("LIVE_PARTIALS", "true").strip().lower() not in {"0", "false", "no", "off"}

    @property
    def partials_enabled(self) -> bool:
        """QUILL_LIVE_PARTIALS, and an engine that is cheap enough to re-decode every 1.5 s."""
        return self._partials_flag and self.worker.supports_partials

    @property
    def internal_token(self) -> str:
        return self.config.internal_token

    @property
    def live_count(self) -> int:
        return len(self.sessions)

    async def create_meeting(self, title: str | None = None, source: str = "bot",
                             attendees: Sequence[Any] | None = None) -> str:  # fmt: skip
        """Create a meeting in `scheduled` and return its id (what the bot joins as)."""
        return self.meetings.create(title=title, source=source, attendees=attendees)["id"]

    def session(self, meeting_id: str) -> LiveMeeting:
        row = self.meetings.require(meeting_id)
        existing = self.sessions.get(row["id"])
        if existing is not None and not existing.stopping:
            return existing
        if existing is not None and not existing.stop_committed.is_set():
            raise conflict('Finishing the recording.', 'meeting_stopping')
        if row["status"] not in ("scheduled", "live"):
            raise conflict(f"meeting is {row['status']} and no longer accepts audio", "meeting_closed")
        session = LiveMeeting(self, row["id"])
        self.sessions[row["id"]] = session
        return session

    def expect_browser(self, meeting_id: str, created_at: str | None = None) -> None:
        """A tab can disappear between creating a meeting and opening its socket."""
        def expire() -> None:
            self.waiting.pop(meeting_id, None)
            row = self.meetings.row(meeting_id)
            if row and row['status'] == 'scheduled' and meeting_id not in self.sessions:
                self.meetings.db.execute("UPDATE meetings SET capture_end='expired' WHERE id=?", (meeting_id,))
                self.meetings.fail(meeting_id, 'no audio received')

        age = max(0.0, (utcnow() - parse_iso(created_at)).total_seconds()) if created_at else 0.0
        if age >= BROWSER_GRACE_S:
            expire()
        else:
            self.waiting[meeting_id] = asyncio.get_running_loop().call_later(BROWSER_GRACE_S - age, expire)

    def resume_browser(self, meeting_id: str) -> None:
        meeting = self.session(meeting_id)
        meeting.recovered = True  # in-flight recognition died with the process
        meeting._arm_grace()

    def closed_info(self, meeting_id: str) -> dict[str, Any]:
        row = self.meetings.require(meeting_id)
        session = self.sessions.get(row["id"])
        stored = session.stored if session else stored_samples(self.meetings, row["id"])
        return {"reason": row["capture_end"], "stored": stored}

    async def stop(self, meeting_id: str) -> None:
        row = self.meetings.require(meeting_id)
        session = self.sessions.get(row["id"])
        if session is None:
            if row["status"] == "scheduled":
                if row["source"] == "browser":
                    self.meetings.db.execute("UPDATE meetings SET capture_end='stopped' WHERE id=?", (row["id"],))
                self.meetings.fail(row["id"], "stopped before any audio arrived")
                return
            raise conflict(f"meeting is {row['status']}, not live", "not_live")
        if not session.stopping and any(c.run_id for c in session.connections):
            # REST Stop from another tab: give the owner a chance to flush
            # the worklet and finish normally. A frozen tab cannot veto Stop.
            self.meetings.bus.publish(session.id, {'type': 'stop_requested'})
            try:
                await asyncio.wait_for(session.stop_committed.wait(), 4)
                return
            except TimeoutError:
                pass
        await session.stop()

    async def shutdown(self) -> None:
        for timer in self.waiting.values():
            timer.cancel()
        self.waiting.clear()
        for session in list(self.sessions.values()):
            await session.drain()
            session.abandon()
        self.sessions.clear()
