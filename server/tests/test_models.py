from __future__ import annotations

import contextlib
import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from quill_server import models
from quill_server.config import Config
from quill_server.models import (
    VAD_ID,
    ChecksumError,
    ModelManager,
    ModelSpec,
    UnsafeArchiveError,
    extract_asr_files,
)

FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")


def make_archive(members: dict[str, bytes], dest: Path) -> bytes:
    with tarfile.open(dest, "w:bz2") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return dest.read_bytes()


def fetcher(blobs: dict[str, bytes]):
    @contextlib.contextmanager
    def fetch(url: str):
        data = blobs[url]
        yield len(data), iter([data[i : i + 7] for i in range(0, len(data), 7)])

    return fetch


def spec(model_id: str, blob: bytes, kind: str, sha: str | None = None) -> ModelSpec:
    return ModelSpec(model_id, (f"https://x/{model_id}",), (sha or hashlib.sha256(blob).hexdigest(),), len(blob), kind)


def manager(tmp_path: Path, specs, blobs, **cfg) -> ModelManager:
    config = Config(models_dir=tmp_path / "models", data_dir=tmp_path / "data", **cfg)
    config.models_dir.mkdir(parents=True)
    return ModelManager(config, {s.id: s for s in specs}, fetcher(blobs))


GOOD = {f"pkg/{n}": n.encode() * 3 for n in FILES} | {"pkg/test_wavs/en.wav": b"wav"}


def test_install_extracts_only_four_files_and_vad(tmp_path):
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    vad = b"onnx-bytes"
    specs = [spec("asr", archive, "archive"), spec(VAD_ID, vad, "file")]
    m = manager(tmp_path, specs, {"https://x/asr": archive, f"https://x/{VAD_ID}": vad}, asr_model="asr")
    assert not m.ready
    m.ensure()
    assert m.ready
    assert sorted(p.name for p in m.model_dir("asr").iterdir()) == sorted(FILES)
    assert m.vad_path.read_bytes() == vad
    assert not list((tmp_path / "models" / ".partial").iterdir())  # temp files cleaned


def test_checksum_mismatch_never_installs(tmp_path):
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    bad = spec("asr", archive, "archive", sha="0" * 64)
    m = manager(tmp_path, [bad], {"https://x/asr": archive}, asr_model="asr")
    with pytest.raises(ChecksumError):
        m.install(bad)
    assert not m.is_installed("asr") and not m.model_dir("asr").exists()
    assert not list((tmp_path / "models" / ".partial").iterdir())


def test_any_listed_digest_is_accepted(tmp_path):
    """Upstream replaces its archives in place, so a model can have several good digests."""
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    good = hashlib.sha256(archive).hexdigest()
    s = ModelSpec("asr", ("https://x/asr",), ("0" * 64, good), len(archive), "archive")
    m = manager(tmp_path, [s], {"https://x/asr": archive}, asr_model="asr")
    m.install(s)
    assert m.is_installed("asr")


def test_checksum_failure_is_not_downloaded_again_within_minutes(tmp_path, monkeypatch):
    """Each retry costs a full download, and a wrong digest does not fix itself quickly."""
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    bad = spec("asr", archive, "archive", sha="0" * 64)
    fetches = []
    base = fetcher({"https://x/asr": archive, f"https://x/{VAD_ID}": b"v"})

    def counting(url):
        fetches.append(url)
        return base(url)

    config = Config(models_dir=tmp_path / "models", data_dir=tmp_path / "data", asr_model="asr")
    config.models_dir.mkdir(parents=True)
    m = ModelManager(config, {"asr": bad, VAD_ID: spec(VAD_ID, b"v", "file")}, counting)
    waits = []
    monkeypatch.setattr(m._stop, "wait", lambda timeout: waits.append(timeout) or True)  # stop after the first wait
    m._run()
    assert fetches.count("https://x/asr") == 1
    assert waits == [models.SETTLED_RETRY_S] and waits[0] >= 3600
    assert "SHA-256 mismatch" in m.status()["model_error"]


def _two_source_manager(tmp_path, first, archive):
    """A model with a mirror and an upstream; ``first`` is how the mirror behaves."""
    good = hashlib.sha256(archive).hexdigest()
    s = ModelSpec("asr", ("https://mirror/asr", "https://upstream/asr"), (good,), len(archive), "archive")
    asked = []

    @contextlib.contextmanager
    def fetch(url):
        asked.append(url)
        if url == "https://mirror/asr":
            if isinstance(first, Exception):
                raise first
            yield len(first), iter([first])
        else:
            yield len(archive), iter([archive])

    m = manager(tmp_path, [s], {}, asr_model="asr")
    m._fetch = fetch
    return m, s, asked


@pytest.mark.parametrize("first", [models.SourceMissingError("404"), OSError("reset"), b"a replaced file"])
def test_falls_back_to_the_next_source(tmp_path, first):
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    m, s, asked = _two_source_manager(tmp_path, first, archive)
    m.install(s)
    assert m.is_installed("asr") and asked == ["https://mirror/asr", "https://upstream/asr"]


def test_the_mirror_is_enough_when_it_works(tmp_path):
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    m, s, asked = _two_source_manager(tmp_path, archive, archive)
    m.install(s)
    assert m.is_installed("asr") and asked == ["https://mirror/asr"]


def test_a_passing_failure_on_one_source_keeps_the_retry_fast(tmp_path):
    """Mirror briefly down while upstream serves a replaced file: retry in minutes, not hours."""
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    s = ModelSpec("asr", ("https://mirror/asr", "https://upstream/asr"), ("0" * 64,), len(archive), "archive")

    @contextlib.contextmanager
    def fetch(url):
        if url == "https://mirror/asr":
            raise OSError("connection reset")
        yield len(archive), iter([archive])

    m = manager(tmp_path, [s], {}, asr_model="asr")
    m._fetch = fetch
    with pytest.raises(OSError):
        m.install(s)

    # Every source settled (missing file, wrong digest): the slow retry applies.
    @contextlib.contextmanager
    def settled(url):
        if url == "https://mirror/asr":
            raise models.SourceMissingError("not found")
        yield len(archive), iter([archive])

    m._fetch = settled
    with pytest.raises(ChecksumError, match="not found.*SHA-256 mismatch"):
        m.install(s)
    assert not m.is_installed("asr")


@pytest.mark.parametrize("evil", ["../evil.txt", "/etc/evil", "pkg/../../evil"])
def test_traversal_rejected(tmp_path, evil):
    archive_path = tmp_path / "evil.tar.bz2"
    make_archive({**GOOD, evil: b"pwn"}, archive_path)
    with pytest.raises(UnsafeArchiveError):
        extract_asr_files(archive_path, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists() and not Path("/etc/evil").exists()


def test_symlink_member_rejected(tmp_path):
    p = tmp_path / "l.tar.bz2"
    with tarfile.open(p, "w:bz2") as tar:
        info = tarfile.TarInfo("pkg/tokens.txt")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    with pytest.raises(UnsafeArchiveError):
        extract_asr_files(p, tmp_path / "out")


def test_incomplete_archive_rejected(tmp_path):
    p = tmp_path / "short.tar.bz2"
    make_archive({"pkg/tokens.txt": b"t"}, p)
    with pytest.raises(Exception, match="missing"):
        extract_asr_files(p, tmp_path / "out")


def test_remote_engine_needs_only_vad_and_a_url(tmp_path):
    vad = b"v"
    s = spec(VAD_ID, vad, "file")
    m = manager(tmp_path, [s], {f"https://x/{VAD_ID}": vad}, asr_engine="openai")
    assert m.required == [VAD_ID]
    m.ensure()
    assert not m.ready  # VAD present but no remote URL configured
    m.config = Config(models_dir=m.config.models_dir, data_dir=m.config.data_dir, asr_engine="openai",
                      remote_asr_url="http://asr:8081")  # fmt: skip
    assert m.ready


def test_progress_reported_during_download(tmp_path):
    seen = []
    blob = b"x" * 100
    s = spec(VAD_ID, blob, "file")

    @contextlib.contextmanager
    def fetch(url):
        def chunks():
            for i in range(0, 100, 25):
                yield blob[i : i + 25]
                seen.append(m.status()["model_download"])

        yield 100, chunks()

    m = manager(tmp_path, [s], {})
    m._fetch = fetch
    m.install(s)
    assert seen[0] == {"bytes": 25, "total": 100} and seen[-1] == {"bytes": 100, "total": 100}
    assert m.status()["model_download"] is None


def test_health_reports_download_error(tmp_path, make_client):
    client = make_client()
    state = client.app.state.quill
    state.models._error = "boom"
    assert client.get("/health").json()["model_error"] == "boom"


def test_mirror_manifest_and_workflow_match_the_pins():
    """The mirror release is built from models.sha256; it must hold exactly what the server pins."""
    repo = Path(__file__).resolve().parents[2]
    manifest = dict(reversed(line.split()) for line in (repo / "server" / "models.sha256").read_text().splitlines())
    tag = models._MIRROR.rstrip("/").rsplit("/", 1)[1]
    assert f"TAG: {tag}\n" in (repo / ".github" / "workflows" / "models.yml").read_text()
    assert len(manifest) == len(models.MODELS)
    for spec_ in models.MODELS.values():
        mirror, upstream = spec_.urls
        name = mirror.rsplit("/", 1)[1]
        assert mirror == models._MIRROR + name and upstream == models._UPSTREAM + name
        assert manifest[name] == spec_.sha256[0]  # the mirrored copy is the first accepted digest
