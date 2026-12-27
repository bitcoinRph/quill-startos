import time

import pytest
from starlette.websockets import WebSocketDisconnect

from quill_server.auth import COOKIE_NAME
from .conftest import ADMIN, requires_vad, sign_in, state_of
from .test_live import new_meeting, read_until
from .test_recorder_delivery import socket, register, frame, ack


def test_logout_revokes_original_and_renewal_across_restart(make_client, monkeypatch):
    client = make_client()
    sign_in(client)
    original = dict(client.cookies)
    tomorrow = time.time() + 86401
    monkeypatch.setattr(time, 'time', lambda: tomorrow)
    assert 'set-cookie' in client.get('/api/v1/meetings').headers
    renewed = dict(client.cookies)
    other = make_client()
    sign_in(other)
    assert client.post('/api/v1/auth/logout').is_success
    assert other.get('/api/v1/keys').is_success
    restarted = make_client()
    restarted.headers.clear()
    for copy in [original, renewed]:
        restarted.cookies.update(copy)
        for path in ['meetings', 'keys']:
            assert restarted.get('/api/v1/' + path).status_code == 401


def test_password_clock_does_not_slide(client, monkeypatch):
    start = time.time()
    monkeypatch.setattr(time, 'time', lambda: start)
    sign_in(client)
    for day in (20, 40, 60, 80, 89):
        monkeypatch.setattr(time, 'time', lambda: start + day * 86400)
        assert client.get('/api/v1/meetings').is_success
    monkeypatch.setattr(time, 'time', lambda: start + 90 * 86400)
    assert client.get('/api/v1/keys').status_code == 401


def test_pre_upgrade_cookie_prompts_once(client):
    client.headers.clear()
    client.cookies.set(COOKIE_NAME, state_of(client).auth._signer.dumps({'u': 'admin'}))
    assert not client.get('/api/v1/auth/me').json()['authenticated']
    client.cookies.clear()
    sign_in(client)
    assert client.get('/api/v1/auth/me').json()['authenticated']


@requires_vad
def test_running_call_replays_after_upgrade_and_one_login(make_client):
    old = make_client()
    mid = new_meeting(old, source='browser')
    prefix = frame('mic', 0, 0, 5)
    suffix = frame('mic', 1600, 100, 6)
    with socket(old, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(prefix)
        ack(ws, 'mic', 1600)

    client = make_client()
    client.headers.clear()
    client.cookies.set(COOKIE_NAME, state_of(old).auth._signer.dumps({'u': 'admin'}), domain='testserver.local')
    with pytest.raises(WebSocketDisconnect):
        with socket(client, mid):
            pytest.fail('old cookie must prompt for a password')
    assert client.post('/api/v1/auth/login', json={'password': ADMIN}).is_success
    with socket(client, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(prefix)
        ack(ws, 'mic', 1600)
        ws.send_bytes(suffix)
        ack(ws, 'mic', 3200)
    service = state_of(client).meetings
    folder = service.session_path(service.require(mid))
    segments = service.tracks(mid)[0]['segments']
    assert b''.join((folder / s['file']).read_bytes()[44:] for s in segments) == prefix[16:] + suffix[16:]


@requires_vad
def test_logout_leaves_socket_write_only(client):
    sign_in(client)
    mid = new_meeting(client, source='browser')
    state = state_of(client)
    with socket(client, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(frame('mic', 0, 0, 1))
        ack(ws, 'mic', 1600)
        assert client.post('/api/v1/auth/logout').is_success
        for kind in ['partial', 'highlight', 'segment']:
            state.bus.publish(mid, {'type': kind, 'text': 'synthetic'})
        state.bus.publish(mid, {'type': 'status', 'status': 'live', 'barrier': True})
        events = read_until(ws, lambda m: m.get('barrier'))
        assert all(m['type'] == 'status' for m in events)
        ws.send_json({'type': 'note', 'markdown': 'changed'})
        assert ws.receive_json()['code'] == 'session_required'
        ws.send_bytes(frame('mic', 1600, 100, 2))
        ack(ws, 'mic', 3200)
    with pytest.raises(WebSocketDisconnect):
        with socket(client, mid):
            pytest.fail('reconnected without signing in')
    sign_in(client)
    with socket(client, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(frame('mic', 3200, 200, 3))
        ack(ws, 'mic', 4800)
