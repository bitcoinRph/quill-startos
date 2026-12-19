"""User settings: a small key-value store that features declare keys in.

A feature calls ``settings.define(key, default)`` in its ``setup``. Only
defined keys can be read or written through ``/api/v1/settings``, so the API
cannot be used to store arbitrary data. Values are JSON.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from .db import Database
from .errors import ApiError, not_found
from .util import iso

_SCHEMA = """
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

Validator = Callable[[Any], Any]


class Settings:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.apply("core_settings_001", _SCHEMA)
        self._defaults: dict[str, Any] = {}
        self._validators: dict[str, Validator] = {}

    def define(self, key: str, default: Any, validate: Validator | None = None) -> None:
        """Declare a key. ``validate`` returns the value to store or raises ``ValueError``."""
        self._defaults[key] = default
        if validate is not None:
            self._validators[key] = validate

    def keys(self) -> list[str]:
        return sorted(self._defaults)

    def get(self, key: str) -> Any:
        if key not in self._defaults:
            raise not_found("setting")
        row = self.db.one("SELECT value_json FROM settings WHERE key=?", (key,))
        return json.loads(row["value_json"]) if row else self._defaults[key]

    def set(self, key: str, value: Any) -> Any:
        if key not in self._defaults:
            raise not_found("setting")
        if key in self._validators:
            try:
                value = self._validators[key](value)
            except ValueError as exc:
                raise ApiError(422, "validation_error", f"{key}: {exc}") from exc
        self.db.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value), iso()),
        )
        return value

    def all(self) -> dict[str, Any]:
        return {key: self.get(key) for key in self.keys()}
