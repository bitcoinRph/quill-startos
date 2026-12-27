from playwright.sync_api import expect

from .conftest import requires_vad, state_of, wait_for
from .test_live import new_meeting, read_until
from .test_qa_recorder_alerts import chromium  # noqa: F401


@requires_vad
def test_legacy_clock_starts_after_prior_pieces(make_client):
    c = make_client()
    mid = new_meeting(c, source='browser')
    for _ in range(2):
        with c.websocket_connect(f'/api/v1/meetings/{mid}/live') as ws:
            ws.receive_json()
            ws.send_json({'type': 'track', 'track_id': 'mic', 'kind': 'mic'})
            ws.send_bytes(b'\x03mic' + bytes(32000))
            ws.send_json({'type': 'ping'})
            read_until(ws, lambda m: m['type'] == 'pong')
        c.__exit__(None, None, None)
        c = make_client()
    assert state_of(c).meetings.tracks(mid)[0]['segments'][-1]['start_offset_ms'] >= 1000


def test_open_page_warns_once_idle_and_never_reloads(live_server, chromium):
    url, _ = live_server
    page = chromium.new_page(service_workers='block')
    page.goto(url + '/#/signin')
    assert wait_for(lambda: page.evaluate('!!window.__quillRecorder'))
    page.evaluate("window.marker = 77; __quillRecorder.phase = 'recording'")
    headers = page.request.head(url + '/js/main.js').headers
    assert headers.get('x-quill-ui')
    page.route('**/js/main.js', lambda route: route.fulfill(status=200, headers={'x-quill-ui': 'different'}))
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(250)
    text = page.get_by_text('Quill was updated. Reload this page.', exact=True)
    expect(text).not_to_be_visible()
    page.evaluate("__quillRecorder.phase = 'idle'; __quillRecorder.change()")
    expect(text).to_be_visible()
    assert page.evaluate('window.marker') == 77
    page.close()
