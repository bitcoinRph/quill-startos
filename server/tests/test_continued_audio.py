from playwright.sync_api import expect

from quill_server import live
from .conftest import requires_vad, wait_for
from .test_qa_recorder_alerts import chromium, recorder_page  # noqa: F401
from .test_recorder_browser import start, disconnect, restore


@requires_vad
def test_follow_audio_both_ways_and_show_each_gap_once(recorder_page, live_server, monkeypatch):
    page = recorder_page
    _, state = live_server
    monkeypatch.setattr(live, 'BROWSER_GRACE_S', 0.2)
    old = start(page)
    disconnect(page)
    assert wait_for(lambda: state.meetings.require(old)['status'] == 'ready', 10)
    assert state.meetings.require(old)['capture_status'] == 'incomplete'
    restore(page)
    assert wait_for(lambda: page.evaluate('__quillRecorder.meetingId') != old, 10)
    mid = page.evaluate('__quillRecorder.meetingId')
    assert wait_for(lambda: page.evaluate("__quillRecorder.label === 'Recording'"), 5)
    page.evaluate('''() => {
      __quillRecorder.reportGap('mic', 1000)
      __quillRecorder.reportGap('system', 200)
      __quillRecorder.reportGap('mic', 1000)
    }''')
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    page.wait_for_url(f'**/#/meeting/{mid}')
    second = state.meetings.view(state.meetings.require(mid))
    assert second.get('continued_from') == old
    assert second['capture_gaps'] == [{'track': 'system', 'at_ms': 200}, {'track': 'mic', 'at_ms': 1000}]
    body = page.locator('.mpage')
    expect(body).to_contain_text('Microphone sound was interrupted at 0:01')
    expect(body).to_contain_text('Shared sound was interrupted at 0:00')
    body.locator(f'a[href="#/meeting/{old}"]').click()
    body.locator(f'a[href="#/meeting/{mid}"]').wait_for()
    expect(body).not_to_contain_text('Incomplete recording')
    expect(body).not_to_contain_text('missing')
    body.locator(f'a[href="#/meeting/{mid}"]').click()
    page.wait_for_url(f'**/#/meeting/{mid}')
