"""Vocabulary (docs/quill-0.2.md 3.3): whole-word, case-insensitive corrections applied before text is stored."""

from __future__ import annotations

import pytest

from quill_server.features.vocabulary import apply_corrections, compile_corrections

from .conftest import state_of


def fix(text: str, *pairs: tuple[str, str]) -> str:
    return apply_corrections(text, compile_corrections(list(pairs)))


def test_replaces_whole_words_regardless_of_case():
    assert fix("Kubernetes is KUBERNETES, kubernetes!", ("kubernetes", "Kubernetes")) == "Kubernetes is Kubernetes, Kubernetes!"
    assert fix("the cat concatenated cats", ("cat", "dog")) == "the dog concatenated cats"  # no match inside words
    assert fix("a1 a", ("a", "b")) == "a1 b"  # a digit touching it is part of the word
    assert fix("(cat) cat. cat's", ("cat", "dog")) == "(dog) dog. dog's"  # punctuation is a boundary


def test_phrases_with_spaces_and_punctuation_and_regex_characters():
    assert fix("we use open a i and c++ daily", ("open a i", "OpenAI")) == "we use OpenAI and c++ daily"
    assert fix("is that a.b or axb", ("a.b", "A.B")) == "is that A.B or axb"  # the dot is literal
    assert fix("say k 8 s now", ("k 8 s", "K8s")) == "say K8s now"


def test_longest_phrase_wins_and_replacements_are_not_corrected_again():
    pairs = [("new york", "NYC"), ("new york city", "New York City"), ("nyc", "should not apply")]
    assert fix("in New York City today", *pairs) == "in New York City today"
    assert fix("in new york today", *pairs) == "in NYC today"  # NYC is not run through "nyc" again
    assert fix("hello", *pairs) == "hello" and fix("", *pairs) == ""
    assert fix("unchanged", ) == "unchanged"


def test_crud_and_the_correction_applies_to_stored_segments(make_client):
    client = make_client()
    state = state_of(client)
    assert client.get("/api/v1/vocabulary").json() == {"entries": []}
    made = client.post("/api/v1/vocabulary", json={"heard": " sherpa onyx ", "written": "sherpa-onnx"})
    assert made.status_code == 201
    entry = made.json()
    assert entry["id"].startswith("voc_") and len(entry["id"]) == 18
    assert entry["heard"] == "sherpa onyx" and entry["written"] == "sherpa-onnx"  # trimmed
    assert client.get("/api/v1/vocabulary").json()["entries"] == [entry]
    assert state.features["vocabulary"].terms() == ["sherpa-onnx"]

    mid = client.post("/api/v1/meetings", json={"title": "V"}).json()["id"]
    seg = state.meetings.add_segment(mid, track_id="t", speaker="A", start_ms=0, end_ms=900, text="we use Sherpa Onyx today", words=None)
    assert seg["text"] == "we use sherpa-onnx today"
    assert client.get(f"/api/v1/meetings/{mid}/transcript?format=json").json()["segments"][0]["text"] == "we use sherpa-onnx today"
    # The offline path stores through replace_segments: corrected as well.
    state.meetings.replace_segments(mid, [{"track_id": "t", "speaker": "A", "start_ms": 0, "end_ms": 5, "text": "sherpa onyx"}])
    assert state.meetings.segments(mid)[0]["text"] == "sherpa-onnx"

    assert client.delete(f"/api/v1/vocabulary/{entry['id']}").status_code == 204
    assert client.delete(f"/api/v1/vocabulary/{entry['id']}").status_code == 404
    seg = state.meetings.add_segment(mid, track_id="t", speaker="A", start_ms=0, end_ms=900, text="sherpa onyx", words=None)
    assert seg["text"] == "sherpa onyx"  # removed entries stop applying at once


@pytest.mark.parametrize(
    "body",
    [{"heard": "", "written": "x"}, {"heard": "x", "written": ""}, {"heard": "  ", "written": "x"},
     {"heard": "a" * 81, "written": "x"}, {"heard": "x", "written": "b" * 81}],
)  # fmt: skip
def test_both_fields_are_one_to_eighty_characters(client, body):
    assert client.post("/api/v1/vocabulary", json=body).status_code == 422
    assert client.get("/api/v1/vocabulary").json() == {"entries": []}


def test_limits_are_inclusive_and_a_heard_phrase_is_unique_ignoring_case(client):
    assert client.post("/api/v1/vocabulary", json={"heard": "a" * 80, "written": "b" * 80}).status_code == 201
    assert client.post("/api/v1/vocabulary", json={"heard": "Foo", "written": "FOO"}).status_code == 201
    dup = client.post("/api/v1/vocabulary", json={"heard": "foo", "written": "Foo"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "entry_exists"
    assert client.post("/api/v1/vocabulary", json={"written": "x"}).status_code == 422


def test_routes_need_auth(client):
    client.headers.pop("Authorization")
    assert client.get("/api/v1/vocabulary").status_code == 401
    assert client.post("/api/v1/vocabulary", json={"heard": "a", "written": "b"}).status_code == 401
    assert client.delete("/api/v1/vocabulary/voc_aaaaaaaaaaaaaa").status_code == 401


def test_terms_lists_each_written_value_once(client):
    for heard, written in (("kube", "Kubernetes"), ("kubernetes", "Kubernetes"), ("grafana", "Grafana")):
        client.post("/api/v1/vocabulary", json={"heard": heard, "written": written})
    assert state_of(client).features["vocabulary"].terms() == ["Grafana", "Kubernetes"]
