"""Run explicitly with pytest -s. Linux process I/O, not device wear."""
import os
import time
from pathlib import Path

import asyncio
import sqlite3

import pytest

from quill_server.storage import WAV_HEADER_BYTES, WavWriter


def counters():
    io = dict(line.split(': ') for line in Path('/proc/self/io').read_text().splitlines())
    return {**{k: int(io[k]) for k in ('write_bytes', 'wchar', 'syscw')}, 'cpu_s': time.process_time()}


@pytest.mark.parametrize('mode', ['before', 'after'])
async def test_two_tracks(tmp_path, monkeypatch, mode):
    # Isolate just the storage path, excluding WebSocket, VAD and ASR.
    db = tmp_path / 'bench.db'
    conn = sqlite3.connect(db)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('CREATE TABLE pieces(name TEXT)')
    sync = os.fsync
    calls = []

    def counted(fd):
        calls.append(fd)
        sync(fd)

    monkeypatch.setattr(os, 'fsync', counted)
    before = counters()
    start = time.monotonic()
    writers = [WavWriter(tmp_path / f'{tid}.wav') for tid in ('mic', 'system')]
    pending = []
    for i in range(6000):
        await asyncio.sleep(max(0, start + (i + 1) / 10 - time.monotonic()))
        pcm = i.to_bytes(2, 'little') * 1600
        if mode == 'before':
            for w in writers:
                # Successful 8e3abdd checkpoint: seek, write, refresh and flush.
                w._fh.seek(WAV_HEADER_BYTES + w.data_bytes)
                w.write(pcm)
                w.update_header()
        else:
            pending.append(pcm)
            if len(pending) == 10:
                batch = b''.join(pending)
                await asyncio.gather(*(asyncio.to_thread(w.checkpoint, batch, db) for w in writers))
                pending.clear()
    for w in writers:
        w.close()
        assert w.frames == 9600000
    conn.close()
    print(mode, 'elapsed', time.monotonic() - start, 'fsync', len(calls),
          {k: v - before[k] for k, v in counters().items()})
