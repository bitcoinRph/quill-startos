"""The bot's internal token must not reach the meeting's error text.

The bot page address carries `?internal=<QUILL_INTERNAL_TOKEN>`. When the page
cannot be opened, Playwright's error message quotes that address, and the
message becomes the bot's `error`: shown by `GET /api/v1/bot`, stored on the
meeting (`error`), and read by MCP agents through `get_meeting`.
"""

from __future__ import annotations

import socket

import pytest

from botkit import TOKEN, state, until

pytestmark = pytest.mark.browser


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_failed_page_load_does_not_put_the_token_in_the_error(make, fake, caplog):
    async def create(title, source):
        return "not_QaTokenLeak001"

    seen: list[dict] = []
    mgr = make(settings={"port": closed_port()}, create_meeting=create, on_state=seen.append)
    with caplog.at_level("INFO"):
        mid = await mgr.join(fake.url("room"))
        await until(lambda: state(mgr, mid) == "failed", 40, "page load failure")
    error = mgr.get(mid)["error"]
    assert "could not open the bot page" in error
    assert TOKEN not in error
    assert all(TOKEN not in str(info) for info in seen)  # what the server stores on the meeting
    assert TOKEN not in caplog.text
