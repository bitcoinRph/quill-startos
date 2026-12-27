"""Crash recovery must keep the other WAVs and the browser's sample clock."""
import pytest

from quill_server import live
from quill_server.storage import WAV_HEADER_BYTES, WavWriter
from .conftest import requires_vad, speech_pcm, state_of, wait_status
from .test_live import new_meeting
from .test_recorder_delivery import frame


def audio(meetings, mid, directory, tid):
    track = next(t for t in meetings.tracks(mid) if t['id'] == tid)
    return b''.join((directory / s['file']).read_bytes()[WAV_HEADER_BYTES:] for s in track['segments'])


@pytest.mark.parametrize('ext', ['opus', 'flac', 'm4a'])
def test_recovery_keeps_compressed_first_piece(make_client, ext):
    c = make_client()
    m = state_of(c).meetings
    mid = new_meeting(c, source='browser')
    folder = m.session_path(m.require(mid))
    first: dict = dict(file=f'mic.{ext}', start_offset_ms=0, end_offset_ms=100, frames_written=1600, first_sample=0)
    second: dict = dict(file='mic-2.wav', start_offset_ms=200, end_offset_ms=300, frames_written=1600)
    compressed = folder / first['file']
    compressed.write_bytes(b'keep this piece unchanged')
    writer = WavWriter(folder / second['file'])
    writer.write(bytes(3200))
    writer.close()
    for segment in [first, second]:
        m.upsert_track(mid, 'mic', kind='mic', speaker='me', label=None, participant_id=None,
                       offset_ms=segment['start_offset_ms'], segment=segment)
    m.set_status(mid, 'live')
    state = state_of(make_client())
    assert state.meetings.tracks(mid)[0]['segments'] == [first, dict(second, first_sample=1600)]
    assert state.meetings.gaps(state.meetings.require(mid)) == []
    assert state.hub.sessions[mid].stored['mic'] == 3200
    assert compressed.read_bytes() == b'keep this piece unchanged'


@requires_vad
@pytest.mark.parametrize('place', ['other', 'first', 'middle', 'last'])
@pytest.mark.parametrize('damage', ['missing', 'empty', 'short', 'header', 'unknown'])
@pytest.mark.parametrize('confirmed', [0, 1600])
def test_recover_around_bad_piece(make_client, place, damage, confirmed):
    c = make_client()
    meetings = state_of(c).meetings
    mid = new_meeting(c, source='browser')
    directory = meetings.session_path(meetings.require(mid))
    clip = speech_pcm()
    count = len(clip) // 2
    bad_track = 'system' if place == 'other' else 'mic'
    order = {'other': 'XG', 'first': 'XG', 'middle': 'GXG', 'last': 'GX'}[place]
    cursor = logical = 0
    offsets = []
    for i, kind in enumerate(order):
        bad = kind == 'X'
        tid = bad_track if bad else 'mic'
        at = 3000 + 7000 * i  # pauses are not samples
        name = f'{tid}-{i}.wav'
        path = directory / name
        if bad:
            lost_at = at
            damaged = path
            if damage == 'header':
                WavWriter(path).close()
            elif damage != 'missing':
                path.write_bytes({'empty': b'', 'short': bytes(20), 'unknown': b'not audio' * 20}[damage])
            original = path.read_bytes() if path.exists() else None
        else:
            WavWriter(path).close()
            with path.open('ab') as f:  # stale lengths, but real PCM
                f.write(clip)
            offsets.append(at)
            cursor = logical + count
        segment = dict(file=name, start_offset_ms=at, frames_written=confirmed if bad else 0, end_offset_ms=at)
        if damage != 'short':  # also exercise legacy pieces without a sample index
            segment['first_sample'] = logical
        meetings.upsert_track(mid, tid, kind=tid, speaker=tid, label=None, participant_id=None,
                              offset_ms=at, segment=segment)
        if tid == 'mic':
            logical += confirmed if bad else count
    if confirmed:
        meetings.add_segment(mid, track_id=bad_track, speaker='me', start_ms=lost_at, end_ms=lost_at + 100,
                             text='already transcribed', words=None)
    meetings.set_status(mid, 'live')
    c = make_client()
    state = state_of(c)
    row = state.meetings.require(mid)
    assert row['status'] == 'live'
    assert row['capture_status'] == ('incomplete' if confirmed else 'recovered')
    gaps = [{'track': bad_track, 'at_ms': lost_at}] if confirmed else []
    assert state.meetings.gaps(row) == gaps
    expected = {'mic': cursor}
    if place == 'other':
        expected['system'] = 0
    assert state.hub.sessions[mid].stored == expected
    assert all(s['file'] != damaged.name for t in state.meetings.tracks(mid) for s in t['segments'])
    c.portal.call(state.hub.stop, mid)
    assert wait_status(c, mid, 'ready', timeout=5)['status'] == 'ready'
    assert audio(state.meetings, mid, directory, 'mic') == clip * len(offsets)
    transcript = state.meetings.segments(mid)
    if confirmed:
        assert [s['start_ms'] for s in transcript if s['text'] == 'already transcribed'] == [lost_at]
    words = [w['s'] for s in transcript for w in s['words'] or []]
    assert all(any(start <= ms < start + count // 16 for ms in words) for start in offsets)
    assert (damaged.read_bytes() if damaged.exists() else None) == original


@requires_vad
@pytest.mark.parametrize('cut', ['before_register', 'after_register', 'first_sample'])
def test_power_cut_while_rotating(make_client, monkeypatch, cut):
    c = make_client()
    state = state_of(c)
    mid = new_meeting(c, source='browser')
    monkeypatch.setattr(live, 'PIECE_FRAMES', 1600)
    sent = []

    async def send(msg):
        sent.append(msg)

    async def connect(session):
        conn = live.LiveConnection(session, send, replay=True)
        await conn.on_text('{"type":"track","track_id":"mic","kind":"mic"}')
        return conn

    def interrupt(writer, pcm, database):
        if cut == 'first_sample':
            writer.write(pcm[:2])
        else:
            writer._fh.truncate(0)  # even the unsynced header was lost
        raise OSError('power cut')

    async def record():
        session = state.hub.session(mid)
        conn = await connect(session)
        await conn.on_binary(frame('mic', 0, 0, 1))
        with monkeypatch.context() as patch:
            if cut == 'before_register':
                def crash(*args, **kwargs):
                    raise OSError('power cut')
                patch.setattr(state.meetings, 'upsert_track', crash)
            else:
                patch.setattr(WavWriter, 'checkpoint', interrupt)
            with pytest.raises(OSError, match='power cut'):
                await conn.on_binary(frame('mic', 1600, 100, 2))
        # Don't let the old server refresh the header or the track row.
        if session.active:
            handle = session.active.pop('mic').wav._fh
            assert handle is not None
            handle.close()
        session.abandon()

    c.portal.call(record)
    assert [m['samples'] for m in sent] == [1600]
    c = make_client()
    state = state_of(c)
    session = state.hub.sessions[mid]
    assert session.stored['mic'] == (1601 if cut == 'first_sample' else 1600)

    async def replay():
        conn = await connect(session)
        for _ in range(2):
            await conn.on_binary(frame('mic', 1600, 100, 2))
            assert sent[-1]['samples'] == 3200
        await session.stop()
        await session.finalized.wait()

    c.portal.call(replay)
    done = wait_status(c, mid, 'ready', timeout=5)
    assert done['status'] == 'ready' and done['capture_status'] == 'recovered'
    assert not done.get('capture_gap')
    directory = state.meetings.session_path(state.meetings.require(mid))
    assert audio(state.meetings, mid, directory, 'mic') == b'\x01\0' * 1600 + b'\x02\0' * 1600
    assert live.stored_samples(state.meetings, mid) == {'mic': 3200}


def test_empty_recording_waits_for_browser_only(make_client):
    c = make_client()
    meetings = state_of(c).meetings
    browser = new_meeting(c, source='browser')
    other = new_meeting(c, source='api')
    for mid in (browser, other):
        meetings.add_uploaded_track(mid, 'mic', 'me', 'mic.wav', 'mic')
        meetings.set_status(mid, 'live')
    c = make_client()
    state = state_of(c)
    assert state.meetings.require(other)['status'] == 'failed'
    assert state.meetings.require(browser)['status'] == 'live'
    c.portal.call(state.hub.stop, browser)
    assert wait_status(c, browser, 'failed', timeout=5)['status'] == 'failed'


def test_confirmed_suffix_lost_after_pause(make_client):
    c = make_client()
    meetings = state_of(c).meetings
    mid = new_meeting(c, source='browser')
    meetings.upsert_track(mid, 'mic', kind='mic', speaker='me', label=None, participant_id=None, offset_ms=30000,
                          segment=dict(file='mic.wav', start_offset_ms=30000, first_sample=0,
                                       frames_written=48000, end_offset_ms=33000))
    writer = WavWriter(meetings.session_path(meetings.require(mid)) / 'mic.wav')
    writer.write(bytes(32002))
    writer.close()
    meetings.set_status(mid, 'live')
    state = state_of(make_client())
    assert state.hub.sessions[mid].stored == {'mic': 16001}
    assert state.meetings.gaps(state.meetings.require(mid)) == [{'track': 'mic', 'at_ms': 31000}]
