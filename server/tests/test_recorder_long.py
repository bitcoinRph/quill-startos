"""Use holes for the hours between known samples."""
import struct
import wave

import pytest

from quill_server import live
from quill_server.storage import SAMPLE_RATE, WAV_HEADER_BYTES, WavWriter
from .conftest import frames, requires_vad, speech_pcm, state_of
from .test_live import new_meeting
from .test_recorder_delivery import frame


def test_checkpoint_rolls_back_even_after_header_changed(tmp_path, monkeypatch):
    w = WavWriter(tmp_path / 'mic.wav')
    db = tmp_path / 'db'
    w.checkpoint(b'ab', db)
    original = w.path.read_bytes()
    update = w.update_header

    def broken():
        update()
        raise struct.error('bad length')

    with monkeypatch.context() as m:
        m.setattr(w, 'update_header', broken)
        with pytest.raises(struct.error):
            w.checkpoint(b'cd', db)
    assert w.frames == 1 and w.path.read_bytes() == original
    w.checkpoint(b'ef', db)
    w.close()
    assert w.path.read_bytes()[44:] == b'abef'


def test_checkpoint_never_confirms_a_short_disk_write(tmp_path, monkeypatch):
    writer = WavWriter(tmp_path / 'mic.wav')
    db = tmp_path / 'db'
    writer.checkpoint(b'ab', db)
    original = writer.path.read_bytes()
    assert writer._fh is not None
    write = writer._fh.write
    with monkeypatch.context() as m:
        m.setattr(writer._fh, 'write', lambda data: write(data[:2] if data == b'cdef' else data))
        with pytest.raises(OSError):
            writer.checkpoint(b'cdef', db)
    assert writer.frames == 1 and writer.path.read_bytes() == original
    writer.checkpoint(b'cdef', db)
    writer.close()
    assert writer.path.read_bytes()[44:] == b'abcdef'


@requires_vad
@pytest.mark.parametrize('replay', [True, False])
def test_rotating_wav_uses_sample_clock(client, monkeypatch, replay):
    state = state_of(client)
    mid = new_meeting(client, source='browser' if replay else 'api')
    sent = []

    async def send(msg):
        sent.append(msg)

    async def record():
        session = state.hub.session(mid)
        conn = live.LiveConnection(session, send, replay=replay)
        await conn.on_text('{"type":"track","kind":"mic","track_id":"mic"}')
        for i in range(3):
            packet = frame('mic', 1600 * i, 100 * i, 1 + i)
            await conn.on_binary(packet if replay else packet[:4] + packet[16:])
        if replay:
            await conn.on_binary(packet)
            assert sent[-1]['samples'] == 4800
        await session.stop()
        await session.finalized.wait()

    monkeypatch.setattr(live, 'PIECE_FRAMES', 2400, raising=False)
    client.portal.call(record)
    segments = state.meetings.tracks(mid)[0]['segments']
    assert len(segments) >= 2
    meeting = state.meetings.require(mid)
    assert not meeting['capture_gap']
    data = b''
    for seg in segments:
        assert seg['start_offset_ms'] == len(data) // 32
        if replay:
            assert seg['first_sample'] == len(data) // 2
        with wave.open(str(state.meetings.session_path(meeting) / seg['file'])) as wav:
            data += wav.readframes(wav.getnframes())
    assert data == b''.join(struct.pack('<h', n) * 1600 for n in (1, 2, 3))


@requires_vad
def test_recognized_words_use_the_original_clock_after_rotation(client, monkeypatch):
    state = state_of(client)
    mid = new_meeting(client, source='browser')
    clip = speech_pcm()
    clip += bytes(32000 + (-len(clip) % 3200))
    offset = 38 * 3600 * 1000
    monkeypatch.setattr(live, 'PIECE_FRAMES', len(clip) // 2)

    async def record():
        session = state.hub.session(mid)
        session.register_track({'track_id': 'mic', 'kind': 'mic'}, None)
        for i, packet in enumerate(frames(clip * 2, 'mic')):
            await session.on_frame('mic', packet[4:], offset + i * 100)
        await session.stop()
        await session.finalized.wait()

    client.portal.call(record)
    words = [(w['s'], w['e']) for s in state.meetings.segments(mid) for w in s['words']]
    ms = len(clip) // 32
    first = [(a, b) for a, b in words if a < offset + ms]
    assert first and first[0][0] >= offset
    assert words == first + [(a + ms, b + ms) for a, b in first]


def test_restart_recovers_all_forty_hours_past_bad_meeting(make_client, caplog):
    client = make_client()
    state = state_of(client)

    def interrupted():
        mid = new_meeting(client, source='browser')
        state.meetings.add_uploaded_track(mid, 'mic', 'me', 'mic.wav', 'mic')
        state.meetings.set_status(mid, 'live')
        return mid, state.meetings.session_path(state.meetings.require(mid)) / 'mic.wav'

    bad, broken = interrupted()
    broken.write_bytes(b'bad')
    wrong, unknown = interrupted()
    unknown.write_bytes(b'not a recording' * 20)
    malformed, saved = interrupted()
    WavWriter(saved).close()
    state.db.execute("UPDATE tracks SET segments_json='{' WHERE meeting_id=?", (malformed,))
    mid, path = interrupted()
    frames = 40 * 3600 * SAMPLE_RATE
    WavWriter(path).close()
    with path.open('r+b') as f:
        f.seek(WAV_HEADER_BYTES)
        f.write(b'ab')
        f.seek(WAV_HEADER_BYTES + frames * 2 - 2)
        f.write(b'yz')
    state = state_of(make_client())
    for empty in (bad, wrong):
        assert state.hub.sessions[empty].stored == {'mic': 0}
        assert state.meetings.require(empty)['capture_status'] == 'recovered'
        assert not state.meetings.require(empty)['capture_gap']
    assert broken.read_bytes() == b'bad'
    assert state.meetings.require(malformed)['capture_status'] == 'incomplete' and malformed in caplog.text
    assert state.meetings.require(malformed)['status'] == 'failed'
    assert unknown.read_bytes() == b'not a recording' * 20 and saved.exists()
    assert state.hub.sessions[mid].stored['mic'] == frames
    pieces = state.meetings.tracks(mid)[0]['segments']
    assert len(pieces) >= 2
    n = 0
    for piece in pieces:
        assert piece['start_offset_ms'] == n // 16
        with wave.open(str(path.parent / piece['file'])) as wav:
            if not n:
                assert wav.readframes(1) == b'ab'
            n += wav.getnframes()
            if n == frames:
                wav.setpos(wav.getnframes() - 1)
                assert wav.readframes(1) == b'yz'
    assert n == frames
