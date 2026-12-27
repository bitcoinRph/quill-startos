"""The speakers feature: voice embeddings, stored voices, per-meeting speaker labels.

Threads. Embedding never runs on the event loop or on the recognizer thread.
Live meetings use one thread of their own (``quill-voice``): a mixed-voice
utterance waits for it, tens of milliseconds, before its segment is stored.
Meetings that were not live (uploads, finalization) use a second, lower-priority
thread (``quill-voice-batch``), so a long upload cannot hold a live segment back.
The embedder shares one extractor between them (calls are serialized) and drops it when idle.

Finalizing a meeting runs the diarization pipeline over every system and upload
track on the batch thread (one ONNX thread while a meeting is live, up to four
otherwise; the whole track is in memory and the pipeline is freed after each run: see ``diarize.py``). Live
segments keep the labels the live pass gave them until then.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable

import numpy as np

from ...errors import ApiError, bad_request, conflict, not_found
from ...live import VOICE_MIN_MS, VoiceTag
from ...models import SEGMENTATION_ID, SPEAKER_ID
from ...audio import AudioError, iter_pcm16
from ...storage import AUDIO_EXTENSIONS
from ...util import iso, new_id
from .audio import read_spans, track_spans
from .diarize import MAX_AUDIO_S, Diarizer, SherpaDiarizer
from .embedder import Embedder, SherpaEmbedder
from .labeling import MIXED_KINDS, Decision, Item, Speaker, decide, decide_speakers
from .matching import LiveClusters, best_match, mean_embedding, normalize
from .splitting import Timeline, split_segment
from .store import SegmentVoice, Store, Voice

if TYPE_CHECKING:
    from ...state import AppState

log = logging.getLogger("quill.speakers")

DEFAULT_THRESHOLD = 0.5
_SETTINGS_TTL_S = 2.0


@dataclass
class _Diarization:
    """What the diarization pass found: per track, who spoke when (on the session clock)."""

    timelines: dict[str, Timeline] = field(default_factory=dict)  # track id -> turns, speaker = a key below
    vectors: dict[int, np.ndarray] = field(default_factory=dict)  # key -> the speaker's mean voice vector
    first_ms: dict[int, int] = field(default_factory=dict)  # key -> when the speaker first talks
    groups: dict[int, int] = field(default_factory=dict)  # key -> the stored file it was found in


@dataclass
class _Out:
    """A segment (or the part of one) as it will be stored."""

    track_id: str
    speaker: str
    start_ms: int
    end_ms: int
    text: str
    words: list[dict[str, Any]] | None
    row: SegmentVoice | None  # its voice data, keyed by the old seq until it is stored


_FILE_ATTEMPTS = 4
MAX_DIARIZE_THREADS = 4


def _readable(path: Path) -> Path:
    """The stored audio file as it is now.

    Housekeeping turns a finished ``x.wav`` into ``x.ogg`` (writing the new file before it removes the old one),
    and it starts when the transcript is ready, just as this feature does. So a path taken from the track row
    a moment ago may name a file that is gone, and its Opus twin is the same audio.
    """
    if path.is_file():
        return path
    for ext in AUDIO_EXTENSIONS:
        twin = path.with_suffix("." + ext)
        if twin.is_file():
            return twin
    return path


def _with_audio(path: Path, read: Callable[[Path], Any]) -> Any:
    """``read(path)``, retried a few times against the file's current name (see :func:`_readable`)."""
    for attempt in range(_FILE_ATTEMPTS):
        try:
            return read(_readable(path))
        except (AudioError, OSError):
            if attempt == _FILE_ATTEMPTS - 1:
                raise
            time.sleep(0.4 * (attempt + 1))


def _lower_priority() -> None:
    """Batch embedding yields the CPU to live work (per-thread nice on Linux; best effort)."""
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except (OSError, AttributeError):
        pass


class SpeakerService:
    def __init__(self, state: "AppState", embedder: Embedder | None = None, diarizer: Diarizer | None = None) -> None:
        self.state = state
        self.store = Store(state.db)
        self.embedder: Embedder = embedder or SherpaEmbedder(lambda: state.models.speaker_model_path)
        self.diarizer: Diarizer = diarizer or SherpaDiarizer(
            lambda: state.models.segmentation_model_path, lambda: state.models.speaker_model_path
        )
        self.meeting_is_live: Callable[[], bool] = lambda: state.hub.live_count > 0
        self._live_pool = ThreadPoolExecutor(1, thread_name_prefix="quill-voice")
        self._batch_pool = ThreadPoolExecutor(1, thread_name_prefix="quill-voice-batch", initializer=_lower_priority)
        self._clusters: dict[str, LiveClusters] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._voices: list[Voice] | None = None
        self._settings: tuple[float, bool, float] = (0.0, True, DEFAULT_THRESHOLD)
        self._maintainer: asyncio.Task | None = None
        self._problems: dict[str, list[str]] = {}  # meeting id -> why identification could not do everything

    def _diarize_threads(self) -> int:
        """A finalizing upload takes every core unless a meeting is live: then one, so live transcription is not starved."""
        if self.meeting_is_live():
            return 1
        return min(MAX_DIARIZE_THREADS, os.cpu_count() or 1)

    # --- what went wrong, for the API (not only the log) ---

    def _problem(self, meeting_id: str, reason: str) -> None:
        reasons = self._problems.setdefault(meeting_id, [])
        if reason not in reasons:
            reasons.append(reason)
        while len(self._problems) > 50:  # a long-running server keeps the latest meetings only
            self._problems.pop(next(iter(self._problems)))

    def identification(self, meeting_id: str) -> dict[str, Any]:
        """How the last identification of a meeting went: ``ok``, or the reasons it could not do everything."""
        reasons = list(self._problems.get(meeting_id, []))
        return {"ok": not reasons, "problems": reasons}

    # --- settings and status ---

    def _read_settings(self) -> tuple[bool, float]:
        now = time.monotonic()
        if now - self._settings[0] > _SETTINGS_TTL_S:
            s = self.state.settings
            self._settings = (now, bool(s.get("speakers.enabled")), float(s.get("speakers.match_threshold")))
        return self._settings[1], self._settings[2]

    @property
    def enabled(self) -> bool:
        return self._read_settings()[0]

    @property
    def threshold(self) -> float:
        return self._read_settings()[1]

    def refresh_settings(self) -> None:
        self._settings = (0.0, *self._settings[1:])

    def status(self) -> dict[str, Any]:
        enabled = self.enabled
        model = self.state.models.optional_status(SPEAKER_ID)
        ready = enabled and self.embedder.ready()
        if enabled and not ready and model["state"] == "off":
            model = {**model, "state": "missing"}
        seg = self.state.models.optional_status(SEGMENTATION_ID)
        if enabled and not self.diarizer.ready() and seg["state"] == "off":
            seg = {**seg, "state": "missing"}
        return {
            "enabled": enabled, "ready": ready, "model": model, "match_threshold": self.threshold,
            # Without the segmentation model, mixed tracks are labelled per utterance instead of per speaker turn.
            "diarization": {"ready": ready and self.diarizer.ready(), "model": seg},
            # Why recent meetings were not fully identified (meeting id -> reasons); the log says it too.
            "problems": {mid: list(reasons) for mid, reasons in self._problems.items()},
        }  # fmt: skip

    def require_ready(self) -> None:
        """Raises 409 with the reason when voice identification cannot run now."""
        st = self.status()
        if not st["enabled"]:
            raise conflict("voice identification is off (setting speakers.enabled)", "speakers_off")
        if not st["ready"]:
            detail = st["model"]["error"] or st["model"]["state"]
            raise conflict(f"the voice model is not available yet ({detail})", "speakers_unavailable")

    # --- the live seam (quill_server.live.VoiceTagger) ---

    def can_embed(self) -> bool:
        return self.enabled and self.embedder.ready()

    def can_diarize(self) -> bool:
        return self.can_embed() and self.diarizer.ready()

    @staticmethod
    def is_mixed(kind: str) -> bool:
        return kind in MIXED_KINDS

    def _embed_sync(self, samples: np.ndarray) -> np.ndarray | None:
        try:
            return self.embedder.embed(samples)
        except Exception as exc:  # a utterance without a voice vector is still a transcript line
            log.warning("voice embedding failed: %s", exc)
            return None

    async def embed(self, samples: np.ndarray) -> np.ndarray | None:
        return await asyncio.get_running_loop().run_in_executor(self._live_pool, self._embed_sync, samples)

    def voice_list(self) -> list[Voice]:
        if self._voices is None:
            self._voices = self.store.voices()
        return self._voices

    def assign(self, meeting_id: str, kind: str, embedding: np.ndarray) -> VoiceTag:
        """Name one live utterance. Called in utterance order, so cluster numbers are stable."""
        vec = normalize(embedding)
        threshold = self.threshold
        match = best_match(vec, [(v.id, v.vector) for v in self.voice_list()], threshold)
        voice = next((v for v in self.voice_list() if match and v.id == match[0]), None)
        if kind not in MIXED_KINDS:
            return VoiceTag(vec, None, voice.id if voice else None, None)
        if voice is not None:
            return VoiceTag(vec, voice.name, voice.id, None)
        index = self._clusters.setdefault(meeting_id, LiveClusters()).assign(vec, threshold)
        return VoiceTag(vec, f"Speaker {index + 1}", None, index + 1)

    def record(self, meeting_id: str, seq: int, start_ms: int, end_ms: int, tag: VoiceTag) -> None:
        try:
            self.store.put_segment_voice(
                meeting_id, SegmentVoice(seq, tag.embedding, tag.voice_id, tag.cluster, start_ms, end_ms, tag.label)
            )
        except Exception as exc:  # the meeting was deleted while the utterance was in flight
            log.debug("voice data not stored for %s #%s: %s", meeting_id, seq, exc)

    def forget(self, meeting_id: str) -> None:
        self._clusters.pop(meeting_id, None)
        self._locks.pop(meeting_id, None)

    # --- voices ---

    def _changed(self) -> None:
        self._voices = None

    def view(self, voice: Voice) -> dict[str, Any]:
        return voice.view()

    @staticmethod
    def clean_name(name: str) -> str:
        cleaned = (name or "").strip()
        if not 1 <= len(cleaned) <= 80:
            raise ApiError(422, "validation_error", "name must be 1 to 80 characters")
        return cleaned

    def rename_voice(self, voice_id: str, name: str) -> Voice:
        name = self.clean_name(name)
        voice = self.store.voice(voice_id)
        if voice is None:
            raise not_found("voice")
        other = self.store.voice_named(name)
        if other is not None and other.id != voice_id:
            raise conflict(f"a voice named {name!r} already exists", "voice_exists")
        self.store.update_voice(voice_id, name=name)
        self._changed()
        return self.store.voice(voice_id)  # type: ignore[return-value]

    def delete_voice(self, voice_id: str) -> None:
        if not self.store.delete_voice(voice_id):
            raise not_found("voice")
        self._changed()

    async def enroll(self, name: str, meeting_id: str, speaker: str) -> tuple[Voice, bool]:
        """Remember a speaker's voice (on request only). Returns the voice and whether it is new."""
        name = self.clean_name(name)
        row = self.state.meetings.require(meeting_id)
        rows = self.store.embeddings_of_speaker(row["id"], speaker)
        if not rows and row["status"] == "ready" and self.can_embed():
            await self.embed_missing(row["id"])  # a meeting that was transcribed before the voice model arrived
            rows = self.store.embeddings_of_speaker(row["id"], speaker)
        if not rows:
            raise conflict(f"no voice data for {speaker!r} in this meeting", "no_voice_data")
        vectors = [vec for vec, _ in rows]
        profile = mean_embedding(vectors)
        existing = self.store.voice_named(name)
        if existing is None:
            voice = Voice(new_id("vce"), name, profile, len(vectors), iso(), iso())
            self.store.insert_voice(voice.id, voice.name, profile, voice.samples)
        elif all(v == existing.id for _, v in rows):
            voice = existing  # already remembered from exactly these utterances
        else:
            total = existing.samples + len(vectors)
            merged = normalize(existing.vector * existing.samples + profile * len(vectors))
            self.store.update_voice(existing.id, vector=merged, samples=total)
            voice = self.store.voice(existing.id)  # type: ignore[assignment]
        self.store.tag_speaker_voice(row["id"], speaker, voice.id)
        self._changed()
        return self.store.voice(voice.id), existing is None  # type: ignore[return-value]

    # --- speaker_stats filter (core builds the stats, this adds the stored voice) ---

    def add_voice_ids(self, stats: list[dict[str, Any]], meeting_id: str) -> list[dict[str, Any]]:
        by_speaker = self.store.voice_by_speaker(meeting_id)
        return [{**s, "voice_id": by_speaker.get(s["speaker"], s.get("voice_id"))} for s in stats]

    # --- whole-meeting identification ---

    def _lock(self, meeting_id: str) -> asyncio.Lock:
        return self._locks.setdefault(meeting_id, asyncio.Lock())

    async def on_transcript_ready(self, meeting_id: str) -> None:
        """Label a finished meeting. Quiet when voice identification is off or its model is missing."""
        row = self.state.meetings.row(meeting_id)
        if row is None or row["source"] == "import" or not self.can_embed():
            self.forget(meeting_id)
            if row is not None and row["source"] != "import" and self.enabled:
                self._problem(row["id"], "the voice model is not installed yet: speakers were not identified")
            return
        try:
            await self.identify(meeting_id)
        except ApiError:
            pass
        except Exception:
            log.exception("voice identification failed for %s", meeting_id)
        finally:
            self._clusters.pop(meeting_id, None)

    def _segments(self, meeting_id: str) -> list[dict[str, Any]]:
        return self.state.meetings.segments(meeting_id, with_words=False)

    def _drop_stale(self, meeting_id: str, segments: list[dict[str, Any]]) -> dict[int, SegmentVoice]:
        """Voice rows that no longer describe their segment (the transcript was redone) are removed."""
        existing = self.store.segment_voices(meeting_id)
        by_seq = {s["seq"]: s for s in segments}
        stale = [
            seq for seq, sv in existing.items()
            if seq not in by_seq or (sv.start_ms, sv.end_ms) != (by_seq[seq]["start_ms"], by_seq[seq]["end_ms"])
        ]  # fmt: skip
        self.store.drop_segment_voices(meeting_id, stale)
        return {seq: sv for seq, sv in existing.items() if seq not in set(stale)}

    def _embed_from_audio(self, meeting_id: str, directory: Path, tracks: dict[str, dict[str, Any]], todo: list[dict[str, Any]]) -> dict[int, np.ndarray]:
        """Batch thread: embed each utterance from the stored audio of its track."""
        out: dict[int, np.ndarray] = {}
        by_track: dict[str, list[tuple[int, int, int]]] = {}
        for seg in todo:
            by_track.setdefault(seg["track_id"], []).append((seg["seq"], seg["start_ms"], seg["end_ms"]))
        for track_id, utterances in by_track.items():
            track = tracks.get(track_id)
            if track is None:
                continue
            for path, spans in track_spans(directory, track["segments"], utterances).items():
                try:
                    def read(p: Path, spans=spans) -> list[tuple[int, np.ndarray]]:
                        return list(read_spans(p, spans))

                    for seq, samples in _with_audio(path, read):
                        if len(samples) >= VOICE_MIN_MS * 16:
                            vec = self._embed_sync(samples)
                            if vec is not None:
                                out[seq] = vec
                except Exception as exc:  # audio deleted by retention, or unreadable
                    log.info("no audio to identify voices in %s: %s", path.name, exc)
                    self._problem(meeting_id, f"the audio of track {track_id!r} could not be read ({path.name}: {exc})")
        return out

    async def embed_missing(self, meeting_id: str) -> int:
        """Compute the voice vectors a meeting lacks, from its stored audio. Returns how many were added."""
        meetings = self.state.meetings
        row = meetings.require(meeting_id)
        segments = self._segments(row["id"])
        existing = self._drop_stale(row["id"], segments)
        todo = [s for s in segments if s["end_ms"] - s["start_ms"] >= VOICE_MIN_MS and s["seq"] not in existing]
        if not todo:
            return 0
        tracks = {t["id"]: t for t in meetings.tracks(row["id"])}
        directory = meetings.session_path(row)
        loop = asyncio.get_running_loop()
        found = await loop.run_in_executor(self._batch_pool, self._embed_from_audio, row["id"], directory, tracks, todo)
        by_seq = {s["seq"]: s for s in todo}
        with self.state.db.transaction():
            for seq, vec in found.items():
                seg = by_seq[seq]
                self.store.put_segment_voice(
                    row["id"], SegmentVoice(seq, vec, None, None, seg["start_ms"], seg["end_ms"], None)
                )
        return len(found)

    def _load_track_file(self, path: Path) -> np.ndarray | None:
        """A whole stored file as float32, or None when it is longer than the pipeline is run on."""
        chunks: list[np.ndarray] = []
        total = 0
        for chunk in iter_pcm16(path):
            total += len(chunk)
            if total > MAX_AUDIO_S * 16000:
                return None
            chunks.append(chunk)
        return np.concatenate(chunks).astype(np.float32) / 32768.0 if chunks else None

    def _speaker_vector(self, samples: np.ndarray, turns: list[Any]) -> np.ndarray | None:
        """The mean voice vector of one diarized speaker, from up to a dozen of their longest turns."""
        longest = sorted(turns, key=lambda t: t.start_ms - t.end_ms)[:12]
        vectors = []
        for t in longest:
            piece = samples[t.start_ms * 16 : min(t.end_ms, t.start_ms + 20000) * 16]
            if len(piece) >= VOICE_MIN_MS * 16 and (vec := self._embed_sync(piece)) is not None:
                vectors.append(vec)
        if not vectors:  # only short turns: join them
            joined = np.concatenate([samples[t.start_ms * 16 : t.end_ms * 16] for t in turns]) if turns else samples[:0]
            if len(joined) >= VOICE_MIN_MS * 16 and (vec := self._embed_sync(joined[: 20000 * 16])) is not None:
                vectors.append(vec)
        return mean_embedding(vectors) if vectors else None

    def _diarize_tracks(self, meeting_id: str, directory: Path, tracks: dict[str, dict[str, Any]]) -> _Diarization:
        """Batch thread: who speaks when in each system and upload track. A track that fails is left out."""
        from .diarize import Turn

        out = _Diarization()
        key = 0
        group = 0
        for track in tracks.values():
            if track["kind"] not in MIXED_KINDS:
                continue
            turns_of_track: list[Turn] = []
            for f in track["segments"]:
                path = directory / f["file"]
                group += 1
                try:
                    samples = _with_audio(path, self._load_track_file)
                    if samples is None:
                        log.info("not diarizing %s: longer than %d s", path.name, MAX_AUDIO_S)
                        self._problem(meeting_id, f"{path.name} is longer than {MAX_AUDIO_S / 3600:g} h: labelled by utterance")
                        continue
                    turns = self.diarizer.diarize(samples, threads=self._diarize_threads())
                    by_speaker: dict[int, list[Turn]] = {}
                    for t in turns:
                        by_speaker.setdefault(t.speaker, []).append(t)
                    offset = f.get("start_offset_ms", 0)
                    for local, own in sorted(by_speaker.items(), key=lambda kv: kv[1][0].start_ms):
                        vec = self._speaker_vector(samples, own)
                        if vec is None:
                            continue  # too little speech to tell who it is: the words go to a neighbour
                        key -= 1
                        out.vectors[key] = vec
                        out.first_ms[key] = own[0].start_ms + offset
                        out.groups[key] = group
                        turns_of_track += [Turn(t.start_ms + offset, t.end_ms + offset, key) for t in own]
                    del samples
                except Exception as exc:  # audio deleted by retention, ffmpeg or the model failing
                    log.warning("diarization of %s failed: %s", path.name, exc)
                    self._problem(meeting_id, f"speaker diarization of {path.name} failed ({exc}): labelled by utterance")
            if turns_of_track:
                out.timelines[track["id"]] = Timeline(turns_of_track)
        return out

    @staticmethod
    def _ours(seg: dict[str, Any], prev: SegmentVoice | None, track: dict[str, Any] | None) -> bool:
        """Whether the segment still carries the name this feature (or its track) gave it: if not, a person renamed it."""
        if prev is not None and prev.label is not None:
            return seg["speaker"] == prev.label
        return track is None or seg["speaker"] == track["speaker"]

    async def identify(self, meeting_id: str) -> None:
        """Match every speaker to a stored voice, number the rest, and rename the speakers to match.

        System and upload tracks are diarized (split by speaker turn) when the segmentation model is there,
        and a segment that holds two speakers is cut in two. Without it, whole utterances are clustered.
        """
        meetings = self.state.meetings
        row = meetings.require(meeting_id)
        loop = asyncio.get_running_loop()
        async with self._lock(row["id"]):
            self._problems.pop(row["id"], None)
            await self.embed_missing(row["id"])
            segments = meetings.segments(row["id"], with_words=True)
            tracks = {t["id"]: t for t in meetings.tracks(row["id"])}
            vectors = self.store.segment_voices(row["id"])
            diar = _Diarization()
            if self.can_diarize():
                diar = await loop.run_in_executor(
                    self._batch_pool, self._diarize_tracks, row["id"], meetings.session_path(row), tracks
                )
                mixed = {s["track_id"] for s in segments if tracks.get(s["track_id"], {}).get("kind") in MIXED_KINDS}
                if mixed - set(diar.timelines):
                    # Numbers must mean one thing across the meeting: if one track cannot be diarized, none is.
                    diar = _Diarization()
            elif self.enabled and not self.diarizer.ready():
                self._problem(row["id"], "the segmentation model is not installed: labelled by utterance")
            items = [
                Item(s["seq"], tracks[s["track_id"]]["kind"] if s["track_id"] in tracks else "participant",
                     s["start_ms"], vectors[s["seq"]].vector)
                for s in segments if s["seq"] in vectors and s["track_id"] not in diar.timelines
            ]  # fmt: skip
            voices = [(v.id, v.name, v.vector) for v in self.store.voices()]
            speakers = [Speaker(k, diar.groups[k], diar.first_ms[k], vec) for k, vec in diar.vectors.items()]
            decisions = await loop.run_in_executor(self._batch_pool, decide, items, voices, self.threshold)
            decisions.update(decide_speakers(speakers, voices, self.threshold))
            changed = self._apply(row["id"], segments, tracks, vectors, decisions, diar)
            if changed and row["status"] == "ready":
                meetings.write_files(row["id"])
            self.state.bus.publish(row["id"], {"type": "speakers", "meeting_id": row["id"]})

    def _plan(
        self, segments: list[dict[str, Any]], tracks: dict[str, dict[str, Any]], vectors: dict[int, SegmentVoice],
        decisions: dict[int, Decision], diar: _Diarization,
    ) -> list[list[_Out]]:  # fmt: skip
        """What each segment becomes: itself relabelled, or (on a diarized track) one segment per speaker turn."""
        plan: list[list[_Out]] = []
        for seg in segments:
            track, prev = tracks.get(seg["track_id"]), vectors.get(seg["seq"])
            base = (seg["track_id"], seg["start_ms"], seg["end_ms"], seg["text"], seg.get("words"))
            if not self._ours(seg, prev, track):
                plan.append([_Out(*base[:1], seg["speaker"], *base[1:], prev)])
                continue
            if seg["track_id"] in diar.timelines:
                outs = []
                for p in split_segment(seg["start_ms"], seg["end_ms"], seg["text"], seg.get("words"), diar.timelines[seg["track_id"]]):
                    d = decisions.get(p.speaker) if p.speaker is not None else None
                    row = (
                        SegmentVoice(0, diar.vectors[p.speaker], d.voice_id, d.cluster, p.start_ms, p.end_ms, d.label)
                        if d is not None and d.label is not None
                        else None
                    )
                    outs.append(_Out(seg["track_id"], d.label if row else seg["speaker"], p.start_ms, p.end_ms, p.text, p.words, row))
                plan.append(outs)
                continue
            d = decisions.get(seg["seq"])
            speaker, row = seg["speaker"], prev
            if d is not None and prev is not None:
                label = d.label if d.label is not None else prev.label
                speaker = d.label if d.label is not None else speaker
                row = SegmentVoice(prev.seq, prev.vector, d.voice_id, d.cluster, seg["start_ms"], seg["end_ms"], label)
            plan.append([_Out(*base[:1], speaker, *base[1:], row)])
        return plan

    def _apply(
        self, meeting_id: str, segments: list[dict[str, Any]], tracks: dict[str, dict[str, Any]],
        vectors: dict[int, SegmentVoice], decisions: dict[int, Decision], diar: _Diarization,
    ) -> bool:  # fmt: skip
        """Store the decisions and rename (or split) segments, leaving alone any name the user typed since."""
        db, meetings = self.state.db, self.state.meetings
        plan = self._plan(segments, tracks, vectors, decisions, diar)
        split = any(len(outs) > 1 for outs in plan)
        changed = split
        with db.transaction():
            if split:
                flat = sorted((o for outs in plan for o in outs), key=lambda o: (o.start_ms, o.end_ms))
                meetings.replace_segments(
                    meeting_id,
                    [{"track_id": o.track_id, "speaker": o.speaker, "start_ms": o.start_ms, "end_ms": o.end_ms,
                      "text": o.text, "words": o.words} for o in flat],
                    filter_text=False,  # the text was filtered when it was first stored
                )  # fmt: skip
                self.store.drop_segment_voices(meeting_id, list(vectors))
                for seq, o in enumerate(flat, start=1):
                    if o.row is not None:
                        self.store.put_segment_voice(meeting_id, SegmentVoice(
                            seq, o.row.vector, o.row.voice_id, o.row.cluster, o.start_ms, o.end_ms, o.row.label))  # fmt: skip
            else:
                for seg, (out,) in zip(segments, plan):
                    if out.speaker != seg["speaker"]:
                        db.execute(
                            "UPDATE segments SET speaker=? WHERE meeting_id=? AND seq=?", (out.speaker, meeting_id, seg["seq"])
                        )
                        changed = True
                    if out.row is not None:
                        self.store.put_segment_voice(meeting_id, replace(out.row, seq=seg["seq"]))
            if changed:
                if not split:
                    meetings.inputs_changed(meeting_id)
                    meetings.speakers_changed(meeting_id)
                db.execute("UPDATE meetings SET updated_at=? WHERE id=?", (iso(), meeting_id))
        return changed

    # --- background ---

    async def start(self) -> None:
        self._maintainer = asyncio.get_running_loop().create_task(self._maintain())

    async def _maintain(self) -> None:
        """While voice identification is on, make sure its model gets downloaded (after the speech models)."""
        while True:
            try:
                if self.enabled:
                    self.state.models.want(SPEAKER_ID)
                    self.state.models.want(SEGMENTATION_ID)
            except Exception:
                log.exception("speaker model request failed")
            await asyncio.sleep(30)

    async def stop(self) -> None:
        if self._maintainer is not None:
            self._maintainer.cancel()
            await asyncio.gather(self._maintainer, return_exceptions=True)
        self._live_pool.shutdown(wait=False, cancel_futures=True)
        self._batch_pool.shutdown(wait=False, cancel_futures=True)
        close = getattr(self.embedder, "close", None)
        if close is not None:
            close()
