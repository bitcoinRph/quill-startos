import pytest
from starlette.websockets import WebSocketDisconnect

from .conftest import API_KEY, sign_in
from .test_live import new_meeting


@pytest.mark.parametrize('headers', [
    {'Sec-Fetch-Site': 'same-site'}, {'Sec-Fetch-Site': 'cross-site'},
    {'Origin': 'https://quill.test:444'}, {'Origin': 'http://quill.test'},
    {'Origin': 'null'}, {'Origin': 'https://elsewhere.test', 'X-Forwarded-Host': 'elsewhere.test'},
])
def test_other_service_cannot_change_meeting_or_open_cookie_socket(client, headers):
    sign_in(client)
    mid = new_meeting(client, source='browser')
    url = '/api/v1/meetings/' + mid
    assert client.delete(url, headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(url + '/live', headers=headers):
            pytest.fail('cookie socket accepted')
    assert client.get(url, headers=headers).is_success
    assert client.delete(url, headers={**headers, 'Authorization': f'Bearer {API_KEY}'}).is_success


def test_proxy_and_tools(make_client):
    c = make_client(public_url='https://notes.test:8443')
    sign_in(c)
    for headers in [{}, {'Sec-Fetch-Site': 'none'}, {'Sec-Fetch-Site': 'same-origin'},
                    {'Origin': 'https://notes.test:8443', 'X-Forwarded-Proto': 'https', 'Host': 'backend:8080'}]:
        assert c.post('/api/v1/meetings', headers=headers, json={}).is_success
    assert c.post('/api/v1/meetings', headers={'Origin': 'https://notes.test:8080'}, json={}).status_code == 403


def test_no_signout_without_session(client):
    for headers in [{}, {'Cookie': 'quill_session=expired'}]:
        response = client.post('/api/v1/auth/logout', headers=headers)
        assert response.status_code == 401 and 'set-cookie' not in response.headers
