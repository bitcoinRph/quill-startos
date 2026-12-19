"""Jitsi rooms: the info route, the default domain setting and unguessable room names."""

from __future__ import annotations

import math

from quill_server.bot.urls import parse_allowlist, parse_jitsi_url
from quill_server.features import jitsi

from .conftest import state_of

DOMAINS = ("meet.example.com", "jitsi.example.org:8443")


def test_word_list_is_clean_and_the_names_have_enough_entropy():
    assert len(jitsi.WORDS) == len(set(jitsi.WORDS)) >= 256
    assert all(w.isascii() and w.isalpha() and w == w.lower() for w in jitsi.WORDS)
    words_bits = 3 * math.log2(len(jitsi.WORDS))
    suffix_bits = jitsi.GENERATED_SUFFIX * math.log2(len(jitsi.SUFFIX_ALPHABET))
    assert words_bits + suffix_bits >= 40  # a generated name
    assert jitsi.NAMED_SUFFIX * math.log2(len(jitsi.SUFFIX_ALPHABET)) >= 39  # a name with a readable prefix
    assert len(set(jitsi.SUFFIX_ALPHABET)) == len(jitsi.SUFFIX_ALPHABET) and not set("ilo01") & set(jitsi.SUFFIX_ALPHABET)


def test_generated_names_are_three_words_and_a_suffix_and_do_not_repeat():
    names = {jitsi.room_name() for _ in range(500)}
    assert len(names) == 500
    for name in names:
        *words, suffix = name.split("-")
        assert len(words) == 3 and all(w in jitsi.WORDS for w in words)
        assert len(suffix) == jitsi.GENERATED_SUFFIX and set(suffix) <= set(jitsi.SUFFIX_ALPHABET)


def test_a_requested_name_becomes_a_safe_prefix_with_a_random_suffix():
    assert jitsi.room_name("Weekly Sync!").startswith("weekly-sync-") and len(jitsi.room_name("Weekly Sync!")) == len("weekly-sync-") + 8
    assert jitsi.room_name("Weekly Sync!") != jitsi.room_name("Weekly Sync!")
    long = jitsi.room_name("x" * 200)
    assert long.startswith("x" * jitsi.MAX_SLUG + "-") and len(long) == jitsi.MAX_SLUG + 1 + jitsi.NAMED_SUFFIX
    for hostile in ("../../etc/passwd", "a/b?c=d#e", "  ", "!!!", "ünï cödé", "\x00\n"):
        name = jitsi.room_name(hostile)
        assert name.replace("-", "").isalnum() and name == name.lower() and "/" not in name and ".." not in name, hostile
    assert jitsi.room_name("!!!").count("-") == 3  # nothing usable: back to three words


def test_info_when_jitsi_is_off(client):
    assert client.get("/api/v1/jitsi").json() == {
        "enabled": False, "domains": [], "default_domain": None, "bot_name": "Quill Notetaker",
    }  # fmt: skip
    r = client.post("/api/v1/jitsi/rooms", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "jitsi_disabled"


def test_info_reads_the_allowed_domains_from_the_config(make_client):
    client = make_client(jitsi_domains=DOMAINS, bot_name="Scribe")
    assert client.get("/api/v1/jitsi").json() == {
        "enabled": True, "domains": list(DOMAINS), "default_domain": "meet.example.com", "bot_name": "Scribe",
    }  # fmt: skip


def test_rooms_are_made_on_the_default_domain_and_the_bot_accepts_them(make_client):
    client = make_client(jitsi_domains=DOMAINS)
    allowed = parse_allowlist(DOMAINS)
    r = client.post("/api/v1/jitsi/rooms", json={})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"domain", "room", "url"} and body["domain"] == "meet.example.com"
    assert body["url"] == f"https://meet.example.com/{body['room']}"
    assert parse_jitsi_url(body["url"], allowed).room == body["room"]  # what the bot would accept

    assert client.put("/api/v1/settings/jitsi.default_domain", json={"value": "Jitsi.Example.org:8443"}).status_code == 200
    assert client.get("/api/v1/settings/jitsi.default_domain").json()["value"] == "jitsi.example.org:8443"
    other = client.post("/api/v1/jitsi/rooms", json={"name": "Design review"}).json()
    assert other["domain"] == "jitsi.example.org:8443" and other["room"].startswith("design-review-")
    assert parse_jitsi_url(other["url"], allowed).hostname == "jitsi.example.org"
    assert client.get("/api/v1/jitsi").json()["default_domain"] == "jitsi.example.org:8443"

    assert client.post("/api/v1/jitsi/rooms").status_code == 200  # no body at all


def test_the_default_domain_setting_only_takes_allowed_domains(make_client):
    client = make_client(jitsi_domains=DOMAINS)
    assert client.get("/api/v1/settings/jitsi.default_domain").json()["value"] == ""
    for bad in ("evil.example.net", "meet.example.com:444", 5):
        r = client.put("/api/v1/settings/jitsi.default_domain", json={"value": bad})
        assert r.status_code == 422, bad
    assert client.put("/api/v1/settings/jitsi.default_domain", json={"value": ""}).status_code == 200  # back to the first


def test_a_default_that_left_the_allowlist_falls_back_to_the_first_domain(make_client):
    client = make_client(jitsi_domains=DOMAINS)
    state_of(client).settings.db.execute(
        "INSERT INTO settings(key, value_json, updated_at) VALUES ('jitsi.default_domain', '\"gone.example.net\"', 't')"
    )
    assert client.get("/api/v1/jitsi").json()["default_domain"] == "meet.example.com"


def test_jitsi_routes_need_auth(make_client):
    client = make_client(jitsi_domains=DOMAINS)
    bad = {"Authorization": "Bearer nope"}
    assert client.get("/api/v1/jitsi", headers=bad).status_code == 401
    assert client.post("/api/v1/jitsi/rooms", headers=bad).status_code == 401
