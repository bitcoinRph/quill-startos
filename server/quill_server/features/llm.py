"""The shared LLM client: an OpenAI-compatible chat API (``QUILL_LLM_*``), plain and streaming.

``state.features["llm"]`` is the service every intelligence feature uses. The
LLM is optional: nothing here runs, or fails, at start without one.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable
from urllib.parse import urlsplit

import httpx

from ..config import Config
from ..errors import ApiError, conflict
from ._prompts import GROUNDING

if TYPE_CHECKING:
    from ..state import AppState

log = logging.getLogger("quill.llm")

AGENT_BRIEF_MAX = 4000
VOCABULARY_MAX_CHARS = 1000
Messages = list[dict[str, str]]


class RetryReply(ApiError):
    """A bounded completion that is unsafe to use, but worth trying once more."""

    def __init__(self, message: str):
        super().__init__(502, "llm_failed", message)


class PromptTooLong(ApiError):
    def __init__(self):
        super().__init__(502, "llm_failed", "The prompt is too long. Check the model's context size.")


def check_usage(usage: Any, estimate: int, context: int) -> None:
    """Some servers silently discard the beginning of the prompt."""
    if not isinstance(usage, dict) or not isinstance(usage.get("prompt_tokens"), int):
        return
    prompt = usage["prompt_tokens"]
    reply = usage.get("completion_tokens") or 0
    # OpenAI details are normally a subset of prompt_tokens. Other servers
    # count cache hits separately. Use the larger plausible count for the
    # lower bound, but never count the same tokens twice at the upper bound.
    details = usage.get("prompt_tokens_details") or {}
    cached = (details.get("cached_tokens") or usage.get("cached_tokens") or usage.get("cache_read_input_tokens")
              or usage.get("prompt_cache_hit_tokens") or 0)
    total = max(usage.get("total_tokens") or 0, prompt + reply)
    # A cache larger than the reported input cannot be a subset of it.
    if cached > prompt:
        total = max(total, prompt + cached + reply)
    # The fixture measured ~3.3 bytes/token. Allow twice our estimate's
    # compression (6 ASCII or 4 other bytes/token) before diagnosing a cut.
    # At the exact context boundary even a 'stop' can hide lost input.
    if 2 * max(prompt + cached, total - reply) < estimate or total >= context:
        raise RetryReply("The model may have cut off the call. Check its context size.")


def default_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(600, connect=15))


def notes_timeout(config: Config) -> int:
    raw = config.extra('NOTES_TIMEOUT_S').strip()
    if raw:
        if not raw.isdecimal() or not 1 <= int(raw) <= 86400:
            raise ValueError('QUILL_NOTES_TIMEOUT_S must be between 1 and 86400 seconds')
        return int(raw)
    host = urlsplit(config.llm_base_url).hostname or ''
    try:
        local = ipaddress.ip_address(host).is_private
    except ValueError:
        local = '.' not in host or host.endswith(('.startos', '.local', '.localhost'))
    return 900 if local else 120


class LlmService:
    def __init__(self, config: Config, client_factory: Callable[[], httpx.AsyncClient] | None = None) -> None:
        self.config = config
        self._client_factory = client_factory or default_client
        self._notes_timeout = notes_timeout(config)
        self._state: "AppState | None" = None

    @property
    def configured(self) -> bool:
        return self.config.llm_enabled

    def bind(self, state: "AppState") -> None:
        """Give the service the settings and the vocabulary feature that prompts read."""
        self._state = state

    def require(self) -> None:
        if not self.configured:
            raise conflict(
                "no LLM is configured: set QUILL_LLM_BASE_URL and QUILL_LLM_MODEL (any OpenAI-compatible server)",
                "no_llm",
            )

    # --- prompts ---

    def system(self, base: str, *, strict: bool = False) -> str:
        """``base`` plus the grounding rule, the user's agent brief and the vocabulary terms."""
        parts = [base.strip(), GROUNDING]
        state = self._state
        if state is not None:
            brief = str(state.settings.get("ai.agent_brief") or "").strip()
            if brief:
                parts.append(f"About the user and their company (background, not meeting content):\n{brief}")
            terms = self._vocabulary_terms(strict=strict)
            if terms:
                parts.append("Write these names and terms exactly as spelled here: " + ", ".join(terms))
        return "\n\n".join(parts)

    def _vocabulary_terms(self, *, strict: bool) -> list[str]:
        vocabulary = self._state.features.get("vocabulary") if self._state else None  # built by another feature
        if vocabulary is None:
            return []
        try:
            terms = [str(t) for t in vocabulary.terms()]
        except Exception:
            if strict:
                raise ApiError(502, "llm_failed", "could not load the vocabulary for notes") from None
            log.exception("vocabulary terms unavailable")
            return []
        if strict:  # Notes budget the complete list; don't silently clip it here.
            return terms
        out, used = [], 0
        for term in terms:
            used += len(term) + 2
            if used > VOCABULARY_MAX_CHARS:
                break
            out.append(term)
        return out

    # --- requests ---

    def _request(self, messages: Messages, temperature: float, stream: bool) -> tuple[str, dict[str, str], dict[str, Any]]:
        headers = {"Authorization": f"Bearer {self.config.llm_api_key}"} if self.config.llm_api_key else {}
        body: dict[str, Any] = {"model": self.config.llm_model, "temperature": temperature, "messages": messages}
        if stream:
            body["stream"] = True
        return f"{self.config.llm_base_url}/chat/completions", headers, body

    @staticmethod
    def _http_error(status: int, body: bytes) -> ApiError:
        detail = body.decode("utf-8", "replace").strip()[:200]
        return ApiError(502, "llm_failed", f"the LLM answered HTTP {status}" + (f": {detail}" if detail else ""))

    async def complete(self, messages: Messages, *, temperature: float = 0.2, max_tokens: int | None = None,
                       prompt_estimate: int = 0, context: int = 4096) -> str:
        """One text reply. Bounded requests require a complete answer and hide provider details."""
        self.require()
        url, headers, body = self._request(messages, temperature, stream=False)
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
            # This local model can spend the entire reply on reasoning and return no text.
            if self.config.llm_base_url == "http://ollama.startos:11434/v1" and self.config.llm_model == "gemma4:e4b":
                body["reasoning_effort"] = "none"
        try:
            async with self._client_factory() as client:
                if max_tokens is None:
                    resp = await client.post(url, headers=headers, json=body)
                else:
                    # httpx read timeouts reset on each packet. Also bound the entire exchange.
                    async with asyncio.timeout(self._notes_timeout):
                        timeout = httpx.Timeout(self._notes_timeout, connect=15)
                        resp = await client.post(url, headers=headers, json=body, timeout=timeout)
            if resp.status_code >= 400:
                if max_tokens is not None and resp.status_code in (408, 504):
                    raise RetryReply("The model timed out. Try again when it is less busy.")
                if max_tokens is not None and resp.status_code == 400 and re.search(
                    r"context[_ ]length[_ ]exceeded|maximum context length|(?:prompt|input|context).{0,80}"
                    r"(?:too (?:long|large)|exceeds?|greater than|limit exceeded)|too many (?:input )?tokens",
                    resp.text, re.I,
                ):
                    raise PromptTooLong()
                raise self._http_error(resp.status_code, resp.content if max_tokens is None else b"")
            if max_tokens is not None and not resp.content.strip():
                raise RetryReply("The model returned no answer.")
            data = resp.json()
            if max_tokens is not None and not data.get("choices"):
                raise RetryReply("The model returned no answer.")
            choice = data["choices"][0]
            if max_tokens is not None and not choice.get("message"):
                raise RetryReply("The model returned no text.")
            content = choice["message"].get("content")
            if max_tokens is not None:
                check_usage(data.get("usage"), prompt_estimate, context)
                # Some compatible servers omit finish_reason on a successful non-streamed reply.
                if (
                    choice.get("finish_reason", "stop") != "stop"
                    or data.get("finish_reason", "stop") != "stop"
                    or data.get("status") == "incomplete"
                    or data.get("incomplete_details")
                    or choice.get("status") == "incomplete"
                ):
                    raise RetryReply("The model's reply was incomplete. Check the reply limit.")
                if content is None:
                    raise RetryReply("The model returned no text.")
                if not isinstance(content, str):
                    raise ApiError(502, "llm_failed", "the LLM did not return a text reply")
            text = str(content or "").strip()
        except ApiError:
            raise
        except (httpx.HTTPError, TimeoutError, KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            if max_tokens is not None:
                if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
                    raise RetryReply("The model timed out. Try again when it is less busy.") from None
                raise ApiError(502, "llm_failed", "the LLM request failed; check the model and try again") from None
            raise ApiError(502, "llm_failed", f"the LLM request failed: {exc}") from exc
        if not text:
            if max_tokens is not None:
                raise RetryReply("The model returned no text.")
            raise ApiError(502, "llm_failed", "the LLM returned no text")
        return text

    async def stream(self, messages: Messages, *, temperature: float = 0.2) -> AsyncIterator[str]:
        """Text deltas of one reply, from the server's ``stream: true`` SSE chunks."""
        self.require()
        url, headers, body = self._request(messages, temperature, stream=True)
        try:
            async with self._client_factory() as client:
                async with client.stream("POST", url, headers=headers, json=body) as resp:
                    if resp.status_code >= 400:
                        raise self._http_error(resp.status_code, await resp.aread())
                    async for line in resp.aiter_lines():
                        delta = self._delta(line)
                        if delta is None:
                            break
                        if delta:
                            yield delta
        except ApiError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ApiError(502, "llm_failed", f"the LLM stream failed: {exc}") from exc

    @staticmethod
    def _delta(line: str) -> str | None:
        """Text of one SSE line; "" for lines to skip; None at ``[DONE]``."""
        line = line.strip()
        if not line.startswith("data:"):
            return ""  # comments, event names, blank separators
        data = line[5:].strip()
        if data == "[DONE]":
            return None
        try:
            choices = json.loads(data).get("choices") or [{}]
            content = (choices[0].get("delta") or {}).get("content")
        except (ValueError, AttributeError, IndexError):
            return ""  # a malformed chunk loses its text, not the whole answer
        return content if isinstance(content, str) else ""


def llm_of(state: "AppState") -> LlmService:
    service = state.features.get("llm")
    if service is None:  # the llm feature failed to load: behave as if no LLM were configured
        raise conflict("the LLM client is not available on this server", "no_llm")
    return service


def _validate_brief(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("must be text")
    value = value.strip()
    if len(value) > AGENT_BRIEF_MAX:
        raise ValueError(f"at most {AGENT_BRIEF_MAX} characters")
    return value


def setup(state: "AppState") -> None:
    state.settings.define("ai.agent_brief", "", _validate_brief)
    service = state.notes.llm  # the notes code owns the client so its test transport applies to every feature
    service.bind(state)
    state.features["llm"] = service
    state.hooks.on("transcript.ready", state.notes.auto_title)
