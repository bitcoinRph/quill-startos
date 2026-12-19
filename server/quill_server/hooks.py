"""In-process hooks: how features react to core events without editing core code.

Events (handlers get the listed arguments):

- ``meeting.started``, ``meeting.ended``, ``transcript.ready`` -> ``(meeting_id)``
- ``notes.ready`` -> ``(meeting_id, source=..., first_notes=...)``
- ``segment.added`` -> ``(meeting_id, segment)``; ``segment`` is the stored dict
- ``meeting.deleted`` -> ``(meeting_id)``

Filters (each handler returns the new value):

- ``segment.text`` -> ``(text, meeting_id)``: runs before a segment is stored

A handler can be sync or async. Async handlers run as tasks on the app's event
loop. A handler that raises is logged and never breaks the core path.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import defaultdict
from typing import Any, Callable

log = logging.getLogger("quill.hooks")


class Hooks:
    def __init__(self, run_on_loop: Callable[..., None]) -> None:
        self._run_on_loop = run_on_loop
        self._handlers: dict[str, list[Callable[..., Any]]] = defaultdict(list)
        self._filters: dict[str, list[Callable[..., Any]]] = defaultdict(list)
        self._tasks: set[asyncio.Task] = set()

    def on(self, event: str, handler: Callable[..., Any]) -> None:
        self._handlers[event].append(handler)

    def add_filter(self, name: str, handler: Callable[..., Any]) -> None:
        self._filters[name].append(handler)

    def emit(self, event: str, *args: Any, **kwargs: Any) -> None:
        for handler in list(self._handlers.get(event, ())):
            if inspect.iscoroutinefunction(handler):
                self._run_on_loop(self._start, event, handler, args, kwargs)
                continue
            try:
                handler(*args, **kwargs)
            except Exception:
                log.exception("hook %s failed in %s", event, getattr(handler, "__qualname__", handler))

    def filter(self, name: str, value: Any, *args: Any) -> Any:
        for handler in list(self._filters.get(name, ())):
            try:
                value = handler(value, *args)
            except Exception:
                log.exception("filter %s failed in %s", name, getattr(handler, "__qualname__", handler))
        return value

    def _start(self, event: str, handler: Callable[..., Any], args: tuple, kwargs: dict) -> None:
        async def run() -> None:
            try:
                await handler(*args, **kwargs)
            except Exception:
                log.exception("hook %s failed in %s", event, getattr(handler, "__qualname__", handler))

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Wait for running async handlers (shutdown and tests)."""
        while self._tasks:
            tasks = list(self._tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            # A finished task leaves the set in its done callback, which runs one loop turn later. gather
            # returns without a loop turn when every task is already done, so remove them here: waiting for
            # the callback would spin forever.
            self._tasks.difference_update(tasks)
