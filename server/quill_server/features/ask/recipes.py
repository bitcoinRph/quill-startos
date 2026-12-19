"""Recipes: saved prompts for Ask Quill. Built-ins are read-only and rewritten on every start."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from ...api.deps import get_state, require_auth
from ...errors import ApiError, bad_request, not_found
from ...state import AppState
from ...util import new_id, normalize_id
from .._prompts import BUILTIN_RECIPES

Scope = Literal["meeting", "library", "any"]

router = APIRouter(prefix="/api/v1/recipes", tags=["recipes"], dependencies=[Depends(require_auth)])


def builtin_id(slug: str) -> str:
    """A stable id in the usual ``rcp_`` + 14 characters shape, so built-ins keep their id across restarts."""
    return "rcp_" + hashlib.sha256(slug.encode()).hexdigest()[:14]


def seed(state: AppState) -> None:
    for slug, name, scope, prompt in BUILTIN_RECIPES:
        state.db.execute(
            "INSERT INTO recipes(id, name, prompt, scope, builtin) VALUES (?,?,?,?,1) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, prompt=excluded.prompt, scope=excluded.scope, builtin=1",
            (builtin_id(slug), name, prompt, scope),
        )


def get_recipe(state: AppState, recipe_id: str) -> dict[str, Any]:
    rid = normalize_id(recipe_id, "rcp")
    row = state.db.one("SELECT * FROM recipes WHERE id=?", (rid,)) if rid else None
    if row is None:
        raise not_found("recipe")
    return row


def view(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "name": row["name"], "prompt": row["prompt"], "scope": row["scope"], "builtin": bool(row["builtin"])}


class RecipeIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    prompt: str = Field(..., min_length=1, max_length=4000)
    scope: Scope = "any"


def _writable(state: AppState, recipe_id: str) -> dict[str, Any]:
    row = get_recipe(state, recipe_id)
    if row["builtin"]:
        raise ApiError(403, "builtin_recipe", "built-in recipes are read-only")
    return row


@router.get("")
def list_recipes(scope: Scope | None = None, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """``scope`` keeps the recipes that fit it: its own and the ``any`` ones."""
    rows = state.db.query("SELECT * FROM recipes ORDER BY builtin DESC, rowid")
    return {"recipes": [view(r) for r in rows if scope is None or r["scope"] in (scope, "any")]}


@router.post("", status_code=201)
def create_recipe(body: RecipeIn, state: AppState = Depends(get_state)) -> dict[str, Any]:
    name, prompt = body.name.strip(), body.prompt.strip()
    if not name or not prompt:
        raise bad_request("name and prompt are required")
    rid = new_id("rcp")
    state.db.execute("INSERT INTO recipes(id, name, prompt, scope, builtin) VALUES (?,?,?,?,0)", (rid, name, prompt, body.scope))
    return view(get_recipe(state, rid))


@router.put("/{recipe_id}")
def update_recipe(recipe_id: str, body: RecipeIn, state: AppState = Depends(get_state)) -> dict[str, Any]:
    row = _writable(state, recipe_id)
    name, prompt = body.name.strip(), body.prompt.strip()
    if not name or not prompt:
        raise bad_request("name and prompt are required")
    state.db.execute("UPDATE recipes SET name=?, prompt=?, scope=? WHERE id=?", (name, prompt, body.scope, row["id"]))
    return view(get_recipe(state, row["id"]))


@router.delete("/{recipe_id}", status_code=204)
def delete_recipe(recipe_id: str, state: AppState = Depends(get_state)) -> Response:
    row = _writable(state, recipe_id)
    state.db.execute("DELETE FROM recipes WHERE id=?", (row["id"],))
    return Response(status_code=204)
