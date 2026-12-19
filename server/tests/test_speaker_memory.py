"""Speaker models give their memory back: one shared embedder released when idle, a diarizer built per run."""

from __future__ import annotations

import os
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from quill_server.features.speakers import diarize as diarize_mod
from quill_server.features.speakers import embedder as embedder_mod
from quill_server.features.speakers.diarize import SherpaDiarizer
from quill_server.features.speakers.embedder import SherpaEmbedder
from quill_server.features.speakers.service import SpeakerService

from .conftest import MODELS_DIR, state_of


class FakeStream:
    def accept_waveform(self, rate, samples) -> None: ...
    def input_finished(self) -> None: ...


class FakeExtractor:
    built = 0

    def __init__(self, gate: threading.Event | None = None) -> None:
        type(self).built += 1
        self.id = type(self).built
        self.gate = gate
        self.active = 0
        self.max_active = 0
        self.threads: set[int] = set()

    def create_stream(self):
        return FakeStream()

    def is_ready(self, stream) -> bool:
        return True

    def compute(self, stream):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.threads.add(threading.get_ident())
        try:
            if self.gate is not None:
                self.gate.wait(5)
            else:
                time.sleep(0.02)
        finally:
            self.active -= 1
        return [1.0, 0.0, 0.0]


@pytest.fixture
def freed(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(embedder_mod, "return_freed_memory", lambda: calls.append(1))
    monkeypatch.setattr(diarize_mod, "return_freed_memory", lambda: calls.append(1))
    return calls


def make_embedder(monkeypatch, idle: float, gate=None) -> tuple[SherpaEmbedder, list[FakeExtractor]]:
    built: list[FakeExtractor] = []
    emb = SherpaEmbedder(lambda: Path("x"), idle_release_s=idle)

    def build():
        e = FakeExtractor(gate)
        built.append(e)
        return e

    monkeypatch.setattr(emb, "_build", build)
    return emb, built


SAMPLES = np.zeros(16000, dtype=np.float32)


def test_two_threads_share_one_extractor_and_are_serialized(monkeypatch, freed):
    emb, built = make_embedder(monkeypatch, idle=0)
    workers = [threading.Thread(target=emb.embed, args=(SAMPLES,)) for _ in range(2)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert len(built) == 1
    assert len(built[0].threads) == 2 and built[0].max_active == 1


def test_idle_extractor_is_released_and_rebuilt(monkeypatch, freed):
    emb, built = make_embedder(monkeypatch, idle=0.1)
    emb.embed(SAMPLES)
    assert len(built) == 1 and emb._extractor_obj is not None
    deadline = time.time() + 3
    while emb._extractor_obj is not None and time.time() < deadline:
        time.sleep(0.02)
    assert emb._extractor_obj is None and freed
    emb.embed(SAMPLES)
    assert len(built) == 2
    emb.close()


def test_a_call_re_arms_the_idle_countdown(monkeypatch, freed):
    emb, built = make_embedder(monkeypatch, idle=0.3)
    for _ in range(5):
        emb.embed(SAMPLES)
        time.sleep(0.1)
    assert len(built) == 1  # never idle for 0.3 s in between
    emb.close()


def test_release_never_interrupts_a_running_embed(monkeypatch, freed):
    gate = threading.Event()
    emb, built = make_embedder(monkeypatch, idle=0.05, gate=gate)
    out: list = []
    t = threading.Thread(target=lambda: out.append(emb.embed(SAMPLES)))
    t.start()
    time.sleep(0.4)  # far past the idle time while the embed is still inside compute()
    assert emb._extractor_obj is built[0] and not freed
    gate.set()
    t.join(5)
    assert len(out) == 1
    emb.close()


def test_close_cancels_the_timer_and_leaves_no_thread(monkeypatch, freed):
    emb, _ = make_embedder(monkeypatch, idle=30)
    emb.embed(SAMPLES)
    timer = emb._timer
    assert timer is not None and timer.daemon
    emb.close()
    timer.join(2)
    assert not timer.is_alive() and emb._extractor_obj is None


class FakePipeline:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    def process(self, samples):
        if self.fail:
            raise RuntimeError("boom")
        result = [types.SimpleNamespace(start=0.0, end=1.5, speaker=0), types.SimpleNamespace(start=2.0, end=3.0, speaker=1)]
        return types.SimpleNamespace(sort_by_start_time=lambda: result)


@pytest.mark.parametrize("fail", [False, True])
def test_the_diarizer_releases_after_each_run_even_when_it_fails(monkeypatch, freed, fail):
    d = SherpaDiarizer(lambda: Path("a"), lambda: Path("b"))
    threads_seen: list[int] = []

    def build(n):
        threads_seen.append(n)
        return FakePipeline(fail)

    monkeypatch.setattr(d, "_build", build)
    if fail:
        with pytest.raises(RuntimeError):
            d.diarize(SAMPLES, threads=3)
    else:
        turns = d.diarize(SAMPLES, threads=3)
        assert [(t.start_ms, t.end_ms, t.speaker) for t in turns] == [(0, 1500, 0), (2000, 3000, 1)]
    assert threads_seen == [3] and len(freed) == 1
    assert not hasattr(d, "_local")  # nothing is kept between runs


def test_thread_choice_depends_on_a_live_meeting(make_client, monkeypatch):
    service = state_of(make_client()).features["speakers"]
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    service.meeting_is_live = lambda: True
    assert service._diarize_threads() == 1
    service.meeting_is_live = lambda: False
    assert service._diarize_threads() == 4
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    assert service._diarize_threads() == 2
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert service._diarize_threads() == 1


MODEL = MODELS_DIR / "nemo_en_titanet_small.onnx"


@pytest.mark.skipif(not MODEL.is_file(), reason="QUILL_MODELS_DIR lacks the speaker model")
def test_real_embedder_gives_the_same_vector_after_a_release():
    emb = SherpaEmbedder(lambda: MODEL, idle_release_s=0)
    rng = np.random.default_rng(0)
    samples = (rng.standard_normal(16000 * 3) * 0.1).astype(np.float32)
    first = emb.embed(samples)
    assert emb._extractor_obj is not None
    emb.release()
    assert emb._extractor_obj is None
    second = emb.embed(samples)
    assert np.allclose(first, second, atol=1e-5)
    emb.close()
