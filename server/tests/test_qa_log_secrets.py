"""Secrets in request addresses must not be written to the server log.

uvicorn logs every request line with its query string. The bot page and the
live socket carry `?internal=<QUILL_INTERNAL_TOKEN>` (on StartOS that token is
created at install and never changes), API clients may pass `?token=<key>` to
the live socket, and a share link's token is part of its path.
"""

from __future__ import annotations

import io
import logging
import socket
import threading

import httpx
import pytest
import uvicorn
from websockets.sync.client import connect

from quill_server.app import create_app
from quill_server.state import AppState

from .conftest import API_KEY, FakeEngine, make_config, wait_for

INTERNAL = "internal-token"  # make_config's value


@pytest.fixture
def logged_server(tmp_path):
    """The app under uvicorn's default logging (what `python -m quill_server` runs), with the log captured."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    state = AppState.create(make_config(tmp_path), engine=FakeEngine())
    server = uvicorn.Server(uvicorn.Config(create_app(state=state), host="127.0.0.1", port=port))
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    loggers = [logging.getLogger("uvicorn.access"), logging.getLogger("uvicorn.error")]
    for lg in loggers:
        lg.addHandler(handler)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    assert wait_for(lambda: server.started, 20)
    try:
        yield f"127.0.0.1:{port}", state, out
    finally:
        server.should_exit = True
        thread.join(15)
        for lg in loggers:
            lg.removeHandler(handler)


def test_request_log_holds_no_token(logged_server):
    host, state, out = logged_server
    auth = {"Authorization": f"Bearer {API_KEY}"}
    mid = httpx.post(f"http://{host}/api/v1/meetings", json={"title": "Log"}, headers=auth).json()["id"]
    share = httpx.post(f"http://{host}/api/v1/meetings/{mid}/shares", json={}, headers=auth).json()["token"]

    assert httpx.get(f"http://{host}/bot/page?internal={INTERNAL}&meeting={mid}").status_code == 200
    assert httpx.get(f"http://{host}/api/v1/public/shares/{share}").status_code == 200
    with connect(f"ws://{host}/api/v1/meetings/{mid}/live?internal={INTERNAL}") as ws:
        assert '"ready"' in ws.recv()
    with connect(f"ws://{host}/api/v1/meetings/{mid}/live?token={API_KEY}") as ws:
        assert '"ready"' in ws.recv()

    assert wait_for(lambda: out.getvalue().count("WebSocket /api/v1/meetings") >= 2, 10)
    log = out.getvalue()
    assert "/bot/page?" in log and "/api/v1/public/shares/" in log  # the lines are still there
    for secret in (INTERNAL, API_KEY, share):
        assert secret not in log
