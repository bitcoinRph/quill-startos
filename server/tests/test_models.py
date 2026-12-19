from __future__ import annotations

import contextlib
import hashlib
import io
import tarfile
import time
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

from .conftest import wait_for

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
        mirror, previous, upstream = spec_.urls
        name = mirror.rsplit("/", 1)[1]
        assert mirror == models._MIRROR + name
        assert previous == models._MIRROR_PREVIOUS + name
        assert upstream in (models._UPSTREAM + name, models._UPSTREAM_SPEAKERS + name, models._UPSTREAM_SEGMENTATION + name)
        assert manifest[name] == spec_.sha256[0]  # the mirrored copy is the first accepted digest


def test_the_previous_mirror_release_is_the_one_before_and_never_changes():
    assert models._MIRROR_PREVIOUS.endswith("/download/models-2/")
    assert models._MIRROR.endswith("/download/models-3/")


SMALL = "parakeet-tdt-110m-en-int8"


def test_the_small_english_model_is_pinned_and_needs_no_new_files():
    spec_ = models.MODELS[SMALL]
    assert spec_.kind == "archive" and not spec_.optional and spec_.files == models._ASR_FILES
    assert spec_.size == 108035095
    assert spec_.sha256 == ("f628312e9fdf8686374cb01a69425c41732529d540860311f16f37cbc32cfe9b",)
    assert [u.rsplit("/", 2)[-2] for u in spec_.urls] == ["models-3", "models-2", "asr-models"]
    assert all(u.endswith("sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2") for u in spec_.urls)


def test_a_server_configured_for_the_small_model_requires_it_and_the_vad(monkeypatch, tmp_path):
    monkeypatch.setenv("QUILL_ASR_MODEL", SMALL)
    config = Config.from_env()
    assert config.asr_model == SMALL
    m = ModelManager(config)
    assert m.required == [VAD_ID, SMALL]
    config = Config(models_dir=tmp_path, asr_model=SMALL)
    assert not ModelManager(config).ready  # nothing installed yet


def test_an_archive_with_dot_slash_member_names_installs(tmp_path):
    """The small model's archive names every member ``./top/file`` (a leading ``./``)."""
    p = tmp_path / "dot.tar.bz2"
    top = "./sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8"
    members = {f"{top}/{n}": n.encode() * 2 for n in FILES} | {f"{top}/test_wavs/0.wav": b"w"}
    with tarfile.open(p, "w:bz2") as tar:
        root = tarfile.TarInfo("./")
        root.type = tarfile.DIRTYPE
        tar.addfile(root)
        d = tarfile.TarInfo(top)
        d.type = tarfile.DIRTYPE
        tar.addfile(d)
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    out = tmp_path / "out"
    extract_asr_files(p, out)
    assert sorted(f.name for f in out.iterdir()) == sorted(FILES)
    assert (out / "tokens.txt").read_bytes() == b"tokens.txt" * 2
    assert not (tmp_path / "sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8").exists()


@pytest.mark.parametrize("evil", ["./../evil.txt", "./pkg/../../evil.txt", ".//etc/../../evil.txt"])
def test_dot_slash_traversal_is_still_rejected(tmp_path, evil):
    p = tmp_path / "evil.tar.bz2"
    make_archive({**{f"./pkg/{n}": b"x" for n in FILES}, evil: b"pwn"}, p)
    with pytest.raises(UnsafeArchiveError):
        extract_asr_files(p, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_three_sources_fall_through_before_models_3_is_published(tmp_path):
    """models-3 and models-2 both answer 404 (the file is new): the publisher serves it."""
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    s = ModelSpec("asr", ("https://m3/asr", "https://m2/asr", "https://pub/asr"),
                  (hashlib.sha256(archive).hexdigest(),), len(archive), "archive")  # fmt: skip
    asked = []

    @contextlib.contextmanager
    def fetch(url):
        asked.append(url)
        if url.startswith("https://m"):
            raise models.SourceMissingError(f"not found: {url}")
        yield len(archive), iter([archive])

    m = manager(tmp_path, [s], {}, asr_model="asr")
    m._fetch = fetch
    m.install(s)
    assert m.is_installed("asr") and asked == ["https://m3/asr", "https://m2/asr", "https://pub/asr"]


def test_the_previous_mirror_release_serves_when_the_new_one_is_missing(tmp_path):
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    s = ModelSpec("asr", ("https://m3/asr", "https://m2/asr", "https://pub/asr"),
                  (hashlib.sha256(archive).hexdigest(),), len(archive), "archive")  # fmt: skip
    asked = []

    @contextlib.contextmanager
    def fetch(url):
        asked.append(url)
        if url == "https://m3/asr":
            raise models.SourceMissingError("not found")
        yield len(archive), iter([archive])

    m = manager(tmp_path, [s], {}, asr_model="asr")
    m._fetch = fetch
    m.install(s)
    assert asked == ["https://m3/asr", "https://m2/asr"]


def test_every_source_missing_is_a_settled_error(tmp_path):
    archive = make_archive(GOOD, tmp_path / "a.tar.bz2")
    s = ModelSpec("asr", ("https://m3/a", "https://m2/a", "https://pub/a"), ("0" * 64,), len(archive), "archive")

    @contextlib.contextmanager
    def fetch(url):
        raise models.SourceMissingError(f"not found: {url}")
        yield  # pragma: no cover

    m = manager(tmp_path, [s], {}, asr_model="asr")
    m._fetch = fetch
    with pytest.raises(models.SourceMissingError, match="m3.*m2.*pub"):
        m.install(s)


def test_the_speaker_model_is_optional_and_pinned():
    spec_ = models.MODELS[models.SPEAKER_ID]
    assert spec_.optional and spec_.kind == "file" and spec_.target == "nemo_en_titanet_small.onnx"
    assert spec_.size == 40257283
    assert spec_.sha256 == ("ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",)
    assert spec_.urls[2].endswith("/speaker-recongition-models/nemo_en_titanet_small.onnx")  # the publisher's spelling
    assert not any(models.MODELS[m].optional for m in ModelManager(Config()).required)


def test_the_speaker_model_never_blocks_transcription_readiness(tmp_path):
    asr = make_archive(GOOD, tmp_path / "a.tar.bz2")
    vad, speaker = b"vad-bytes", b"speaker-bytes"
    specs = [
        spec("asr", asr, "archive"), spec(VAD_ID, vad, "file"),
        ModelSpec(models.SPEAKER_ID, (f"https://x/{models.SPEAKER_ID}",), (hashlib.sha256(speaker).hexdigest(),),
                  len(speaker), "file", models.SPEAKER_FILE, optional=True),
    ]  # fmt: skip
    blobs = {"https://x/asr": asr, f"https://x/{VAD_ID}": vad, f"https://x/{models.SPEAKER_ID}": speaker}
    m = manager(tmp_path, specs, blobs, asr_model="asr")
    assert m.optional_status(models.SPEAKER_ID)["state"] == "off"
    m.ensure()
    assert m.ready and not m.is_installed(models.SPEAKER_ID)  # ready without it
    m.want(models.SPEAKER_ID)
    assert wait_for(lambda: m.is_installed(models.SPEAKER_ID), timeout=10)
    assert m.speaker_model_path.read_bytes() == speaker
    assert m.optional_status(models.SPEAKER_ID) == {"state": "ready", "download": None, "error": None}
    assert m.status()["model_error"] is None and m.status()["model_download"] is None


def test_a_failed_speaker_download_is_reported_apart_from_the_speech_models(tmp_path):
    speaker = b"speaker-bytes"
    bad = ModelSpec(models.SPEAKER_ID, ("https://x/s",), ("0" * 64,), len(speaker), "file", models.SPEAKER_FILE, optional=True)
    vad = b"v"
    specs = [spec(VAD_ID, vad, "file"), bad]
    m = manager(tmp_path, specs, {f"https://x/{VAD_ID}": vad, "https://x/s": speaker}, asr_engine="openai",
                remote_asr_url="http://asr:8081")  # fmt: skip
    m.ensure()
    m.want(models.SPEAKER_ID)
    assert wait_for(lambda: m.optional_status(models.SPEAKER_ID)["state"] == "error", timeout=10)
    assert "SHA-256 mismatch" in m.optional_status(models.SPEAKER_ID)["error"]
    assert m.ready and m.status()["model_error"] is None  # transcription is untouched
    assert not m.is_installed(models.SPEAKER_ID)
    m.stop()


def test_the_speaker_model_waits_for_the_speech_models(tmp_path):
    asr = make_archive(GOOD, tmp_path / "a.tar.bz2")
    vad, speaker = b"vad-bytes", b"speaker-bytes"
    specs = [
        spec("asr", asr, "archive"), spec(VAD_ID, vad, "file"),
        ModelSpec(models.SPEAKER_ID, ("https://x/s",), (hashlib.sha256(speaker).hexdigest(),), len(speaker), "file",
                  models.SPEAKER_FILE, optional=True),
    ]  # fmt: skip
    asked: list[str] = []
    base = fetcher({"https://x/asr": asr, f"https://x/{VAD_ID}": vad, "https://x/s": speaker})

    @contextlib.contextmanager
    def fetch(url):
        asked.append(url)
        with base(url) as got:
            yield got

    m = manager(tmp_path, specs, {}, asr_model="asr")
    m._fetch = fetch
    m.want(models.SPEAKER_ID)
    time.sleep(0.5)
    assert asked == [] and m.optional_status(models.SPEAKER_ID)["state"] == "waiting"
    m.ensure()
    assert wait_for(lambda: m.is_installed(models.SPEAKER_ID), timeout=10)
    assert asked.index("https://x/s") > asked.index("https://x/asr")


def test_the_segmentation_model_is_an_optional_pinned_archive_that_keeps_one_file():
    spec_ = models.MODELS[models.SEGMENTATION_ID]
    assert spec_.optional and spec_.kind == "archive" and spec_.files == ("model.onnx",)
    assert (spec_.size, spec_.sha256) == (6958444, ("24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",))
    assert spec_.urls[2].endswith("/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2")
    assert models.MODELS[models.SPEAKER_ID].optional and len(models.MODELS) == 6  # six files in the models-3 mirror


def test_the_segmentation_archive_installs_only_its_model_and_never_blocks_readiness(tmp_path):
    seg_members = {
        "sherpa-onnx-pyannote-segmentation-3-0/model.onnx": b"seg" * 5,
        "sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx": b"int8",
        "sherpa-onnx-pyannote-segmentation-3-0/run.sh": b"#!",
    }
    seg = make_archive(seg_members, tmp_path / "seg.tar.bz2")
    vad = b"vad"
    seg_spec = ModelSpec(models.SEGMENTATION_ID, ("https://x/seg",), (hashlib.sha256(seg).hexdigest(),), len(seg),
                         "archive", files=("model.onnx",), optional=True)  # fmt: skip
    m = manager(tmp_path, [spec(VAD_ID, vad, "file"), seg_spec], {f"https://x/{VAD_ID}": vad, "https://x/seg": seg},
                asr_engine="openai", remote_asr_url="http://asr:8081")  # fmt: skip
    m.ensure()
    assert m.ready and m.optional_status(models.SEGMENTATION_ID)["state"] == "off"
    m.want(models.SEGMENTATION_ID)
    assert wait_for(lambda: m.is_installed(models.SEGMENTATION_ID), timeout=10)
    assert sorted(p.name for p in (m.config.models_dir / models.SEGMENTATION_ID).iterdir()) == ["model.onnx"]
    assert m.segmentation_model_path.read_bytes() == b"seg" * 5
    assert m.status()["model_error"] is None
    m.stop()
