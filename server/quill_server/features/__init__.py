"""Feature plugins. Each module or package in this directory is one feature.

A feature is loaded at startup, in name order, and can define any of:

- ``setup(state)``: create tables with ``state.db.apply(name, sql)``, define
  settings, register hooks, MCP tools, and put its service object in
  ``state.features[<name>]``.
- ``router``: a FastAPI ``APIRouter``; the app includes it. The feature sets
  its own auth dependencies (see ``quill_server.api.deps``).
- ``async start(state)`` / ``async stop(state)``: background work.

A feature never edits core modules. It uses ``state.hooks`` to react to core
events, and ``state.mcp_tools`` to add MCP tools. A feature that fails to load
is logged and skipped, so one broken feature cannot stop the server.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..state import AppState

log = logging.getLogger("quill.features")


def discover() -> list[str]:
    return sorted(m.name for m in pkgutil.iter_modules(__path__) if not m.name.startswith("_"))


def load(state: "AppState") -> list[ModuleType]:
    """Import every feature and run its ``setup``. Returns the loaded modules."""
    loaded: list[ModuleType] = []
    for name in discover():
        try:
            module = importlib.import_module(f"{__name__}.{name}")
            setup = getattr(module, "setup", None)
            if setup is not None:
                setup(state)
        except Exception:
            log.exception("feature %s failed to load; it is disabled", name)
            continue
        loaded.append(module)
    return loaded
