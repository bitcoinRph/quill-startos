"""Destinations: send meeting notes to Slack-format webhooks and email (docs/quill-0.2.md section 5.3).

Active destinations get the notes of every meeting on ``notes.ready``. The
delivery runs as a hook task, so the request that saved the notes never waits
for it, and a failure is recorded on the destination (``last_status``,
``last_error``) instead of being raised.

Safety, as in ``webhooks.py``: redirects are not followed, requests time out,
and an error message never repeats the destination URL (Slack webhook URLs are
secrets), the SMTP password or a server response that holds them.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..config import Config
from ..errors import ApiError, bad_request, not_found
from ..state import AppState
from ..util import iso, new_id, normalize_id

log = logging.getLogger("quill.destinations")

SCHEMA = """
CREATE TABLE destinations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,                  -- slack | email
    name TEXT NOT NULL,
    config_json TEXT NOT NULL,           -- slack: {url}; email: {to: [...]}. Never returned by GET (url: host only).
    active INTEGER NOT NULL DEFAULT 1,
    last_status TEXT,                    -- ok | error
    last_error TEXT,
    last_sent_at TEXT,
    created_at TEXT NOT NULL
);
"""

KINDS = ("slack", "email")
HTTP_TIMEOUT_S = 10.0
SMTP_TIMEOUT_S = 20.0
RETRY_DELAY_S = 2.0
SLACK_NOTES_MAX = 3000
MAX_RECIPIENTS = 20
_ADDRESS = re.compile(r"^[^\s@<>,;\"'()\[\]\\]+@[^\s@<>,;\"'()\[\]\\]+\.[^\s@<>,;\"'()\[\]\\]+$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class DeliveryError(Exception):
    """A delivery that failed. The message is safe to store and show."""


# --- message ------------------------------------------------------------------


@dataclass(frozen=True)
class Message:
    title: str
    when: str  # "2026-12-19 14:00 UTC", or ""
    link: str  # the meeting in Quill, or ""
    notes_md: str


def to_mrkdwn(md: str) -> str:
    """Markdown notes as Slack text: headings and bold become ``*bold*``, bullets become dots."""
    out = []
    for line in md.splitlines():
        line = re.sub(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", r"*\1*", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        line = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", line)
        out.append(line)
    return "\n".join(out)


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_payload(msg: Message) -> dict[str, str]:
    notes = _slack_escape(to_mrkdwn(msg.notes_md.strip()))
    if len(notes) > SLACK_NOTES_MAX:
        notes = notes[: SLACK_NOTES_MAX - 1].rstrip() + "…"
    head = [f"*{_slack_escape(msg.title)}*"]
    if msg.when:
        head.append(msg.when)
    if msg.link:
        head.append(msg.link)
    return {"text": "\n".join(head) + ("\n\n" + notes if notes else "")}


def _inline(text: str) -> str:
    text = html.escape(text, quote=True)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', text)


def md_to_html(md: str) -> str:
    """Notes markdown as simple HTML: headings, bullets, bold, links and paragraphs. Everything else is escaped text."""
    out: list[str] = []
    paragraph: list[str] = []
    in_list = False

    def end_paragraph() -> None:
        if paragraph:
            out.append("<p>" + "<br>".join(_inline(p) for p in paragraph) + "</p>")
            paragraph.clear()

    def end_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in md.splitlines():
        line = raw.rstrip()
        heading = re.match(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$", line)
        bullet = re.match(r"^\s*[-*+]\s+(.*)$", line)
        if heading:
            end_paragraph()
            end_list()
            level = min(len(heading.group(1)) + 1, 4)  # the page title is the h1
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif bullet:
            end_paragraph()
            if not in_list:
                out.append("<ul>")
                in_list = True
            item = re.sub(r"^\[( |x|X)\]\s+", lambda m: "☐ " if m.group(1) == " " else "☑ ", bullet.group(1))
            out.append(f"<li>{_inline(item)}</li>")
        elif not line.strip():
            end_paragraph()
            end_list()
        else:
            end_list()
            paragraph.append(line.strip())
    end_paragraph()
    end_list()
    return "\n".join(out)


def email_parts(msg: Message) -> tuple[str, str, str]:
    """(subject, text body, html body)."""
    head = [msg.title] + ([msg.when] if msg.when else []) + ([msg.link] if msg.link else [])
    text = "\n".join(head) + "\n\n" + msg.notes_md.strip() + "\n"
    link = f'<p><a href="{html.escape(msg.link, quote=True)}">Open in Quill</a></p>' if msg.link else ""
    meta = f"<p><em>{html.escape(msg.when)}</em></p>" if msg.when else ""
    body = (
        f"<!doctype html><html><body><h1>{html.escape(msg.title)}</h1>{meta}{link}\n"
        f"{md_to_html(msg.notes_md)}</body></html>"
    )
    return _CONTROL.sub(" ", msg.title).strip() or "Meeting notes", text, body


# --- SMTP ---------------------------------------------------------------------


@dataclass(frozen=True)
class Smtp:
    host: str
    port: int
    user: str
    password: str
    sender: str
    tls: Literal["starttls", "tls", "none"]

    @classmethod
    def from_config(cls, config: Config) -> "Smtp | None":
        """None when ``QUILL_SMTP_HOST`` is unset or there is no usable sender address."""
        host = config.extra("SMTP_HOST").strip()
        if not host:
            return None
        tls = config.extra("SMTP_TLS", "starttls").strip().lower()
        if tls not in ("starttls", "tls", "none"):
            tls = "starttls"
        default_port = {"starttls": 587, "tls": 465, "none": 25}[tls]
        try:
            port = int(config.extra("SMTP_PORT") or default_port)
        except ValueError:
            port = default_port
        user = config.extra("SMTP_USER")
        sender = config.extra("SMTP_FROM").strip() or (user if "@" in user else "")
        if not _ADDRESS.match(sender):
            return None
        return cls(host, port, user, config.extra("SMTP_PASSWORD"), sender, tls)  # type: ignore[arg-type]

    def send(self, to: list[str], subject: str, text: str, body_html: str) -> None:
        """Blocking: call it in a thread."""
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, ", ".join(to), subject
        msg["Date"] = formatdate(localtime=False)
        msg["Message-ID"] = make_msgid(domain=self.sender.rsplit("@", 1)[-1])
        msg.set_content(text)
        msg.add_alternative(body_html, subtype="html")
        context = ssl.create_default_context()  # verifies the certificate and the host name
        client: smtplib.SMTP = (
            smtplib.SMTP_SSL(self.host, self.port, timeout=SMTP_TIMEOUT_S, context=context)
            if self.tls == "tls"
            else smtplib.SMTP(self.host, self.port, timeout=SMTP_TIMEOUT_S)
        )
        with client:
            client.ehlo()
            if self.tls == "starttls":  # refuses (SMTPNotSupportedError) rather than sending in the clear
                client.starttls(context=context)
                client.ehlo()
            if self.user:
                client.login(self.user, self.password)
            client.send_message(msg)


def scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return _CONTROL.sub(" ", text).strip()[:500]


def valid_recipients(value: Any) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_RECIPIENTS:
        raise bad_request(f"config.to must list 1 to {MAX_RECIPIENTS} email addresses", "invalid_config")
    out: list[str] = []
    for item in value:
        address = str(item).strip()
        if not _ADDRESS.match(address) or len(address) > 254:
            raise bad_request("config.to holds an address that is not valid", "invalid_config")
        if address.lower() not in [a.lower() for a in out]:
            out.append(address)
    return out


def valid_webhook_url(value: Any) -> str:
    url = str(value or "").strip()
    try:
        parts = urlsplit(url)
        ok = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.username is None and len(url) <= 2000
    except ValueError:
        ok = False
    if not ok:
        raise bad_request("config.url must be an http(s) URL without credentials", "invalid_config")
    return url


def host_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.hostname}:{parts.port}" if parts.port else (parts.hostname or "")


# --- service ------------------------------------------------------------------


class Destinations:
    def __init__(
        self,
        state: AppState,
        *,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.state = state
        self.db = state.db
        self.client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=False))
        self.sleep = sleep
        self.retry_delay = RETRY_DELAY_S

    # --- records ---

    @staticmethod
    def view(row: dict[str, Any]) -> dict[str, Any]:
        config = json.loads(row["config_json"])
        # .get: one damaged row must not break the whole list
        shown = {"url": host_of(config.get("url", ""))} if row["kind"] == "slack" else {"to": config.get("to", [])}
        return {
            "id": row["id"],
            "kind": row["kind"],
            "name": row["name"],
            "config": shown,
            "active": bool(row["active"]),
            "last_status": row["last_status"],
            "last_error": row["last_error"],
            "last_sent_at": row["last_sent_at"],
        }

    def row(self, destination_id: str) -> dict[str, Any]:
        did = normalize_id(destination_id, "dst")
        row = self.db.one("SELECT * FROM destinations WHERE id=?", (did,)) if did else None
        if row is None:
            raise not_found("destination")
        return row

    def all(self) -> list[dict[str, Any]]:
        return [self.view(r) for r in self.db.query("SELECT * FROM destinations ORDER BY created_at, id")]

    def smtp(self) -> Smtp:
        smtp = Smtp.from_config(self.state.config)
        if smtp is None:
            raise ApiError(
                409, "no_smtp", "email is not set up: set QUILL_SMTP_HOST and QUILL_SMTP_FROM (and QUILL_SMTP_USER, "
                "QUILL_SMTP_PASSWORD, QUILL_SMTP_TLS if the relay needs them)",
            )  # fmt: skip
        return smtp

    def clean_config(self, kind: str, config: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
        """Validate ``config`` for ``kind``. A url equal to the host GET showed means "unchanged"."""
        if kind == "slack":
            url = config.get("url")
            if current is not None and url == host_of(current["url"]):
                return {"url": current["url"]}
            return {"url": valid_webhook_url(url)}
        self.smtp()
        return {"to": valid_recipients(config.get("to"))}

    def create(self, kind: str, name: str, config: dict[str, Any], active: bool) -> dict[str, Any]:
        cleaned = self.clean_config(kind, config)
        destination_id = new_id("dst")
        self.db.execute(
            "INSERT INTO destinations(id, kind, name, config_json, active, created_at) VALUES (?,?,?,?,?,?)",
            (destination_id, kind, name.strip(), json.dumps(cleaned), int(active), iso()),
        )
        return self.view(self.row(destination_id))

    def update(
        self, destination_id: str, name: str | None, config: dict[str, Any] | None, active: bool | None
    ) -> dict[str, Any]:
        row = self.row(destination_id)
        sets: dict[str, Any] = {}
        if name is not None:
            sets["name"] = name.strip()
        if config is not None:
            current = json.loads(row["config_json"])
            sets["config_json"] = json.dumps(self.clean_config(row["kind"], {**current, **config}, current))
        if active is not None:
            sets["active"] = int(active)
        if sets:
            cols = ", ".join(f"{k}=?" for k in sets)
            self.db.execute(f"UPDATE destinations SET {cols} WHERE id=?", (*sets.values(), row["id"]))
        return self.view(self.row(row["id"]))

    def delete(self, destination_id: str) -> None:
        self.db.execute("DELETE FROM destinations WHERE id=?", (self.row(destination_id)["id"],))

    # --- delivery ---

    def message_for(self, meeting: dict[str, Any]) -> Message:
        stamp = meeting["started_at"] or meeting["created_at"]
        link = f"{self.state.config.public_url}/#/meetings/{meeting['id']}" if self.state.config.public_url else ""
        return Message(
            title=meeting["title"],
            when=stamp.replace("T", " ").removesuffix("Z") + " UTC" if stamp else "",
            link=link,
            notes_md=meeting["ai_notes_md"],
        )

    async def _post(self, url: str, payload: dict[str, str], retry: bool) -> None:
        attempts = 2 if retry else 1
        for attempt in range(attempts):
            retryable = True
            try:
                async with self.client_factory() as client:
                    resp = await client.post(url, json=payload)
                if 200 <= resp.status_code < 300:
                    return
                error = f"the destination answered HTTP {resp.status_code}"
                retryable = resp.status_code == 429 or resp.status_code >= 500
            except httpx.TimeoutException:
                error = "the destination did not answer in time"
            except httpx.HTTPError as exc:  # its text can hold the URL
                error = f"could not reach the destination ({type(exc).__name__})"
            if attempt + 1 >= attempts or not retryable:
                raise DeliveryError(error)
            await self.sleep(self.retry_delay)

    async def send_email(self, to: list[str], msg: Message) -> None:
        smtp = self.smtp()
        subject, text, body = email_parts(msg)
        try:
            await asyncio.to_thread(smtp.send, to, subject, text, body)
        except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
            raise DeliveryError(scrub(f"{type(exc).__name__}: {exc}", [smtp.password, smtp.user])) from None

    async def deliver(self, row: dict[str, Any], msg: Message, *, retry: bool = False) -> None:
        """Send one message; raises DeliveryError (or ApiError no_smtp). Records nothing."""
        config = json.loads(row["config_json"])
        if row["kind"] == "slack":
            await self._post(config["url"], slack_payload(msg), retry)
        else:
            await self.send_email(config["to"], msg)

    async def deliver_recorded(self, row: dict[str, Any], msg: Message, *, retry: bool = False) -> str | None:
        """Deliver and store the outcome on the destination. Returns the error text, or None. Never raises."""
        try:
            await self.deliver(row, msg, retry=retry)
            error = None
        except DeliveryError as exc:
            error = str(exc)
        except ApiError as exc:
            error = f"{exc.code}: {exc.message}"
        except Exception:
            log.exception("destination %s failed", row["id"])
            error = "unexpected error while sending"
        try:
            if error is None:
                self.db.execute(
                    "UPDATE destinations SET last_status='ok', last_error=NULL, last_sent_at=? WHERE id=?",
                    (iso(), row["id"]),
                )
            else:
                self.db.execute(
                    "UPDATE destinations SET last_status='error', last_error=? WHERE id=?", (error[:500], row["id"])
                )
        except Exception:  # the destination was deleted while sending
            log.info("could not record the outcome for destination %s", row["id"])
        return error

    async def on_notes_ready(self, meeting_id: str, **_: Any) -> None:
        """Hook: send the new notes to every active destination. Runs as a task, never raises."""
        meeting = self.state.meetings.row(meeting_id)
        if meeting is None or not meeting["ai_notes_md"].strip():
            return
        rows = self.db.query("SELECT * FROM destinations WHERE active=1 ORDER BY created_at, id")
        msg = self.message_for(meeting)
        await asyncio.gather(*(self.deliver_recorded(r, msg, retry=True) for r in rows), return_exceptions=True)


# --- routes -------------------------------------------------------------------

router = APIRouter(tags=["destinations"], dependencies=[Depends(require_auth)])


def service(state: AppState) -> Destinations:
    return state.features["destinations"]


class CreateDestination(BaseModel):
    kind: Literal["slack", "email"]
    name: str = Field(min_length=1, max_length=100)
    config: dict[str, Any]
    active: bool = True


class PatchDestination(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    config: dict[str, Any] | None = None
    active: bool | None = None


class SendBody(BaseModel):
    destination_id: str | None = None
    email_to: list[str] | None = None


@router.get("/api/v1/destinations")
def list_destinations(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"destinations": service(state).all()}


@router.post("/api/v1/destinations", status_code=201)
def create_destination(body: CreateDestination, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return service(state).create(body.kind, body.name, body.config, body.active)


@router.patch("/api/v1/destinations/{destination_id}")
def patch_destination(destination_id: str, body: PatchDestination, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return service(state).update(destination_id, body.name, body.config, body.active)


@router.delete("/api/v1/destinations/{destination_id}", status_code=204)
def delete_destination(destination_id: str, state: AppState = Depends(get_state)) -> Response:
    service(state).delete(destination_id)
    return Response(status_code=204)


@router.post("/api/v1/destinations/{destination_id}/test")
async def test_destination(destination_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    svc = service(state)
    row = svc.row(destination_id)
    if row["kind"] == "email":
        svc.smtp()
    msg = Message("Quill test message", iso().replace("T", " ").removesuffix("Z") + " UTC", "", "This is a test from Quill.")
    error = await svc.deliver_recorded(row, msg)
    if error:
        raise ApiError(502, "delivery_failed", error)
    return {"ok": True, "destination": svc.view(svc.row(row["id"]))}


@router.post("/api/v1/meetings/{meeting_id}/send")
async def send_meeting(meeting_id: str, body: SendBody, state: AppState = Depends(get_state)) -> dict[str, Any]:
    svc = service(state)
    if (body.destination_id is None) == (body.email_to is None):
        raise ApiError(422, "validation_error", "give exactly one of destination_id and email_to")
    meeting = state.meetings.require(meeting_id)
    if not meeting["ai_notes_md"].strip():
        raise ApiError(409, "no_notes", "this meeting has no notes yet")
    msg = svc.message_for(meeting)
    if body.destination_id is not None:
        row = svc.row(body.destination_id)
        if row["kind"] == "email":
            svc.smtp()
        error = await svc.deliver_recorded(row, msg)
    else:
        recipients = valid_recipients(body.email_to)
        svc.smtp()
        try:
            await svc.send_email(recipients, msg)
            error = None
        except DeliveryError as exc:
            error = str(exc)
    if error:
        raise ApiError(502, "delivery_failed", error)
    return {"ok": True}


def setup(state: AppState) -> None:
    state.db.apply("destinations_001", SCHEMA)
    svc = Destinations(state)
    state.features["destinations"] = svc
    state.hooks.on("notes.ready", svc.on_notes_ready)
