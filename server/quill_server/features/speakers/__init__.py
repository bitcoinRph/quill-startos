"""Voice identification (docs/quill-0.2.md 3.2).

Every final utterance of a second or more gets a voice embedding. Tracks that
hold several voices (system audio, uploads) are labelled per utterance: a voice
the user asked Quill to remember, else a per-meeting ``Speaker N``. Nothing is
remembered automatically: a voice profile is biometric data.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...errors import ApiError
from .api import router
from .service import SpeakerService

if TYPE_CHECKING:
    from ...state import AppState

__all__ = ["router", "setup", "start", "stop", "SpeakerService"]


def _bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("must be true or false")
    return value


def _threshold(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.3 <= value <= 0.9:
        raise ValueError("must be a number from 0.3 to 0.9")
    return float(value)


def setup(state: "AppState") -> None:
    service = SpeakerService(state)
    state.features["speakers"] = service
    state.settings.define("speakers.enabled", True, _bool)
    state.settings.define("speakers.match_threshold", 0.5, _threshold)
    state.hooks.on("transcript.ready", service.on_transcript_ready)
    state.hooks.on("meeting.deleted", service.forget)
    state.hooks.add_filter("speaker_stats", service.add_voice_ids)
    state.hub.voices = service  # live ingest asks it for embeddings and labels

    async def rename_speaker(meeting_id: str, old_name: str, new_name: str, remember: bool = False) -> str:
        """Rename a speaker in one meeting (all their lines). With remember=true, also store their voice so later meetings label them by name."""
        meetings = state.meetings
        row = meetings.require(meeting_id)
        new_name = service.clean_name(new_name)
        if old_name not in meetings.speakers(row["id"]):
            known = ", ".join(meetings.speakers(row["id"])) or "none"
            raise ApiError(404, "not_found", f"no speaker named {old_name!r} in this meeting (speakers: {known})")
        meetings.rename_speakers(row["id"], {old_name: new_name})
        text = f"renamed {old_name!r} to {new_name!r}"
        if remember:
            voice, created = await service.enroll(new_name, row["id"], new_name)
            text += f"; voice {'remembered' if created else 'updated'} ({voice.samples} samples)"
        return text

    state.mcp_tools.append(("rename_speaker", rename_speaker))


async def start(state: "AppState") -> None:
    await state.features["speakers"].start()


async def stop(state: "AppState") -> None:
    await state.features["speakers"].stop()
