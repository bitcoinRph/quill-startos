"""Cookie requests from browsers without Sec-Fetch-Site behind a TLS proxy."""

import pytest
from starlette.websockets import WebSocketDisconnect

from .conftest import ADMIN, sign_in
from .test_live import new_meeting


@pytest.mark.parametrize('host', ['notes.test:8443', 'other.test:9443'])
@pytest.mark.parametrize('forwarded', [False, True])
@pytest.mark.parametrize('action', ['login', 'create', 'live', 'logout'])
def test_https_browser_over_http(make_client, host, forwarded, action):
    client = make_client(public_url='https://notes.test:8443')
    client.headers.pop('Authorization')
    headers = {'Host': host, 'Origin': f'https://{host}'}
    if forwarded:
        headers['X-Forwarded-Proto'] = 'https'

    if action == 'login':
        assert client.post('/api/v1/auth/login', headers=headers, json={'password': ADMIN}).is_success
        assert 'quill_session' in client.cookies
        return

    sign_in(client)
    if action == 'create':
        assert client.post('/api/v1/meetings', headers=headers, json={'source': 'browser'}).is_success
    elif action == 'live':
        mid = new_meeting(client, source='browser')
        with client.websocket_connect(f'/api/v1/meetings/{mid}/live', headers=headers) as ws:
            assert ws.receive_json()['type'] == 'ready'
    else:
        assert client.post('/api/v1/auth/logout', headers=headers).is_success
        assert 'quill_session' not in client.cookies


@pytest.mark.parametrize('forwarded', [False, True])
@pytest.mark.parametrize('scheme,host,origin', [
    ('https', 'other.test:9443', 'http://other.test:9443'),
    ('http', 'other.test:9443', 'https://other.test:8443'),
    ('http', 'other.test:9443', 'https://foreign.test:9443'),
    ('http', 'other.test:9443', 'null'),
    ('http', 'other.test:80', 'https://other.test'),
    ('http', 'other.test', 'https://other.test:80'),
    ('http', 'other.test:443', 'http://other.test'),
    ('http', 'other.test', 'http://other.test:443'),
])
def test_foreign_browser_denied(client, scheme, host, origin, forwarded):
    sign_in(client)
    mid = new_meeting(client, source='browser')
    headers = {'Host': host, 'Origin': origin, 'X-Forwarded-Host': 'foreign.test:9443'}
    if forwarded:
        headers['X-Forwarded-Proto'] = 'https'
    base = f'{scheme}://testserver/api/v1'
    socket = 'wss' if scheme == 'https' else 'ws'
    assert client.post(base + '/auth/login', headers=headers, json={'password': ADMIN}).status_code == 403
    assert client.post(base + '/meetings', headers=headers, json={}).status_code == 403
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(f'{socket}://testserver/api/v1/meetings/{mid}/live', headers=headers):
            pytest.fail('cookie socket accepted')
    assert closed.value.code == 4403
    assert client.post(base + '/auth/logout', headers=headers).status_code == 403
    assert 'quill_session' in client.cookies


@pytest.mark.parametrize('proto,origin', [
    ('https', 'http://other.test'),
    ('http', 'https://other.test'),
])
def test_forwarded_scheme_distinguishes_implicit_ports(client, proto, origin):
    sign_in(client)
    headers = {'Host': 'other.test', 'Origin': origin, 'X-Forwarded-Proto': proto}
    assert client.post('/api/v1/meetings', headers=headers, json={}).status_code == 403


@pytest.mark.parametrize('host,origin', [
    ('other.test', 'https://other.test'),
    ('other.test:443', 'https://other.test'),
    ('other.test', 'https://other.test:443'),
    ('[::1]:443', 'https://[::1]'),
    ('other.test:80', 'http://other.test'),
    ('other.test', 'http://other.test:80'),
])
def test_default_port_can_be_implicit(client, host, origin):
    sign_in(client)
    headers = {'Host': host, 'Origin': origin}
    assert client.post('/api/v1/meetings', headers=headers, json={}).is_success
