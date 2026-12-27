"""User settings declared by features (see quill_server.settings)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from ..state import AppState
from .deps import get_state, require_auth

router = APIRouter(prefix="/api/v1/settings", tags=["settings"], dependencies=[Depends(require_auth)])


@router.get("")
def all_settings(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"settings": state.settings.all(), "auto_notes": state.config.auto_notes and state.config.llm_enabled}


@router.get("/{key}")
def get_setting(key: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"key": key, "value": state.settings.get(key)}


@router.put("/{key}")
def put_setting(key: str, value: Any = Body(..., embed=True), state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"key": key, "value": state.settings.set(key, value)}
