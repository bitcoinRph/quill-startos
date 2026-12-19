"""A fake OpenAI-compatible chat server for the intelligence tests: no real model is involved.

``FakeLlm.client`` is a client factory (the ``notes_client`` argument of ``make_client``) over
``httpx.MockTransport``; it answers the plain form and the streaming form (``stream: true``,
SSE ``data:`` chunks, ``[DONE]``) of ``/chat/completions``.
"""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx

LLM = dict(llm_base_url="http://llm.test/v1", llm_api_key="sk-test", llm_model="tiny")


def sse_body(text: str, piece: int = 7) -> bytes:
    """The SSE a streaming server sends for ``text``: a role chunk, content chunks, a comment, [DONE]."""
    chunks = [{"choices": [{"delta": {"role": "assistant"}}]}]
    chunks += [{"choices": [{"delta": {"content": text[i : i + piece]}}]} for i in range(0, len(text), piece)]
    chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    out = ": keep-alive\n\n" + "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return out.encode()


class FakeLlm:
    """``reply`` is the answer text, or a function of the request body that returns it."""

    def __init__(self, reply: str | Callable[[dict[str, Any]], str] = "ok") -> None:
        self.reply = reply
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []
        self.status = 200

    def text(self, body: dict[str, Any]) -> str:
        return self.reply(body) if callable(self.reply) else self.reply

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.headers.append(request.headers)
        if self.status != 200:
            return httpx.Response(self.status, text="model not available")
        text = self.text(body)
        if body.get("stream"):
            return httpx.Response(200, content=sse_body(text), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})

    def client(self) -> Callable[[], httpx.AsyncClient]:
        return lambda: httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    # --- helpers for assertions ---

    @staticmethod
    def system_of(body: dict[str, Any]) -> str:
        return body["messages"][0]["content"]

    @staticmethod
    def user_of(body: dict[str, Any]) -> str:
        return body["messages"][-1]["content"]
