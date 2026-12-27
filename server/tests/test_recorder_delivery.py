"""Browser replay: check sample content and offsets, not just total duration."""
import struct

import pytest
import soundfile as sf

from .conftest import requires_vad, state_of, wait_status
from .test_live import new_meeting, read_until

PROTOCOL = 'quill.pcm.v2'


def socket(client, mid):
    return client.websocket_connect(f'/api/v1/meetings/{mid}/live', subprotocols=[PROTOCOL])


def register(ws, *ids):
    assert ws.accepted_subprotocol == PROTOCOL
    assert ws.receive_json()['type'] == 'ready'
    for tid in ids:
        ws.send_json({'type': 'track', 'track_id': tid, 'kind': tid})


def frame(tid, index, ms, value):
    return bytes([len(tid)]) + tid.encode() + struct.pack('>QI', index, ms) + struct.pack('<h', value) * 1600


def ack(ws, tid, samples):
    msg = read_until(ws, lambda m: m['type'] in ('ack', 'error'))[-1]
    assert msg == {'type': 'ack', 'track_id': tid, 'samples': samples}


@requires_vad
def test_pcm_replay_across_drops_and_restarts(make_client):
    c = make_client()
    mid = new_meeting(c, source='browser')
    for i in range(4):
        if i >= 2:
            c = make_client()  # server restarted during replay, same data directory
            assert c.get(f'/api/v1/meetings/{mid}').json()['status'] == 'live'
        with socket(c, mid) as ws:
            register(ws, 'mic', 'system')
            for tid, value in [('mic', 1), ('system', -1)]:
                for j in range(i + 1):  # lose every confirmation on the way back
                    ms = j * 100 + (15000 if j >= 2 else 0)  # paused while offline
                    ws.send_bytes(frame(tid, j * 1600, ms, (j + 1) * value))
                    ack(ws, tid, (max(i, j + 1)) * 1600)
            if i == 3:
                ws.send_json({'type': 'stop'})
    assert wait_status(c, mid, 'ready')['duration_ms'] == 15400
    meetings = state_of(c).meetings
    path = meetings.session_path(meetings.require(mid))
    tracks = meetings.tracks(mid)
    assert len(tracks) == 2
    for track in tracks:
        sign = 1 if track['id'] == 'mic' else -1
        samples = []
        for seg in track['segments']:
            pcm, _ = sf.read(path / seg['file'], dtype='int16')
            samples.extend(pcm.tolist())
        assert samples == [n * sign for n in range(1, 5) for _ in range(1600)]
        assert 15200 in [s['start_offset_ms'] for s in track['segments']]


@requires_vad
def test_order_and_stale_socket(client):
    mid = new_meeting(client, source='browser')

    def reconnect():
        protocols = [PROTOCOL, 'quill.recorder.' + 'a' * 32]
        return client.websocket_connect(f'/api/v1/meetings/{mid}/live', subprotocols=protocols)

    with reconnect() as old:
        register(old, 'mic')
        old.send_bytes(frame('mic', 1600, 100, 99))
        ack(old, 'mic', 3200)
        assert client.get(f'/api/v1/meetings/{mid}').json()['capture_gap'] == {'track': 'mic', 'at_ms': 0}
        with reconnect() as new:
            register(new, 'mic')
            # Try the next unwritten frame, not a replay the cursor would ignore anyway.
            old.send_bytes(frame('mic', 3200, 200, 99))
            old.send_json({'type': 'track_end', 'track_id': 'mic'})
            new.send_bytes(frame('mic', 0, 0, 1))
            ack(new, 'mic', 3200)
            new.send_bytes(frame('mic', 1600, 100, 2))
            ack(new, 'mic', 3200)
            new.send_bytes(frame('mic', 3200, 200, 3))
            ack(new, 'mic', 4800)
            client.post(f'/api/v1/meetings/{mid}/stop')
    saved = wait_status(client, mid, 'ready')
    assert saved['status'] == 'ready' and saved['duration_ms'] == 300
    assert saved['capture_gap'] == {'track': 'mic', 'at_ms': 0}
    meetings = state_of(client).meetings
    path = meetings.session_path(meetings.require(mid))
    assert sf.read(path / 'mic.wav', dtype='int16')[0].tolist() == [99] * 1600 + [3] * 1600
    with socket(client, mid) as ws:
        msg = ws.receive_json()
        assert msg['code'] == 'meeting_closed' and msg['reason'] == 'stopped'
        assert msg['stored']['mic'] == 4800


@requires_vad
def test_browser_timeout_and_old_client(client, monkeypatch):
    from quill_server import live
    monkeypatch.setattr(live, 'BROWSER_GRACE_S', 0.2)
    mid = new_meeting(client, source='browser')
    with client.websocket_connect(f'/api/v1/meetings/{mid}/live') as ws:
        assert ws.receive_json()['type'] == 'ready'
        ws.send_json({'type': 'track', 'track_id': 'mic', 'kind': 'mic'})
        ws.send_bytes(b'\x03mic' + bytes(3200))
        ws.send_json({'type': 'ping'})
        messages = read_until(ws, lambda m: m['type'] == 'pong')
        assert all(m['type'] != 'ack' for m in messages)
    done = wait_status(client, mid, 'ready', timeout=5)
    assert done['duration_ms'] == 100 and done['capture_status'] == 'incomplete'
    with socket(client, mid) as ws:
        assert ws.receive_json()['reason'] == 'expired'


@requires_vad
def test_failed_wav_checkpoint_is_not_confirmed_or_appended_twice(client, monkeypatch):
    from quill_server.live import LiveConnection
    from quill_server.storage import WavWriter

    state = state_of(client)
    mid = new_meeting(client, source='browser')
    sent = []

    async def send(msg):
        sent.append(msg)

    async def record():
        session = state.hub.session(mid)
        conn = LiveConnection(session, send, replay=True)
        await conn.on_text('{"type":"track","track_id":"mic","kind":"mic"}')
        await conn.on_binary(frame('mic', 0, 0, 1))
        original = WavWriter.update_header

        def fail(wav):
            original(wav)
            raise OSError('checkpoint failed')

        with monkeypatch.context() as patch:
            patch.setattr(WavWriter, 'update_header', fail)
            with pytest.raises(OSError):
                await conn.on_binary(frame('mic', 1600, 100, 2))
        assert len(sent) == 1 and sent[0]['samples'] == 1600
        conn.close()
        retry = LiveConnection(session, send, replay=True)
        await retry.on_text('{"type":"track","track_id":"mic","kind":"mic"}')
        await retry.on_binary(frame('mic', 1600, 100, 2))
        assert sent[-1]['samples'] == 3200
        await session.stop()
        await session.finalized.wait()
        retry.close()

    client.portal.call(record)
    files = state.meetings.tracks(mid)[0]['segments']
    assert sum(s['frames_written'] for s in files) == 3200


@requires_vad
def test_repair_and_replay_a_torn_last_frame(make_client):
    c = make_client()
    state = state_of(c)
    mid = new_meeting(c, source='browser')
    with socket(c, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(frame('mic', 0, 0, 1))
        ack(ws, 'mic', 1600)
    c.portal.call(state.hub.shutdown)
    path = state.meetings.session_path(state.meetings.require(mid))
    with (path / 'mic.wav').open('ab') as f:
        f.write(struct.pack('<h', 2) * 501 + b'\x02')  # killed between bytes
    c = make_client()
    with socket(c, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(frame('mic', 1600, 100, 2))
        ack(ws, 'mic', 3200)
        ws.send_json({'type': 'stop'})
    assert wait_status(c, mid, 'ready')['capture_status'] == 'recovered'
    pcm = []
    for s in state_of(c).meetings.tracks(mid)[0]['segments']:
        pcm.extend(sf.read(path / s['file'], dtype='int16')[0].tolist())
    assert pcm == [1] * 1600 + [2] * 1600
    # A final reply lost during transcription must still report the exact
    # stored cursor, even though neither file ends on a whole millisecond.
    with socket(c, mid) as ws:
        assert ws.receive_json()['stored']['mic'] == 3200
