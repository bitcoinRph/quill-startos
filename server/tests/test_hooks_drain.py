"""Hooks.drain must return when a handler finished in the same loop turn (it once spun forever at shutdown)."""

from __future__ import annotations

import asyncio
import threading

from quill_server.hooks import Hooks


def run_with_limit(main, seconds: float = 5.0) -> bool:
    """Run ``main()`` on its own loop in a thread. False when it did not finish in time."""
    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    thread.start()
    thread.join(seconds)
    return not thread.is_alive()


def test_drain_returns_when_a_handler_finished_in_this_loop_turn():
    seen: list[str] = []

    async def handler(meeting_id: str) -> None:
        seen.append(meeting_id)

    async def main() -> None:
        hooks = Hooks(lambda fn, *args: fn(*args))
        hooks.on("transcript.ready", handler)
        hooks.emit("transcript.ready", "m1")
        # One loop turn: the handler task runs to its end. Its done callback (which takes it out of the
        # set of running tasks) is queued for the next turn, so drain sees a finished task still in the set.
        await asyncio.sleep(0)
        await hooks.drain()

    assert run_with_limit(main), "drain did not return"
    assert seen == ["m1"]


def test_drain_waits_for_a_handler_started_by_another_handler():
    seen: list[str] = []

    async def main() -> None:
        hooks = Hooks(lambda fn, *args: fn(*args))

        async def second(meeting_id: str) -> None:
            await asyncio.sleep(0.05)
            seen.append("second")

        async def first(meeting_id: str) -> None:
            await asyncio.sleep(0.01)
            hooks.emit("notes.ready", meeting_id)
            seen.append("first")

        hooks.on("transcript.ready", first)
        hooks.on("notes.ready", second)
        hooks.emit("transcript.ready", "m1")
        await hooks.drain()

    assert run_with_limit(main), "drain did not return"
    assert seen == ["first", "second"]
