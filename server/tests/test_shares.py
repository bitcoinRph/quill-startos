"""Share links: hashed tokens, one public endpoint that leaks nothing, revocation, expiry and rate limiting."""

from __future__ import annotations

import hashlib
import json

import pytest

from quill_server.features import shares as shares_module
from quill_server.util import iso

from .conftest import publish_agent, seed_meeting, state_of, use_key

PUBLIC = "/api/v1/public/shares/"
ANON = {"Authorization": ""}


@pytest.fixture
def shared(client):
    mid = seed_meeting(client, [("Ann", 0, 1500, "we agreed on the budget"), ("Bob", 1600, 3000, "ship in march")], "Budget sync")
    state = state_of(client)
    state.meetings.update(
        mid, user_notes_md="PRIVATE user note about Carl", attendees=[{"name": "Carl", "email": "carl@secret.example"}]
    )
    publish_agent(client, mid, "## Summary\nBudget approved.")
    use_key(client)
    return client, mid


def make_share(client, mid, **body):
    r = client.post(f"/api/v1/meetings/{mid}/shares", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_create_returns_a_token_once_and_the_database_keeps_only_its_hash(shared):
    client, mid = shared
    share = make_share(client, mid, include_transcript=True)
    token = share["token"]
    assert len(token) == 32 and token.replace("-", "").replace("_", "").isalnum()
    assert share["url"] == f"https://quill.test/#/s/{token}"
    assert share["id"].startswith("shr_") and share["include_transcript"] is True and share["active"] is True

    row = state_of(client).db.one("SELECT * FROM shares WHERE id=?", (share["id"],))
    assert row["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in json.dumps(row)  # nowhere in the row

    listed = client.get(f"/api/v1/meetings/{mid}/shares").json()["shares"]
    assert [s["id"] for s in listed] == [share["id"]] and "token" not in listed[0] and "url" not in listed[0]
    assert token not in client.get(f"/api/v1/meetings/{mid}/shares").text


def test_the_url_falls_back_to_the_request_address_without_a_public_url(make_client):
    client = make_client(public_url="")
    mid = seed_meeting(client, [("Ann", 0, 1000, "hi")])
    share = make_share(client, mid)
    assert share["url"] == f"http://testserver/#/s/{share['token']}"


def test_the_public_endpoint_returns_only_the_contract_fields(shared):
    client, mid = shared
    share = make_share(client, mid, include_transcript=True)
    r = client.get(PUBLIC + share["token"], headers=ANON)  # no credentials at all
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"title", "started_at", "duration_ms", "speakers", "notes_md", "transcript"}
    assert body["title"] == "Budget sync" and body["speakers"] == ["Ann", "Bob"]
    assert body["notes_md"] == "## Summary\nBudget approved."
    assert body["transcript"] == [
        {"speaker": "Ann", "start_ms": 0, "end_ms": 1500, "text": "we agreed on the budget"},
        {"speaker": "Bob", "start_ms": 1600, "end_ms": 3000, "text": "ship in march"},
    ]
    for secret in ("PRIVATE", "Carl", "carl@secret.example", mid, share["id"]):
        assert secret not in r.text, secret
    assert r.headers["cache-control"] == "private, no-store" and "noindex" in r.headers["x-robots-tag"]


def test_without_include_transcript_no_transcript_is_returned(shared):
    client, mid = shared
    share = make_share(client, mid)  # the default is notes only
    assert share["include_transcript"] is False
    body = client.get(PUBLIC + share["token"], headers=ANON).json()
    assert "transcript" not in body and set(body) == {"title", "started_at", "duration_ms", "speakers", "notes_md"}
    assert "budget" not in json.dumps(body).replace("Budget", "")  # not even by accident
    assert "we agreed" not in json.dumps(body) and "ship in march" not in json.dumps(body)


def test_revoked_expired_unknown_and_malformed_tokens_give_the_same_404(shared):
    client, mid = shared
    state = state_of(client)
    revoked = make_share(client, mid)
    expired = make_share(client, mid, expires_in_days=1)
    live = make_share(client, mid, expires_in_days=7)
    assert client.get(PUBLIC + live["token"], headers=ANON).status_code == 200

    assert client.delete(f"/api/v1/shares/{revoked['id']}").status_code == 204
    state.db.execute("UPDATE shares SET expires_at=? WHERE id=?", ("2020-01-01T00:00:00Z", expired["id"]))
    unknown = "A" * 32
    bodies = set()
    for token in (revoked["token"], expired["token"], unknown, "short", "x" * 33, "a b"):
        r = client.get(PUBLIC + token, headers=ANON)
        assert r.status_code == 404, token
        bodies.add(r.text)
    assert len(bodies) == 1  # nothing tells the cases apart
    assert json.loads(bodies.pop())["error"]["code"] == "not_found"
    assert client.get(PUBLIC + "../../etc/passwd", headers=ANON).status_code == 404  # no route at all
    assert client.get(PUBLIC + live["token"], headers=ANON).status_code == 200  # others are unaffected


def test_a_revoked_share_shows_when_in_the_list_and_revoking_twice_is_fine(shared):
    client, mid = shared
    share = make_share(client, mid, expires_in_days=3)
    assert share["expires_at"] and share["revoked_at"] is None
    assert client.delete(f"/api/v1/shares/{share['id']}").status_code == 204
    assert client.delete(f"/api/v1/shares/{share['id']}").status_code == 204
    (listed,) = client.get(f"/api/v1/meetings/{mid}/shares").json()["shares"]
    assert listed["active"] is False and listed["revoked_at"]
    assert client.delete("/api/v1/shares/shr_aaaaaaaaaaaaaa").status_code == 404
    assert client.delete("/api/v1/shares/nonsense").status_code == 404


def test_validation_and_auth_on_the_managing_routes(shared):
    client, mid = shared
    assert client.post(f"/api/v1/meetings/{mid}/shares", json={"expires_in_days": 0}).status_code == 422
    assert client.post(f"/api/v1/meetings/{mid}/shares", json={"expires_in_days": "soon"}).status_code == 422
    assert client.post("/api/v1/meetings/not_aaaaaaaaaaaaaa/shares", json={}).status_code == 404
    assert client.get("/api/v1/meetings/not_aaaaaaaaaaaaaa/shares").status_code == 404
    for method, path in (("get", f"/api/v1/meetings/{mid}/shares"), ("post", f"/api/v1/meetings/{mid}/shares"),
                         ("delete", "/api/v1/shares/shr_aaaaaaaaaaaaaa")):  # fmt: skip
        assert getattr(client, method)(path, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_the_token_is_compared_in_constant_time(shared, monkeypatch):
    client, mid = shared
    share = make_share(client, mid)
    calls = []
    real = shares_module.hmac.compare_digest
    monkeypatch.setattr(shares_module.hmac, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
    assert client.get(PUBLIC + share["token"], headers=ANON).status_code == 200
    assert calls == [(hashlib.sha256(share["token"].encode()).hexdigest(),) * 2]


def test_the_public_endpoint_is_rate_limited_per_client(shared):
    client, mid = shared
    share = make_share(client, mid)
    codes = [client.get(PUBLIC + share["token"], headers=ANON).status_code for _ in range(shares_module.PUBLIC_REQUESTS + 5)]
    assert codes[: shares_module.PUBLIC_REQUESTS] == [200] * shares_module.PUBLIC_REQUESTS
    assert set(codes[shares_module.PUBLIC_REQUESTS :]) == {429}
    blocked = client.get(PUBLIC + "A" * 32, headers=ANON)  # guessing is limited the same way
    assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "too_many_requests"
    assert client.get(f"/api/v1/meetings/{mid}/shares").status_code == 200  # the managing API is not limited


def test_deleting_a_meeting_removes_its_shares(shared):
    client, mid = shared
    share = make_share(client, mid)
    assert client.delete(f"/api/v1/meetings/{mid}").status_code == 204
    assert state_of(client).db.scalar("SELECT COUNT(*) FROM shares") == 0
    assert client.get(PUBLIC + share["token"], headers=ANON).status_code == 404


def test_expiry_uses_the_clock_not_just_the_stored_flag(shared):
    client, mid = shared
    share = make_share(client, mid, expires_in_days=2)
    state_of(client).db.execute("UPDATE shares SET expires_at=?", (iso(),))  # expires this very second
    assert client.get(PUBLIC + share["token"], headers=ANON).status_code == 404


def test_the_limiter_forgets_quiet_addresses():
    limiter = shares_module.RequestLimiter(3, 60.0)
    limiter.SWEEP_ABOVE = 10
    for i in range(50):
        limiter.fail(f"10.0.0.{i}", now=1000.0)
    limiter.fail("10.9.9.9", now=2000.0)  # a minute and more later: the quiet ones are dropped
    assert list(limiter._failures) == ["10.9.9.9"]
    for _ in range(3):
        limiter.fail("10.9.9.9", now=2001.0)
    assert limiter.blocked("10.9.9.9", now=2002.0) and not limiter.blocked("10.0.0.1", now=2002.0)
