"""HTTP routes of the speakers feature."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from ...api.deps import get_state, meeting_view, require_auth
from ...errors import conflict
from ...state import AppState

router = APIRouter(prefix="/api/v1", tags=["speakers"], dependencies=[Depends(require_auth)])


class EnrollVoice(BaseModel):
    name: str
    meeting_id: str
    speaker: str


class PatchVoice(BaseModel):
    name: str


def _service(state: AppState):
    return state.features["speakers"]


@router.get("/voices")
def list_voices(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Stored voices, plus whether voice identification can run now (``status``)."""
    service = _service(state)
    return {"voices": [v.view() for v in service.store.voices()], "status": service.status()}


@router.post("/voices", status_code=201)
async def enroll_voice(body: EnrollVoice, response: Response, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Remember a speaker's voice: the mean embedding of their utterances in a meeting. Only on request."""
    voice, created = await _service(state).enroll(body.name, body.meeting_id, body.speaker)
    if not created:
        response.status_code = 200  # an existing voice got more samples
    return voice.view()


@router.patch("/voices/{voice_id}")
def rename_voice(voice_id: str, body: PatchVoice, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return _service(state).rename_voice(voice_id, body.name).view()


@router.delete("/voices/{voice_id}", status_code=204)
def delete_voice(voice_id: str, state: AppState = Depends(get_state)) -> Response:
    _service(state).delete_voice(voice_id)
    return Response(status_code=204)


@router.post("/meetings/{meeting_id}/speakers/identify")
async def identify_speakers(meeting_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Match the meeting's voices to stored ones and cluster the rest again."""
    service = _service(state)
    row = state.meetings.require(meeting_id)
    if row["status"] != "ready":
        raise conflict(f"meeting is {row['status']}; identify its speakers once the transcript is ready", "not_ready")
    service.require_ready()
    await service.identify(row["id"])
    # Says whether every track could be read and diarized, and why not when it could not.
    return {**meeting_view(state, state.meetings.require(row["id"]), stats=True), "identification": service.identification(row["id"])}
