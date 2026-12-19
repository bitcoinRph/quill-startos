"""Destinations: Slack-format webhooks and SMTP email, against local servers (nothing leaves the machine)."""

from __future__ import annotations

import base64
import json
import shutil
import socket
import socketserver
import ssl
import subprocess
import threading
import time
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import pytest

from quill_server.features import destinations as dest
from quill_server.state import AppState

from .conftest import FakeEngine, make_config, seed_meeting, state_of, wait_for

NOTES = "## Summary\n**Budget** approved.\n\n## Action items\n- [ ] **Ann**: send the deck (due 2026-12-24) [0:42]\n"
SECRET_PATH = "/services/T000/B000/XXXXSECRETXXXX"


# --- a local Slack ---------------------------------------------------------------


class SlackServer:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.status = 200
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", 0))
                outer.requests.append(
                    {"path": self.path, "type": self.headers.get("content-type"), "body": json.loads(self.rfile.read(length))}
                )
                time.sleep(outer.delay)
                self.send_response(outer.status)
                if 300 <= outer.status < 400:
                    self.send_header("location", "http://127.0.0.1:9/elsewhere")
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{SECRET_PATH}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def slack() -> Iterator[SlackServer]:
    server = SlackServer()
    yield server
    server.close()


# --- a local SMTP relay ----------------------------------------------------------


class SmtpServer:
    """A minimal SMTP responder: EHLO, AUTH PLAIN, STARTTLS, MAIL, RCPT, DATA, QUIT."""

    def __init__(
        self, *, user: str | None = None, password: str = "", starttls: ssl.SSLContext | None = None,
        implicit_tls: ssl.SSLContext | None = None, silent: bool = False,
    ) -> None:  # fmt: skip
        self.user, self.password, self.starttls_ctx, self.silent = user, password, starttls, silent
        self.messages: list[dict] = []
        self.commands: list[str] = []
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                try:
                    outer.serve(self, implicit_tls)
                except (OSError, ssl.SSLError):  # a client that hangs up (a refused certificate, a timeout)
                    pass

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def serve(self, handler: socketserver.StreamRequestHandler, implicit_tls: ssl.SSLContext | None) -> None:
        sock = handler.request
        if implicit_tls is not None:
            sock = implicit_tls.wrap_socket(sock, server_side=True)
        if self.silent:
            time.sleep(5)
            return
        rfile, wfile = sock.makefile("rb"), sock.makefile("wb")

        def send(line: str) -> None:
            wfile.write(line.encode() + b"\r\n")
            wfile.flush()

        send("220 fake.example ESMTP")
        mail_from, rcpts, authed = "", [], self.user is None
        while line := rfile.readline():
            text = line.decode().rstrip("\r\n")
            self.commands.append(text.split(" ", 1)[0].upper())
            verb = text.upper()
            if verb.startswith("EHLO"):
                caps = ["250-fake.example", "250-8BITMIME"]
                if self.starttls_ctx is not None and not isinstance(sock, ssl.SSLSocket):
                    caps.append("250-STARTTLS")
                if self.user is not None:
                    caps.append("250-AUTH PLAIN")
                send("\r\n".join(caps) + "\r\n250 SIZE 1000000")
            elif verb == "STARTTLS":
                send("220 ready")
                sock = self.starttls_ctx.wrap_socket(sock, server_side=True)  # type: ignore[union-attr]
                rfile, wfile = sock.makefile("rb"), sock.makefile("wb")
            elif verb.startswith("AUTH PLAIN"):
                _, user, password = base64.b64decode(text.split()[2]).decode().split("\0")
                authed = (user, password) == (self.user, self.password)
                send("235 ok" if authed else "535 5.7.8 authentication failed")
            elif verb.startswith("MAIL FROM"):
                if not authed:
                    send("530 5.7.0 authentication required")
                    continue
                mail_from, rcpts = text.split(":", 1)[1].split()[0].strip("<>"), []
                send("250 ok")
            elif verb.startswith("RCPT TO"):
                rcpts.append(text.split(":", 1)[1].strip().strip("<>"))
                send("250 ok")
            elif verb == "DATA":
                send("354 end with <CRLF>.<CRLF>")
                data = b""
                while (chunk := rfile.readline()) not in (b".\r\n", b""):
                    data += chunk[1:] if chunk.startswith(b"..") else chunk
                self.messages.append({"from": mail_from, "to": rcpts, "raw": data, "tls": isinstance(sock, ssl.SSLSocket)})
                send("250 queued")
            elif verb == "QUIT":
                send("221 bye")
                return
            else:
                send("250 ok")

    @property
    def mail(self) -> list[dict]:
        return [{**m, "msg": message_from_bytes(m["raw"], policy=policy.default)} for m in self.messages]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def smtp_factory() -> Iterator:
    made: list[SmtpServer] = []

    def make(**kw) -> SmtpServer:
        made.append(SmtpServer(**kw))
        return made[-1]

    yield make
    for s in made:
        s.close()


def smtp_env(server: SmtpServer, **extra: str) -> dict:
    env = {"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(server.port), "SMTP_FROM": "quill@example.org", "SMTP_TLS": "none", **extra}
    return {"extras": env}


# --- helpers -----------------------------------------------------------------------


def ready_meeting(client, notes: str = NOTES, title: str = "Budget sync") -> str:
    mid = seed_meeting(client, [("Ann", 0, 1500, "we agreed")], title)
    if notes:
        client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": notes, "source": "agent"})
    return mid


def add_slack(client, url: str, name: str = "Team chat", **extra) -> dict:
    r = client.post("/api/v1/destinations", json={"kind": "slack", "name": name, "config": {"url": url}, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def status_of(client, dest_id: str) -> dict:
    return next(d for d in client.get("/api/v1/destinations").json()["destinations"] if d["id"] == dest_id)


def no_retry_wait(client) -> None:
    state_of(client).features["destinations"].retry_delay = 0.0


# --- Slack ---------------------------------------------------------------------------


def test_active_slack_destination_gets_the_notes_on_notes_ready(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url)
    inactive = add_slack(client, slack.url + "-off", "Off", active=False)
    mid = ready_meeting(client)
    assert wait_for(lambda: slack.requests and status_of(client, d["id"])["last_status"] == "ok", 10)
    assert len(slack.requests) == 1  # the inactive one got nothing
    request = slack.requests[0]
    assert request["path"] == SECRET_PATH and request["type"].startswith("application/json")
    text = request["body"]["text"]
    assert set(request["body"]) == {"text"}
    assert text.startswith("*Budget sync*") and f"https://quill.test/#/meetings/{mid}" in text
    assert "*Summary*" in text and "*Budget* approved." in text and "• [ ] *Ann*" in text  # Slack mrkdwn
    assert "UTC" in text.splitlines()[1]
    done = status_of(client, d["id"])
    assert done["last_error"] is None and done["last_sent_at"]
    assert status_of(client, inactive["id"])["last_status"] is None


def test_the_notes_in_a_slack_message_stop_at_3000_characters(make_client, slack):
    client = make_client()
    add_slack(client, slack.url)
    ready_meeting(client, "## Notes\n" + "word " * 2000)
    assert wait_for(lambda: slack.requests, 10)
    text = slack.requests[0]["body"]["text"]
    notes_part = text.split("\n\n", 1)[1]
    assert len(notes_part) <= dest.SLACK_NOTES_MAX and notes_part.endswith("…")


def test_slack_special_characters_are_escaped(make_client, slack):
    client = make_client()
    add_slack(client, slack.url)
    ready_meeting(client, "Ping <!channel> & <@U123>", title="R&D <review>")
    assert wait_for(lambda: slack.requests, 10)
    text = slack.requests[0]["body"]["text"]
    assert "<!channel>" not in text and "&lt;!channel&gt; &amp;" in text and "*R&amp;D &lt;review&gt;*" in text


def test_saving_notes_does_not_wait_for_the_destination(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url)
    slack.delay = 1.5
    mid = seed_meeting(client, [("Ann", 0, 1000, "hi")])
    started = time.monotonic()
    assert client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": NOTES, "source": "agent"}).status_code == 200
    assert time.monotonic() - started < 1.0
    assert wait_for(lambda: status_of(client, d["id"])["last_status"] == "ok", 10)


def test_failures_are_recorded_without_the_url_and_never_raise(make_client, slack):
    client = make_client()
    no_retry_wait(client)
    d = add_slack(client, slack.url)
    slack.status = 404  # not retryable
    ready_meeting(client)
    assert wait_for(lambda: status_of(client, d["id"])["last_status"] == "error", 10)
    got = status_of(client, d["id"])
    assert got["last_error"] == "the destination answered HTTP 404" and len(slack.requests) == 1
    assert SECRET_PATH not in json.dumps(got) and got["last_sent_at"] is None

    slack.status, slack.requests[:] = 503, []  # retryable: tried twice
    ready_meeting(client, title="Second")
    assert wait_for(lambda: len(slack.requests) == 2, 10)
    assert wait_for(lambda: status_of(client, d["id"])["last_error"] == "the destination answered HTTP 503", 10)

    slack.status = 302  # a redirect is not followed
    slack.requests[:] = []
    ready_meeting(client, title="Third")
    assert wait_for(lambda: status_of(client, d["id"])["last_error"] == "the destination answered HTTP 302", 10)
    assert len(slack.requests) == 1

    slack.status = 200
    ready_meeting(client, title="Fourth")
    assert wait_for(lambda: status_of(client, d["id"])["last_status"] == "ok", 10)
    assert status_of(client, d["id"])["last_error"] is None  # a good delivery clears the error


def test_an_unreachable_destination_records_an_error_without_the_address(make_client):
    client = make_client()
    no_retry_wait(client)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    d = add_slack(client, f"http://127.0.0.1:{port}{SECRET_PATH}")
    ready_meeting(client)
    assert wait_for(lambda: status_of(client, d["id"])["last_status"] == "error", 10)
    error = status_of(client, d["id"])["last_error"]
    assert error == "could not reach the destination (ConnectError)" and SECRET_PATH not in error


def test_one_failing_destination_does_not_stop_the_others_or_the_hook(make_client, slack):
    client = make_client()
    state = state_of(client)
    no_retry_wait(client)
    broken = add_slack(client, "http://127.0.0.1:9/x", "Broken")
    corrupt = add_slack(client, slack.url + "-c", "Corrupt")
    state.db.execute("UPDATE destinations SET config_json='{}' WHERE id=?", (corrupt["id"],))  # raises KeyError inside
    good = add_slack(client, slack.url, "Good")
    ready_meeting(client)
    assert wait_for(lambda: status_of(client, good["id"])["last_status"] == "ok", 10)
    assert wait_for(lambda: status_of(client, broken["id"])["last_status"] == "error", 10)
    assert wait_for(lambda: status_of(client, corrupt["id"])["last_error"] == "unexpected error while sending", 10)
    client.portal.call(state.hooks.drain)


def test_a_meeting_without_notes_sends_nothing(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url)
    mid = ready_meeting(client, notes="")
    client.put(f"/api/v1/meetings/{mid}/notes", json={"markdown": "   \n", "source": "user"})
    time.sleep(0.3)
    client.portal.call(state_of(client).hooks.drain)
    assert slack.requests == [] and status_of(client, d["id"])["last_status"] is None


# --- the destination API ---------------------------------------------------------------


def test_get_never_returns_the_webhook_url_path(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url)
    assert d["config"] == {"url": f"127.0.0.1:{slack.port}"}
    assert set(d) == {"id", "kind", "name", "config", "active", "last_status", "last_error", "last_sent_at"}
    for text in (client.get("/api/v1/destinations").text, json.dumps(d)):
        assert SECRET_PATH not in text and "XXXXSECRETXXXX" not in text and "http://" not in text


def test_destination_validation(make_client):
    client = make_client()
    post = lambda **body: client.post("/api/v1/destinations", json=body)  # noqa: E731
    assert post(kind="teams", name="x", config={"url": "https://a.example/x"}).status_code == 422
    assert post(kind="slack", name="", config={"url": "https://a.example/x"}).status_code == 422
    assert post(kind="slack", name="x").status_code == 422
    for bad in (None, "", "ftp://a.example/x", "javascript:alert(1)", "https://user:pw@a.example/x", "a.example/x", "http://"):
        r = post(kind="slack", name="x", config={"url": bad})
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_config", bad
    assert client.get("/api/v1/destinations").json() == {"destinations": []}
    for method, path in (("get", "/api/v1/destinations"), ("post", "/api/v1/destinations"),
                         ("patch", "/api/v1/destinations/dst_aaaaaaaaaaaaaa"), ("delete", "/api/v1/destinations/dst_aaaaaaaaaaaaaa"),
                         ("post", "/api/v1/destinations/dst_aaaaaaaaaaaaaa/test"),
                         ("post", "/api/v1/meetings/not_aaaaaaaaaaaaaa/send")):  # fmt: skip
        assert getattr(client, method)(path, headers={"Authorization": "Bearer nope"}).status_code == 401, path


def test_patch_and_delete(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url)
    renamed = client.patch(f"/api/v1/destinations/{d['id']}", json={"name": "Ops", "active": False}).json()
    assert renamed["name"] == "Ops" and renamed["active"] is False
    # Sending back what GET showed leaves the stored address alone.
    kept = client.patch(f"/api/v1/destinations/{d['id']}", json={"config": d["config"]}).json()
    assert kept["config"] == d["config"]
    row = state_of(client).db.one("SELECT config_json FROM destinations WHERE id=?", (d["id"],))
    assert json.loads(row["config_json"]) == {"url": slack.url}
    new = client.patch(f"/api/v1/destinations/{d['id']}", json={"config": {"url": "https://hooks.example.org/new/path"}}).json()
    assert new["config"] == {"url": "hooks.example.org"}
    assert client.patch(f"/api/v1/destinations/{d['id']}", json={"config": {"url": "nonsense"}}).status_code == 400
    assert client.patch("/api/v1/destinations/dst_aaaaaaaaaaaaaa", json={"name": "x"}).status_code == 404
    assert client.delete(f"/api/v1/destinations/{d['id']}").status_code == 204
    assert client.delete(f"/api/v1/destinations/{d['id']}").status_code == 404
    assert client.get("/api/v1/destinations").json() == {"destinations": []}


def test_test_endpoint_sends_a_message_and_reports_failure(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url)
    ok = client.post(f"/api/v1/destinations/{d['id']}/test")
    assert ok.status_code == 200 and ok.json()["ok"] is True and ok.json()["destination"]["last_status"] == "ok"
    assert "Quill test message" in slack.requests[0]["body"]["text"]
    slack.status = 500
    bad = client.post(f"/api/v1/destinations/{d['id']}/test")
    assert bad.status_code == 502 and bad.json()["error"]["code"] == "delivery_failed"
    assert len(slack.requests) == 2  # no retry when a person is waiting
    assert SECRET_PATH not in bad.text and status_of(client, d["id"])["last_status"] == "error"
    assert client.post("/api/v1/destinations/dst_aaaaaaaaaaaaaa/test").status_code == 404


def test_send_a_meetings_notes_now(make_client, slack):
    client = make_client()
    d = add_slack(client, slack.url, active=False)  # an inactive destination can still be sent to by hand
    mid = ready_meeting(client)
    ok = client.post(f"/api/v1/meetings/{mid}/send", json={"destination_id": d["id"]})
    assert ok.status_code == 200 and ok.json() == {"ok": True} and len(slack.requests) == 1
    assert status_of(client, d["id"])["last_status"] == "ok"

    assert client.post(f"/api/v1/meetings/{mid}/send", json={}).status_code == 422
    both = client.post(f"/api/v1/meetings/{mid}/send", json={"destination_id": d["id"], "email_to": ["a@example.org"]})
    assert both.status_code == 422
    assert client.post(f"/api/v1/meetings/{mid}/send", json={"destination_id": "dst_aaaaaaaaaaaaaa"}).status_code == 404
    assert client.post("/api/v1/meetings/not_aaaaaaaaaaaaaa/send", json={"destination_id": d["id"]}).status_code == 404
    empty = seed_meeting(client, [("Ann", 0, 1000, "hi")])
    r = client.post(f"/api/v1/meetings/{empty}/send", json={"destination_id": d["id"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_notes"
    slack.status = 500
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"destination_id": d["id"]})
    assert r.status_code == 502 and r.json()["error"]["code"] == "delivery_failed"


# --- email ---------------------------------------------------------------------------


def test_email_needs_smtp_to_be_set(make_client):
    client = make_client()
    r = client.post("/api/v1/destinations", json={"kind": "email", "name": "Mail", "config": {"to": ["a@example.org"]}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_smtp"
    mid = ready_meeting(client)
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_smtp"
    # A host without a sender address is not usable either.
    half = make_client(extras={"SMTP_HOST": "127.0.0.1"})
    assert half.post("/api/v1/destinations", json={"kind": "email", "name": "M", "config": {"to": ["a@example.org"]}}).status_code == 409


def test_email_is_delivered_with_text_and_html(make_client, smtp_factory):
    smtp = smtp_factory()
    client = make_client(**smtp_env(smtp))
    d = client.post(
        "/api/v1/destinations", json={"kind": "email", "name": "Team", "config": {"to": ["ann@example.org", "Bob@example.org"]}}
    ).json()
    assert d["config"] == {"to": ["ann@example.org", "Bob@example.org"]}
    mid = ready_meeting(client, title="Budget <sync> & plans")
    assert wait_for(lambda: smtp.messages and status_of(client, d["id"])["last_status"] == "ok", 10)
    (mail,) = smtp.mail
    msg = mail["msg"]
    assert mail["from"] == "quill@example.org" and mail["to"] == ["ann@example.org", "Bob@example.org"]
    assert msg["Subject"] == "Budget <sync> & plans" and msg["From"] == "quill@example.org"
    assert msg.is_multipart() and msg.get_content_type() == "multipart/alternative"
    text, html_part = msg.get_body(("plain",)).get_content(), msg.get_body(("html",)).get_content()
    assert "**Budget** approved." in text  # the notes as written
    assert f"https://quill.test/#/meetings/{mid}" in text
    assert "<h1>Budget &lt;sync&gt; &amp; plans</h1>" in html_part and "<strong>Budget</strong> approved." in html_part
    assert "<h3>Summary</h3>" in html_part and "<li>☐ <strong>Ann</strong>: send the deck" in html_part
    assert "<script" not in html_part and "<sync>" not in html_part
    assert status_of(client, d["id"])["last_sent_at"]


def test_email_html_escapes_everything_but_its_own_markup():
    html = dest.md_to_html('# Hi\n<img src=x onerror=alert(1)>\n- one [link](https://a.example/?q="x"&y=1)\n- [bad](javascript:alert(1))')
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    assert '<a href="https://a.example/?q=&quot;x&quot;&amp;y=1">link</a>' in html
    assert "javascript:" in html and 'href="javascript' not in html


def test_email_recipients_are_checked(make_client, smtp_factory):
    client = make_client(**smtp_env(smtp_factory()))
    for to in ([], "ann@example.org", ["no-at-sign"], ["a@b"], ["a@example.org\r\nBcc: x@example.org"],
               ["a b@example.org"], ["a@example.org>"], [f"u{i}@example.org" for i in range(21)], [5]):  # fmt: skip
        r = client.post("/api/v1/destinations", json={"kind": "email", "name": "M", "config": {"to": to}})
        assert r.status_code in (400, 422), to
    assert client.get("/api/v1/destinations").json() == {"destinations": []}
    mid = ready_meeting(client)
    assert client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["bad"]}).status_code == 400


def test_send_to_addresses_without_a_destination(make_client, smtp_factory):
    smtp = smtp_factory()
    client = make_client(**smtp_env(smtp))
    mid = ready_meeting(client)
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["one@example.org", "ONE@example.org", "two@example.org"]})
    assert r.status_code == 200
    assert smtp.mail[0]["to"] == ["one@example.org", "two@example.org"]  # a repeated address once


def test_smtp_login_works_and_a_wrong_password_is_never_echoed(make_client, smtp_factory):
    smtp = smtp_factory(user="quill", password="s3cret-pw")
    client = make_client(**smtp_env(smtp, SMTP_USER="quill", SMTP_PASSWORD="s3cret-pw"))
    mid = ready_meeting(client)
    assert client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]}).status_code == 200
    assert len(smtp.messages) == 1

    bad = make_client(**smtp_env(smtp, SMTP_USER="quill", SMTP_PASSWORD="wrong-pw-123"))
    d = bad.post("/api/v1/destinations", json={"kind": "email", "name": "M", "config": {"to": ["a@example.org"]}}).json()
    r = bad.post(f"/api/v1/destinations/{d['id']}/test")
    assert r.status_code == 502
    assert "SMTPAuthenticationError" in r.json()["error"]["message"]
    assert "wrong-pw-123" not in r.text and "wrong-pw-123" not in json.dumps(status_of(bad, d["id"]))
    assert len(smtp.messages) == 1  # nothing was sent


def test_the_smtp_password_is_never_returned_by_the_api(make_client, smtp_factory):
    smtp = smtp_factory(user="quill", password="s3cret-pw")
    client = make_client(**smtp_env(smtp, SMTP_USER="quill", SMTP_PASSWORD="s3cret-pw"))
    d = client.post("/api/v1/destinations", json={"kind": "email", "name": "M", "config": {"to": ["a@example.org"]}}).json()
    ready_meeting(client)
    wait_for(lambda: smtp.messages, 10)
    everything = client.get("/api/v1/destinations").text + client.get("/api/v1/settings").text + json.dumps(d)
    assert "s3cret-pw" not in everything


def test_starttls_is_required_not_optional(make_client, smtp_factory):
    smtp = smtp_factory()  # offers no STARTTLS
    client = make_client(**smtp_env(smtp, SMTP_TLS="starttls"))
    mid = ready_meeting(client)
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]})
    assert r.status_code == 502 and "SMTPNotSupportedError" in r.json()["error"]["message"]
    assert smtp.messages == [] and "DATA" not in smtp.commands  # never fell back to plain text


def test_the_server_is_unreachable(make_client):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    client = make_client(extras={"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(port), "SMTP_FROM": "q@example.org", "SMTP_TLS": "none"})
    mid = ready_meeting(client)
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]})
    assert r.status_code == 502 and r.json()["error"]["code"] == "delivery_failed"


def test_a_relay_that_never_answers_times_out(make_client, smtp_factory, monkeypatch):
    smtp = smtp_factory(silent=True)
    monkeypatch.setattr(dest, "SMTP_TIMEOUT_S", 0.5)
    client = make_client(**smtp_env(smtp))
    mid = ready_meeting(client)
    started = time.monotonic()
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]})
    assert r.status_code == 502 and time.monotonic() - started < 4


async def test_smtp_runs_in_a_worker_thread(tmp_path, monkeypatch):
    state = AppState.create(make_config(tmp_path, extras={"SMTP_HOST": "h", "SMTP_FROM": "q@example.org"}), engine=FakeEngine())
    seen = []
    monkeypatch.setattr(dest.Smtp, "send", lambda self, *a: seen.append(threading.get_ident()))
    await state.features["destinations"].send_email(["a@example.org"], dest.Message("T", "", "", "n"))
    assert seen and seen[0] != threading.get_ident()
    state.db.close()


@pytest.fixture
def tls_material(tmp_path: Path, monkeypatch) -> ssl.SSLContext:
    if shutil.which("openssl") is None:
        pytest.skip("openssl is needed to make a test certificate")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2",
         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
        check=True, capture_output=True,
    )  # fmt: skip
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))  # the only certificate the client trusts
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    return server


def test_starttls_and_implicit_tls_deliver_over_an_encrypted_connection(make_client, smtp_factory, tls_material):
    for mode, kw in (("starttls", {"starttls": tls_material}), ("tls", {"implicit_tls": tls_material})):
        smtp = smtp_factory(**kw)
        client = make_client(extras={"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(smtp.port), "SMTP_FROM": "q@example.org", "SMTP_TLS": mode})
        mid = ready_meeting(client)
        r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]})
        assert r.status_code == 200, (mode, r.text)
        assert smtp.messages[0]["tls"] is True, mode


def test_an_untrusted_certificate_is_refused(make_client, smtp_factory, tls_material, monkeypatch):
    smtp = smtp_factory(starttls=tls_material)
    monkeypatch.delenv("SSL_CERT_FILE")  # now nobody trusts that certificate
    client = make_client(extras={"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(smtp.port), "SMTP_FROM": "q@example.org", "SMTP_TLS": "starttls"})
    mid = ready_meeting(client)
    r = client.post(f"/api/v1/meetings/{mid}/send", json={"email_to": ["a@example.org"]})
    assert r.status_code == 502 and "SSLCertVerificationError" in r.json()["error"]["message"]
    assert smtp.messages == []


def test_smtp_settings_from_the_environment():
    from quill_server.config import Config

    def smtp(**extras):
        return dest.Smtp.from_config(Config(extras=extras))

    assert smtp() is None and smtp(SMTP_HOST="h") is None  # no sender
    s = smtp(SMTP_HOST="h", SMTP_FROM="q@example.org")
    assert (s.port, s.tls, s.user) == (587, "starttls", "")
    assert smtp(SMTP_HOST="h", SMTP_FROM="q@example.org", SMTP_TLS="TLS").port == 465
    assert smtp(SMTP_HOST="h", SMTP_FROM="q@example.org", SMTP_TLS="none").port == 25
    assert smtp(SMTP_HOST="h", SMTP_FROM="q@example.org", SMTP_TLS="bogus").tls == "starttls"  # never silently plain
    assert smtp(SMTP_HOST="h", SMTP_FROM="q@example.org", SMTP_PORT="2525").port == 2525
    assert smtp(SMTP_HOST="h", SMTP_FROM="q@example.org", SMTP_PORT="x").port == 587
    assert smtp(SMTP_HOST="h", SMTP_USER="me@example.org").sender == "me@example.org"  # the login is the sender
    assert smtp(SMTP_HOST="h", SMTP_USER="me", SMTP_FROM="bad\r\nfrom") is None
