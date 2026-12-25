"""The room page must not say "listening" while the notetaker is out of the call.

When the bot loses the conference it tries to come back: three tries, each
up to a minute, after waits of 5, 15 and 45 seconds. For all of that time its
state stays `joined` with `reconnecting: true`, and nothing is recorded. The
room page looked only at `joined` and showed "Notetaker is listening" with a
pulsing green dot.

The page is run in Chromium against the real server; only the bot list and
the Jitsi script (another host, no network here) are stood in for.
"""

from __future__ import annotations

import pytest

from .bot.botkit import chromium_path
from .conftest import API_KEY, wait_for

playwright = pytest.importorskip("playwright.sync_api")
JITSI_STUB = "window.JitsiMeetExternalAPI = class { addListener() {} dispose() {} }"


def room_status(base: str, meeting_id: str, bot: dict) -> str:
    from quill_server.bot.session import CHROMIUM_ARGS

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        try:
            context = browser.new_context(service_workers="block")

            def api(route):
                if route.request.url.split("?")[0].endswith("/api/v1/bot"):
                    route.fulfill(json={"bots": [bot]})
                else:  # the page signs in with a cookie; the key stands in for it
                    route.continue_(headers={**route.request.headers, "authorization": f"Bearer {API_KEY}"})

            context.route("**/api/v1/**", api)
            context.route("https://meet.example.com/**", lambda r: r.fulfill(content_type="text/javascript", body=JITSI_STUB))
            page = context.new_page()
            page.goto(f"{base}/#/room/meet.example.com/Team?m={meeting_id}")
            line = page.locator(".room-status")
            assert wait_for(lambda: "otetaker" in (line.text_content() or ""), 20), line.text_content()
            return line.text_content().strip()
        finally:
            browser.close()


def test_room_page_says_so_when_the_notetaker_is_rejoining(live_server):
    base, state = live_server
    mid = state.meetings.create("Customer call", "bot")["id"]
    bot = {"meeting_id": mid, "state": "joined", "paused": False, "reconnecting": False, "error": None}

    assert room_status(base, mid, bot) == "Notetaker is listening"  # in the call: as before

    status = room_status(base, mid, {**bot, "reconnecting": True})
    assert "listening" not in status
    assert "rejoin" in status and "not recorded" in status
