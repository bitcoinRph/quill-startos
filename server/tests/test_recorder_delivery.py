"""Browser replay: check sample content and offsets, not just total duration."""
import struct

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
    with socket(client, mid) as old:
        register(old, 'mic')
        old.send_bytes(frame('mic', 1600, 100, 99))
        ack(old, 'mic', 0)  # cannot skip a hole
        with socket(client, mid) as new:
            register(new, 'mic')
            old.send_json({'type': 'track_end', 'track_id': 'mic'})
            old.send_bytes(frame('mic', 0, 0, 99))
            new.send_bytes(frame('mic', 0, 0, 1))
            ack(new, 'mic', 1600)
            new.send_bytes(frame('mic', 1600, 100, 2))
            ack(new, 'mic', 3200)
            client.post(f'/api/v1/meetings/{mid}/stop')
    assert wait_status(client, mid, 'ready')['duration_ms'] == 200
    with socket(client, mid) as ws:
        msg = ws.receive_json()
        assert msg['code'] == 'meeting_closed' and msg['reason'] == 'stopped'
        assert msg['stored']['mic'] == 3200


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
