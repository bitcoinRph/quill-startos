"""Model download and verification (spec section 3).

Everything is fetched into a temporary file, hashed while streaming, checked
against the pinned SHA-256 and only then moved into place, so a partial or
tampered download never counts as installed.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, ContextManager, Iterator

import httpx

from .config import Config

log = logging.getLogger("quill.models")

_ASR_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
# The publisher overwrites its release files when it re-exports a model, which
# breaks a pinned digest. The mirror holds one fixed copy of each file (see
# server/MODELS.md), so it goes first; the publisher is the fallback. A mirror
# release is never changed: models-3 holds every file of models-2 plus the small
# model, so models-2 stays as the second source (it also covers the time before
# models-3 is published, when the first URL answers 404).
_MIRROR = "https://github.com/bitcoinRph/quill-startos/releases/download/models-3/"
_MIRROR_PREVIOUS = "https://github.com/bitcoinRph/quill-startos/releases/download/models-2/"
_UPSTREAM = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
# The publisher's tag really is spelled "recongition".
_UPSTREAM_SPEAKERS = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"


def _sources(name: str, upstream: str = _UPSTREAM) -> tuple[str, ...]:
    return (_MIRROR + name, _MIRROR_PREVIOUS + name, upstream + name)


SETTLED_RETRY_S = 6 * 3600.0
VAD_ID = "silero-vad"
VAD_FILE = "silero_vad.onnx"
SPEAKER_ID = "titanet-small"
SPEAKER_FILE = "nemo_en_titanet_small.onnx"
SEGMENTATION_ID = "pyannote-segmentation-3-0"
SEGMENTATION_FILE = "model.onnx"
_SEGMENTATION_ARCHIVE = "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
_UPSTREAM_SEGMENTATION = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"


@dataclass(frozen=True)
class ModelSpec:
    id: str
    urls: tuple[str, ...]  # tried in order
    # Every digest known to be a good copy, newest first. Upstream re-exports
    # its archives in place, so a model can have more than one valid file.
    sha256: tuple[str, ...]
    size: int
    kind: str  # "archive" (tar.bz2 holding the ASR files) or "file"
    # Where a "file" model lands in the models directory (the VAD's name when unset).
    filename: str = ""
    # What an "archive" model keeps from its tar.bz2 (the ASR files unless stated).
    files: tuple[str, ...] = _ASR_FILES
    # Fetched only on request (``want``), after the required models, and never part of ``ready``.
    optional: bool = False

    @property
    def target(self) -> str:
        return self.filename or (VAD_FILE if self.id == VAD_ID else f"{self.id}.bin")


MODELS: dict[str, ModelSpec] = {
    s.id: s
    for s in (
        ModelSpec(
            "parakeet-tdt-0.6b-v3-int8",
            _sources("sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2"),
            (
                "a2bc508667e1016024d4a335627c1f3d866a0b9e70a2279fed299b18e756e3d1",  # re-export of 2026-12-14
                "5793d0fd397c5778d2cf2126994d58e9d56b1be7c04d13c7a15bb1b4eafb16bf",
            ),
            488251891,
            "archive",
        ),
        ModelSpec(
            "parakeet-tdt-0.6b-v2-int8",
            _sources("sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"),
            (
                "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714",  # re-export of 2026-11-07
                "157c157bc51155e03e37d2466522a3a737dd9c72bb25f36eb18912964161e1ad",
            ),
            482440461,
            "archive",
        ),
        # NVIDIA parakeet-tdt_ctc-110m (English, 36,000 hours), exported by sherpa-onnx: for servers short of RAM.
        ModelSpec(
            "parakeet-tdt-110m-en-int8",
            _sources("sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2"),
            ("f628312e9fdf8686374cb01a69425c41732529d540860311f16f37cbc32cfe9b",),
            108035095,
            "archive",
        ),
        ModelSpec(
            VAD_ID,
            _sources(VAD_FILE),
            ("9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",),
            643854,
            "file",
            VAD_FILE,
        ),
        # NVIDIA TitaNet-small (CC BY 4.0), exported by sherpa-onnx: voice identification only.
        ModelSpec(
            SPEAKER_ID,
            _sources(SPEAKER_FILE, _UPSTREAM_SPEAKERS),
            ("ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",),
            40257283,
            "file",
            SPEAKER_FILE,
            optional=True,
        ),
        # pyannote segmentation 3.0 (MIT), exported by sherpa-onnx: splits mixed tracks by speaker.
        ModelSpec(
            SEGMENTATION_ID,
            _sources(_SEGMENTATION_ARCHIVE, _UPSTREAM_SEGMENTATION),
            ("24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",),
            6958444,
            "archive",
            files=(SEGMENTATION_FILE,),
            optional=True,
        ),
    )
}


@dataclass
class _Optional:
    """Progress of one optional model's download (see :meth:`ModelManager.want`)."""

    thread: threading.Thread | None = None
    downloading: bool = False
    done: int = 0
    total: int = 0
    error: str | None = None


class ModelError(Exception):
    pass


class SettledError(ModelError):
    """A failure that the same request will repeat: retry rarely, each try is a full download."""


class ChecksumError(SettledError):
    pass


class UnsafeArchiveError(SettledError):
    pass


class SourceMissingError(SettledError):
    """The source has no such file (HTTP 404)."""


# (url) -> context manager yielding (content_length or None, iterator of byte chunks)
Fetch = Callable[[str], ContextManager[tuple[int | None, Iterator[bytes]]]]


@contextlib.contextmanager
def http_fetch(url: str):
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60, connect=20)) as client:
        with client.stream("GET", url) as resp:
            if resp.status_code == 404:
                raise SourceMissingError(f"not found: {url}")
            resp.raise_for_status()
            length = resp.headers.get("content-length")
            yield (int(length) if length else None), resp.iter_bytes(1 << 20)


def extract_asr_files(archive: Path, dest: Path, files: tuple[str, ...] = _ASR_FILES) -> None:
    """Copy the wanted files (the four ASR files unless told otherwise) out of a tar.bz2 into ``dest``.

    Member paths are only inspected, never used to build output paths: output
    names come from our fixed allowlist. Any absolute or ``..`` member path,
    anywhere in the archive, rejects the whole archive, as do links.
    """
    wanted = set(files)
    found: set[str] = set()
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r|bz2") as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if member.name.startswith("/") or ".." in parts:
                raise UnsafeArchiveError(f"unsafe path in archive: {member.name!r}")
            if member.issym() or member.islnk():
                raise UnsafeArchiveError(f"link in archive: {member.name!r}")
            name = parts[-1] if parts else ""
            if not member.isfile() or name not in wanted:
                continue
            src = tar.extractfile(member)
            if src is None:
                continue
            with src, open(dest / name, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            found.add(name)
    missing = wanted - found
    if missing:
        raise ModelError(f"archive is missing {', '.join(sorted(missing))}")


class ModelManager:
    def __init__(
        self,
        config: Config,
        specs: dict[str, ModelSpec] | None = None,
        fetch: Fetch = http_fetch,
    ) -> None:
        self.config = config
        self.specs = specs or MODELS
        self._fetch = fetch
        self._lock = threading.Lock()
        self._done = 0
        self._total = 0
        self._current: str | None = None
        self._error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # Optional models (voice identification) keep their own progress and errors: a failure
        # there must never show up as the transcription model's.
        self._optional: dict[str, _Optional] = {}

    # --- paths and status ---

    @property
    def required(self) -> list[str]:
        """Models to download. The remote engine needs only the VAD (live cutting)."""
        ids = [VAD_ID]
        if self.config.asr_engine != "openai":
            ids.append(self.config.asr_model)
        return ids

    def model_dir(self, model_id: str) -> Path:
        return self.config.models_dir / model_id

    @property
    def vad_path(self) -> Path:
        return self.config.models_dir / VAD_FILE

    def file_path(self, model_id: str) -> Path:
        """Where a single-file model lives (the VAD, the speaker model)."""
        spec = self.specs.get(model_id) or MODELS[model_id]
        return self.config.models_dir / spec.target

    @property
    def speaker_model_path(self) -> Path:
        return self.file_path(SPEAKER_ID)

    @property
    def segmentation_model_path(self) -> Path:
        return self.model_dir(SEGMENTATION_ID) / SEGMENTATION_FILE

    def is_installed(self, model_id: str) -> bool:
        spec = self.specs.get(model_id) or MODELS.get(model_id)
        if model_id == VAD_ID or (spec is not None and spec.kind == "file"):
            path = self.file_path(model_id)
            return path.is_file() and path.stat().st_size > 0
        d = self.model_dir(model_id)
        files = spec.files if spec is not None else _ASR_FILES
        return all((d / f).is_file() and (d / f).stat().st_size > 0 for f in files)

    @property
    def vad_ready(self) -> bool:
        return self.is_installed(VAD_ID)

    @property
    def ready(self) -> bool:
        """VAD present, plus the ASR model (local) or a configured URL (remote)."""
        if self.config.asr_engine == "openai" and not self.config.remote_asr_url:
            return False
        return all(self.is_installed(m) for m in self.required)

    def status(self) -> dict:
        with self._lock:
            downloading = self._current is not None
            return {
                "model_ready": self.ready,
                "model_download": {"bytes": self._done, "total": self._total}
                if downloading
                else None,
                "model_error": self._error,
            }

    # --- optional models ---

    def want(self, model_id: str) -> None:
        """Fetch an optional model in the background, once the required ones are in place.

        It never delays ``model_ready`` and never sets ``model_error``; ask
        :meth:`optional_status` how it went. Calling it again is harmless.
        """
        spec = self.specs.get(model_id) or MODELS[model_id]
        if not spec.optional:
            raise ValueError(f"{model_id} is not optional")
        with self._lock:
            state = self._optional.setdefault(model_id, _Optional())
            if state.thread is not None and state.thread.is_alive():
                return
            if self.is_installed(model_id):
                return
            state.error = None
            state.thread = threading.Thread(
                target=self._run_optional, args=(spec, state), name=f"quill-model-{model_id}", daemon=True
            )
            state.thread.start()

    def optional_status(self, model_id: str) -> dict:
        """``state``: ready, downloading, waiting (for the required models), error or off."""
        with self._lock:
            state = self._optional.get(model_id)
            if self.is_installed(model_id):
                return {"state": "ready", "download": None, "error": None}
            if state is None or state.thread is None or not state.thread.is_alive():
                return {"state": "error" if state and state.error else "off", "download": None,
                        "error": state.error if state else None}  # fmt: skip
            if state.downloading:
                return {"state": "downloading", "download": {"bytes": state.done, "total": state.total}, "error": state.error}
            return {"state": "error" if state.error else "waiting", "download": None, "error": state.error}

    def _run_optional(self, spec: ModelSpec, state: "_Optional") -> None:
        delay = 10.0
        while not self._stop.is_set() and not all(self.is_installed(m) for m in self.required):
            if self._stop.wait(2.0):  # transcription first: it gets the bandwidth
                return
        while not self._stop.is_set():
            try:
                self.install(spec)
                with self._lock:
                    state.error = None
                return
            except Exception as exc:
                log.warning("optional model %s failed: %s", spec.id, exc)
                with self._lock:
                    state.error = str(exc)
                if self._stop.wait(SETTLED_RETRY_S if isinstance(exc, SettledError) else delay):
                    return
                delay = min(delay * 2, 300.0)

    # --- download ---

    def start_background(self) -> None:
        if self._thread is None and not all(self.is_installed(m) for m in self.required):
            self._thread = threading.Thread(target=self._run, name="quill-models", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        delay = 10.0
        while not self._stop.is_set():
            try:
                self.ensure()
                return
            except Exception as exc:  # network, checksum, disk: retry with backoff
                log.warning("model download failed: %s", exc)
                with self._lock:
                    self._error = str(exc)
                    self._current = None
                # A wrong digest or a missing file will not fix itself in minutes,
                # and every try can cost a download of about 490 MB.
                wait = SETTLED_RETRY_S if isinstance(exc, SettledError) else delay
                if self._stop.wait(wait):
                    return
                delay = min(delay * 2, 300.0)

    def ensure(self) -> None:
        """Install every missing required model (blocking)."""
        for model_id in self.required:
            if not self.is_installed(model_id):
                self.install(self.specs[model_id])
        with self._lock:
            self._error = None
            self._current = None

    def install(self, spec: ModelSpec) -> None:
        """Install from the first source that delivers a good copy.

        When every source fails, the error decides how soon to try again. A
        source that failed for a passing reason (network, server error) raises
        that error, so the retry comes in minutes. Only when every source is
        missing the file or serves a bad one is a :class:`SettledError` raised.
        """
        errors: list[Exception] = []
        for url in spec.urls:
            try:
                self._install_from(spec, url)
                return
            except Exception as exc:
                if self._stop.is_set():
                    raise
                log.warning("model %s: source failed (%s): %s", spec.id, url, exc)
                errors.append(exc)
        passing = [e for e in errors if not isinstance(e, SettledError)]
        if passing:
            raise passing[0]
        if len(errors) == 1:
            raise errors[0]
        # Report the bad file, not the source that merely lacks one.
        worst = next((e for e in errors if not isinstance(e, SourceMissingError)), errors[0])
        raise type(worst)("; ".join(str(e) for e in errors))

    def _install_from(self, spec: ModelSpec, url: str) -> None:
        root = self.config.models_dir
        work = root / ".partial"
        work.mkdir(parents=True, exist_ok=True)
        part = work / f"{spec.id}.part"
        digest = hashlib.sha256()
        opt = self._optional.setdefault(spec.id, _Optional()) if spec.optional else None
        with self._lock:
            if opt is not None:
                opt.downloading, opt.done, opt.total = True, 0, spec.size
            else:
                self._current, self._done, self._total = spec.id, 0, spec.size
                self._error = None  # a new attempt is progress, not the last failure
        try:
            with self._fetch(url) as (length, chunks), open(part, "wb") as out:
                if length:
                    with self._lock:
                        if opt is not None:
                            opt.total = length
                        else:
                            self._total = length
                for chunk in chunks:
                    if self._stop.is_set():
                        raise ModelError("stopped")
                    out.write(chunk)
                    digest.update(chunk)
                    with self._lock:
                        if opt is not None:
                            opt.done += len(chunk)
                        else:
                            self._done += len(chunk)
            if digest.hexdigest() not in spec.sha256:
                raise ChecksumError(
                    f"{spec.id}: SHA-256 mismatch (got {digest.hexdigest()[:12]}..., "
                    f"expected {' or '.join(d[:12] + '...' for d in spec.sha256)}). "
                    "The publisher may have replaced the file: update Quill."
                )
            if spec.kind == "file":
                os.replace(part, self.config.models_dir / spec.target)
            else:
                staging = work / f"{spec.id}.staging"
                shutil.rmtree(staging, ignore_errors=True)
                extract_asr_files(part, staging, spec.files)
                final = self.model_dir(spec.id)
                shutil.rmtree(final, ignore_errors=True)
                os.replace(staging, final)
        finally:
            part.unlink(missing_ok=True)
            shutil.rmtree(work / f"{spec.id}.staging", ignore_errors=True)
            with self._lock:
                if opt is not None:
                    opt.downloading = False
                else:
                    self._current = None
        log.info("installed model %s", spec.id)

