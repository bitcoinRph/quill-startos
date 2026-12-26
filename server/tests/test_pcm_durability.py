"""Only the temporary meeting's WAVs are cut. No machine or service is stopped."""
import os
import random
import struct
import threading
from pathlib import Path

import numpy as np
import soundfile as sf

from .conftest import requires_vad, state_of
from .test_live import new_meeting
from .test_recorder_delivery import ack, frame, register, socket


@requires_vad
def test_one_stalled_sync_does_not_confirm_or_stall_other_track(client, monkeypatch):
    mid = new_meeting(client, source='browser')
    sync = os.fsync
    waiting, resume = threading.Event(), threading.Event()

    def slow(fd):
        if Path(f'/proc/self/fd/{fd}').resolve().name == 'mic.wav':
            waiting.set()
            assert resume.wait(5)
        sync(fd)

    monkeypatch.setattr(os, 'fsync', slow)
    with socket(client, mid) as ws:
        register(ws, 'mic', 'system')
        for i in range(10):
            ws.send_bytes(frame('mic', 1600*i, i*100, 1))
        try:
            assert waiting.wait(2)
            assert client.get('/api/v1/auth/me').is_success
            for i in range(10):
                ws.send_bytes(frame('system', 1600*i, i*100, 2))
            ack(ws, 'system', 16000)
        finally:
            resume.set()
        ack(ws, 'mic', 16000)


def numbered(start, end):
    return b'\x03mic' + struct.pack('>QI', start, start // 16) + np.arange(start, end).astype('<i2').tobytes()


@requires_vad
def test_twenty_cuts_with_and_without_a_replay_prefix(make_client, tmp_path):
    rng = random.Random(367)
    c = make_client()
    losses = []
    for trial in range(20):
        mid = new_meeting(c, source='browser')
        end = rng.randrange(32001, 60000)
        with socket(c, mid) as ws:
            register(ws, 'mic')
            ws.send_bytes(numbered(0, end))
            ack(ws, 'mic', end)
        meetings = state_of(c).meetings
        folder = meetings.session_path(meetings.require(mid))
        assert folder.is_relative_to(tmp_path)
        c.__exit__(None, None, None)
        # Force loss even of synced bytes (e.g. pre-upgrade server). Every
        # other tab still holds enough to resend the missing range.
        kept = end - rng.randrange(1, 32001)
        with (folder / 'mic.wav').open('r+b') as f:
            f.truncate(44 + 2*kept)
        c = make_client()
        first = end if trial % 2 else kept - 1
        with socket(c, mid) as ws:
            register(ws, 'mic')
            for _ in range(2):
                ws.send_bytes(numbered(first, end + 16000))
                ack(ws, 'mic', end + 16000)
        c.__exit__(None, None, None)
        c = make_client()
        with socket(c, mid) as ws:
            register(ws, 'mic')
            ws.send_bytes(numbered(end, end + 32000))
            ack(ws, 'mic', end + 32000)
        row = c.get(f'/api/v1/meetings/{mid}').json()
        gap = first > kept
        assert bool(row.get('capture_gap')) == gap
        if gap:
            assert row['capture_gap']['at_ms'] == kept // 16
        pieces = state_of(c).meetings.tracks(mid)[0]['segments']
        actual = np.concatenate([sf.read(folder / s['file'], dtype='int16')[0] for s in pieces])
        assert np.array_equal(actual, np.r_[0:kept, max(first, kept):end+32000].astype('<i2'))
        losses.append((end + 32000 - len(actual)) / 16000)
    print('cut losses (seconds)', losses)
    assert max(losses) <= 2
