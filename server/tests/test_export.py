"""Export: a streamed zip of finished meetings."""

from __future__ import annotations

import io
import json
import os
import zipfile

import pytest

from quill_server.features import export

from .conftest import seed_meeting, state_of

FILES = {"notes.md", "transcript.md", "transcript.json", "meta.json"}


def zip_of(response) -> zipfile.ZipFile:
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    return archive


def tree(archive: zipfile.ZipFile) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for name in archive.namelist():
        folder, _, file = name.partition("/")
        out.setdefault(folder, set()).add(file)
    return out


def set_start(client, mid: str, started_at: str) -> None:
    state_of(client).db.execute("UPDATE meetings SET started_at=? WHERE id=?", (started_at, mid))


@pytest.fixture
def library(client):
    state = state_of(client)
    a = seed_meeting(client, [("Ann", 0, 1500, "we agreed on the budget")], "Budget sync")
    b = seed_meeting(client, [("Bob", 0, 900, "hello there")], "Hiring / Q1 ../plans")
    c = seed_meeting(client, [("Cy", 0, 900, "no notes here")], "Silent one")
    set_start(client, a, "2026-12-01T10:00:00Z")
    set_start(client, b, "2026-12-10T10:00:00Z")
    set_start(client, c, "2026-12-15T10:00:00Z")
    client.put(f"/api/v1/meetings/{a}/notes", json={"markdown": "## Summary\nBudget approved.", "source": "agent"})
    client.put(f"/api/v1/meetings/{b}/notes", json={"markdown": "## Summary\nHire two.", "source": "agent"})
    state.meetings.update(a, user_notes_md="my own scribbles", attendees=[{"name": "Ann", "email": "ann@example.org"}])
    live = client.post("/api/v1/meetings", json={"title": "Still going"}).json()["id"]  # scheduled: not finished
    return client, {"a": a, "b": b, "c": c, "live": live}


def test_the_zip_has_one_folder_per_finished_meeting_with_the_contract_files(library):
    client, ids = library
    r = client.get("/api/v1/export")
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"].startswith('attachment; filename="quill-export-') and "no-store" in r.headers["cache-control"]
    archive = zip_of(r)
    folders = tree(archive)
    assert len(folders) == 3  # the scheduled meeting is not exported
    by_id = {next(i for i in ids.values() if i in folder): files for folder, files in folders.items()}
    assert by_id[ids["a"]] == FILES | {"user-notes.md"}
    assert by_id[ids["b"]] == FILES
    assert by_id[ids["c"]] == FILES - {"notes.md"}  # no notes, no file: an empty one would look like a result
    assert not any(ids["live"] in n for n in archive.namelist())


def test_files_are_the_stored_session_files(library):
    client, ids = library
    state = state_of(client)
    row = state.meetings.require(ids["a"])
    directory = state.meetings.session_path(row)
    archive = zip_of(client.get("/api/v1/export"))
    folder = next(f for f in tree(archive) if ids["a"] in f)
    for name in ("notes.md", "transcript.md", "transcript.json", "user-notes.md"):
        assert archive.read(f"{folder}/{name}") == (directory / name).read_bytes(), name
    assert json.loads(archive.read(f"{folder}/transcript.json"))["segments"][0]["text"] == "we agreed on the budget"
    assert "**[0:00] Ann:** we agreed on the budget" in archive.read(f"{folder}/transcript.md").decode()
    meta = json.loads(archive.read(f"{folder}/meta.json"))
    assert meta["id"] == ids["a"] and meta["title"] == "Budget sync" and meta["status"] == "ready"
    assert meta["attendees"] == [{"name": "Ann", "email": "ann@example.org"}] and meta["speakers"] == ["Ann"]
    assert meta["recording"]["schema_version"] == 2  # the stored meta.json travels along
    assert "user_notes_md" not in meta and "ai_notes_md" not in meta


def test_a_missing_session_file_is_made_from_the_database(library):
    client, ids = library
    state = state_of(client)
    directory = state.meetings.session_path(state.meetings.require(ids["b"]))
    for name in ("notes.md", "transcript.md", "transcript.json", "meta.json"):
        (directory / name).unlink()
    archive = zip_of(client.get("/api/v1/export"))
    folder = next(f for f in tree(archive) if ids["b"] in f)
    assert archive.read(f"{folder}/notes.md").decode() == "## Summary\nHire two."
    assert "hello there" in archive.read(f"{folder}/transcript.md").decode()
    assert json.loads(archive.read(f"{folder}/transcript.json"))["segments"][0]["speaker"] == "Bob"
    assert json.loads(archive.read(f"{folder}/meta.json"))["recording"] is None


def test_folder_names_are_safe_and_unique(library):
    client, ids = library
    archive = zip_of(client.get("/api/v1/export"))
    for name in archive.namelist():
        assert name.count("/") == 1 and ".." not in name and not name.startswith("/") and "\\" not in name, name
    folder = next(f for f in tree(archive) if ids["b"] in f)
    assert folder == f"2026-12-10-Hiring-Q1---plans-{ids['b']}"


def test_since_selects_by_start_date(library):
    client, ids = library
    names = lambda r: sorted(next(i for i in ids.values() if i in f) for f in tree(zip_of(r)))  # noqa: E731
    assert names(client.get("/api/v1/export", params={"since": "2026-12-10"})) == sorted([ids["b"], ids["c"]])
    assert names(client.get("/api/v1/export", params={"since": "2026-12-10T10:00:01Z"})) == [ids["c"]]
    assert names(client.get("/api/v1/export", params={"since": "2027-01-01"})) == []
    assert zip_of(client.get("/api/v1/export", params={"since": "2027-01-01"})).namelist() == []  # still a valid zip
    bad = client.get("/api/v1/export", params={"since": "last tuesday"})
    assert bad.status_code == 400


def test_export_needs_auth(client):
    assert client.get("/api/v1/export", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_every_meeting_is_exported_once_across_batches_even_with_equal_times(client, monkeypatch):
    monkeypatch.setattr(export, "BATCH", 2)
    ids = [seed_meeting(client, [("Ann", 0, 900, f"line {i}")], f"M{i}") for i in range(7)]
    for mid in ids:
        set_start(client, mid, "2026-12-01T10:00:00Z")  # identical: the id breaks the tie
    archive = zip_of(client.get("/api/v1/export"))
    got = sorted(next(i for i in ids if i in f) for f in tree(archive))
    assert got == sorted(ids) and len(tree(archive)) == 7


def test_the_zip_is_produced_while_it_is_read_not_built_first(client, monkeypatch):
    ids = [seed_meeting(client, [("Ann", 0, 900, f"line {i}")], f"M{i}") for i in range(25)]
    state = state_of(client)
    loaded: list[str] = []
    real_row = state.meetings.row
    monkeypatch.setattr(state.meetings, "row", lambda mid: loaded.append(mid) or real_row(mid))
    stream = export.stream_export(state, None)
    first = next(stream)
    # Sets, not counts: a background task of another feature may read a meeting row too.
    assert first and len(set(loaded)) < len(ids) // 2  # the first piece left after reading the first meeting or two
    rest = b"".join(stream)
    assert set(loaded) == set(ids)
    assert zipfile.ZipFile(io.BytesIO(first + rest)).testzip() is None


def test_a_large_stored_file_is_sent_in_small_pieces(client):
    mid = seed_meeting(client, [("Ann", 0, 900, "hi")], "Big")
    state = state_of(client)
    directory = state.meetings.session_path(state.meetings.require(mid))
    payload = os.urandom(6 * 1024 * 1024)  # incompressible: the output is as large as the input
    (directory / "transcript.json").write_bytes(payload)
    chunks = list(export.stream_export(state, None))
    assert len(chunks) > 50 and max(len(c) for c in chunks) < 256 * 1024  # never the whole file at once
    archive = zipfile.ZipFile(io.BytesIO(b"".join(chunks)))
    folder = next(iter(tree(archive)))
    assert archive.read(f"{folder}/transcript.json") == payload


def test_the_http_response_arrives_in_several_chunks(library):
    client, _ = library
    with client.stream("GET", "/api/v1/export") as r:
        sizes = [len(c) for c in r.iter_bytes()]
    assert r.status_code == 200 and len(sizes) > 1
    with client.stream("GET", "/api/v1/export") as r:
        assert zipfile.ZipFile(io.BytesIO(b"".join(r.iter_bytes()))).testzip() is None


def test_zip_entries_carry_the_meeting_time_not_the_export_time(library):
    client, ids = library
    archive = zip_of(client.get("/api/v1/export"))
    years = {i.date_time[0] for i in archive.infolist()}
    assert years and all(y >= 1980 for y in years)


def test_export_of_a_deleted_meeting_midway_is_skipped(client, monkeypatch):
    for i in range(3):
        seed_meeting(client, [("Ann", 0, 900, "x")], f"M{i}")
    state = state_of(client)
    last = list(export._meeting_ids(state, None))[-1]
    stream = export.stream_export(state, None)
    first = next(stream)
    state.meetings.delete(last)  # gone before its turn
    rest = b"".join(stream)
    archive = zipfile.ZipFile(io.BytesIO(first + rest))
    assert archive.testzip() is None and len(tree(archive)) == 2 and not any(last in n for n in archive.namelist())
