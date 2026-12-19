"""The speakers feature: voice embeddings, stored voices, per-meeting speaker labels.

Threads. Embedding never runs on the event loop or on the recognizer thread.
Live meetings use one thread of their own (``quill-voice``): a mixed-voice
utterance waits for it, tens of milliseconds, before its segment is stored.
Meetings that were not live (uploads, finalization) use a second, lower-priority
thread (``quill-voice-batch``), so a long upload cannot hold a live segment back.
Each thread builds its own ONNX session with one intra-op thread.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from ...errors import ApiError, bad_request, conflict, not_found
from ...live import VOICE_MIN_MS, VoiceTag
from ...models import SPEAKER_ID
from ...util import iso, new_id
from .audio import read_spans, track_spans
from .embedder import Embedder, SherpaEmbedder
from .labeling import MIXED_KINDS, Decision, Item, decide
from .matching import LiveClusters, best_match, mean_embedding, normalize
from .store import SegmentVoice, Store, Voice

if TYPE_CHECKING:
    from ...state import AppState

log = logging.getLogger("quill.speakers")

DEFAULT_THRESHOLD = 0.5
_SETTINGS_TTL_S = 2.0


def _lower_priority() -> None:
    """Batch embedding yields the CPU to live work (per-thread nice on Linux; best effort)."""
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except (OSError, AttributeError):
        pass


class SpeakerService:
    def __init__(self, state: "AppState", embedder: Embedder | None = None) -> None:
        self.state = state
        self.store = Store(state.db)
        self.embedder: Embedder = embedder or SherpaEmbedder(lambda: state.models.speaker_model_path)
        self._live_pool = ThreadPoolExecutor(1, thread_name_prefix="quill-voice")
        self._batch_pool = ThreadPoolExecutor(1, thread_name_prefix="quill-voice-batch", initializer=_lower_priority)
        self._clusters: dict[str, LiveClusters] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._voices: list[Voice] | None = None
        self._settings: tuple[float, bool, float] = (0.0, True, DEFAULT_THRESHOLD)
        self._maintainer: asyncio.Task | None = None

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
        return {"enabled": enabled, "ready": ready, "model": model, "match_threshold": self.threshold}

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

    def _embed_from_audio(self, directory: Path, tracks: dict[str, dict[str, Any]], todo: list[dict[str, Any]]) -> dict[int, np.ndarray]:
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
                    for seq, samples in read_spans(path, spans):
                        if len(samples) >= VOICE_MIN_MS * 16:
                            vec = self._embed_sync(samples)
                            if vec is not None:
                                out[seq] = vec
                except Exception as exc:  # audio deleted by retention, or compressed under our feet
                    log.info("no audio to identify voices in %s: %s", path.name, exc)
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
        found = await loop.run_in_executor(self._batch_pool, self._embed_from_audio, directory, tracks, todo)
        by_seq = {s["seq"]: s for s in todo}
        with self.state.db.transaction():
            for seq, vec in found.items():
                seg = by_seq[seq]
                self.store.put_segment_voice(
                    row["id"], SegmentVoice(seq, vec, None, None, seg["start_ms"], seg["end_ms"], None)
                )
        return len(found)

    async def identify(self, meeting_id: str) -> None:
        """Match every utterance to a stored voice, cluster the rest, and rename the speakers to match."""
        meetings = self.state.meetings
        row = meetings.require(meeting_id)
        async with self._lock(row["id"]):
            await self.embed_missing(row["id"])
            segments = self._segments(row["id"])
            tracks = {t["id"]: t for t in meetings.tracks(row["id"])}
            vectors = self.store.segment_voices(row["id"])
            items = [
                Item(s["seq"], tracks[s["track_id"]]["kind"] if s["track_id"] in tracks else "participant",
                     s["start_ms"], vectors[s["seq"]].vector)
                for s in segments if s["seq"] in vectors
            ]  # fmt: skip
            voices = [(v.id, v.name, v.vector) for v in self.store.voices()]
            decisions = await asyncio.get_running_loop().run_in_executor(
                self._batch_pool, decide, items, voices, self.threshold
            )
            changed = self._apply(row["id"], segments, vectors, decisions)
            if changed and row["status"] == "ready":
                meetings.write_files(row["id"])
            self.state.bus.publish(row["id"], {"type": "speakers", "meeting_id": row["id"]})

    def _apply(
        self, meeting_id: str, segments: list[dict[str, Any]], vectors: dict[int, SegmentVoice],
        decisions: dict[int, Decision],
    ) -> bool:  # fmt: skip
        """Store the decisions and rename segments, leaving alone any name the user typed since."""
        db = self.state.db
        changed = False
        with db.transaction():
            for seg in segments:
                decision, prev = decisions.get(seg["seq"]), vectors.get(seg["seq"])
                if decision is None or prev is None:
                    continue
                label = prev.label
                # The speaker still carries the label this feature gave it (or none was ever given):
                # it is ours to change. Anything else was renamed by hand.
                if decision.label is not None and (prev.label is None or seg["speaker"] == prev.label):
                    if seg["speaker"] != decision.label:
                        db.execute(
                            "UPDATE segments SET speaker=? WHERE meeting_id=? AND seq=?",
                            (decision.label, meeting_id, seg["seq"]),
                        )
                        changed = True
                    label = decision.label
                self.store.put_segment_voice(
                    meeting_id,
                    SegmentVoice(seg["seq"], prev.vector, decision.voice_id, decision.cluster, seg["start_ms"], seg["end_ms"], label),
                )  # fmt: skip
            if changed:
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
            except Exception:
                log.exception("speaker model request failed")
            await asyncio.sleep(30)

    async def stop(self) -> None:
        if self._maintainer is not None:
            self._maintainer.cancel()
            await asyncio.gather(self._maintainer, return_exceptions=True)
        self._live_pool.shutdown(wait=False, cancel_futures=True)
        self._batch_pool.shutdown(wait=False, cancel_futures=True)
