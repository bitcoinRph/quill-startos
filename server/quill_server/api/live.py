"""WebSocket live ingest endpoint (spec section 6); the protocol lives in ``live.py``."""

from __future__ import annotations

import asyncio
import contextlib
import re
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..auth import COOKIE_NAME
from ..errors import ApiError
from ..live import LiveConnection, LiveError

router = APIRouter()
PCM_V2 = "quill.pcm.v2"


def _token_authorized(ws: WebSocket) -> bool:
    auth = ws.app.state.quill.auth
    header = ws.headers.get("authorization", "")
    bearer = header.split(" ", 1)[1].strip() if header.lower().startswith("bearer ") else None
    return bool(
        auth.check_token(ws.query_params.get("token") or bearer)
        or auth.check_internal(ws.query_params.get("internal"))
    )


@router.websocket("/api/v1/meetings/{meeting_id}/live")
async def live(ws: WebSocket, meeting_id: str) -> None:
    state = ws.app.state.quill
    cookie = ws.cookies.get(COOKIE_NAME)
    cookie_socket = state.auth.valid_cookie(cookie)
    if not cookie_socket and not _token_authorized(ws):
        await ws.close(code=4401)
        return
    replay = PCM_V2 in ws.scope.get("subprotocols", [])
    await ws.accept(subprotocol=PCM_V2 if replay else None)
    send_lock = asyncio.Lock()

    async def send(msg: dict[str, Any]) -> None:
        async with send_lock:
            # Recheck after waiting for other sends, not just at subscription.
            if cookie_socket and msg['type'] in ('partial', 'segment', 'highlight') and not state.auth.valid_cookie(cookie):
                return
            await ws.send_json(msg)
            if msg.get('code') == 'write_failed':
                await ws.close(code=1011)

    try:
        session = state.hub.session(meeting_id)
    except ApiError as exc:
        if exc.code == 'meeting_stopping':
            await ws.close(code=1013)  # retry for the final reason and durable cursors
            return
        extra = state.hub.closed_info(meeting_id) if replay and exc.code == "meeting_closed" else {}
        await send({"type": "error", "code": exc.code, "message": exc.message, **extra})
        await ws.close(code=4404 if exc.status == 404 else 4409)
        return

    tag = next((s for s in ws.scope.get('subprotocols', []) if re.fullmatch(r'quill\.recorder\.[a-f0-9]{32}', s)), None)
    try:
        conn = LiveConnection(session, send, replay=replay, batch=True, run_id=tag if replay else None)
    except LiveError as exc:
        await send({'type': 'error', 'code': exc.code, 'message': exc.message})
        await ws.close(code=4403)
        return
    sub = state.bus.subscribe(session.id)

    async def forward() -> None:
        while (event := await sub.get()) is not None:
            if conn not in session.connections:
                return
            if event['type'] == 'stop_requested' and conn.run_id:
                await send(event)
                continue
            if event["type"] in ("segment", "status", "highlight", "partial"):
                if replay and event["type"] == "status" and event["status"] in ("processing", "ready", "failed"):
                    event = {**event, **state.hub.closed_info(session.id)}
                await send(event)

    forwarder = asyncio.create_task(forward())
    try:
        await send({"type": "ready", "meeting_id": session.id, "session_offset_ms": session.clock_ms(),
                    **({"stored": dict(session.stored)} if replay else {})})
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("text") is not None:
                await conn.on_text(message["text"], audio_only=cookie_socket and not state.auth.valid_cookie(cookie))
            elif message.get("bytes") is not None:
                await conn.on_binary(message["bytes"])
    except WebSocketDisconnect:
        pass
    finally:
        conn.close()
        sub.close()
        forwarder.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await forwarder
