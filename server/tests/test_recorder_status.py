from playwright.sync_api import expect

from .conftest import requires_vad, wait_for
from .test_qa_recorder_alerts import chromium, recorder_page  # noqa: F401
from .test_recorder_browser import start


@requires_vad
def test_quiet_after_first_sound_is_not_a_failed_share(recorder_page):
    p = recorder_page
    p.evaluate('''() => {
        window.r = __quillRecorder
        navigator.mediaDevices.getDisplayMedia = navigator.mediaDevices.getUserMedia
    }''')
    p.evaluate('r.start({mode:"tab", title:"Test share"})')
    bar = p.locator('.rec-bar')
    expect(p.get_by_text('No call sound yet.', exact=False)).to_be_visible()
    expect(bar.get_by_text('Waiting for call sound', exact=True)).to_be_visible()
    p.evaluate('r.onFrame({ id: "system", pcm: new ArrayBuffer(3200), rms: 0.04 })')
    expect(bar.get_by_text('Recording', exact=True)).to_be_visible()
    p.wait_for_timeout(3600)
    assert 'Waiting for call sound' not in bar.inner_text()
    assert 'No call sound yet' not in p.locator('body').inner_text()
    p.get_by_text('Pause', exact=True).click()
    p.get_by_text('Resume', exact=True).click()
    expect(bar.get_by_text('Recording', exact=True)).to_be_visible()
    p.evaluate('r.retryShare()')
    expect(p.get_by_text('No call sound yet.', exact=False)).to_be_visible()
    expect(bar.get_by_text('Waiting for call sound', exact=True)).to_be_visible()
    p.evaluate('r.onFrame({ id: "system", pcm: new ArrayBuffer(3200), rms: 0.04 })')
    expect(bar.get_by_text('Recording', exact=True)).to_be_visible()
    p.get_by_text('Stop recording', exact=True).click()


@requires_vad
def test_long_silence_duration(recorder_page):
    p = recorder_page
    start(p)
    p.evaluate('''() => {
        const w = __quillRecorder.silence
        for (let i=0; i<108000; i++) w.frame('mic', 0)
    }''')
    expect(p.locator('#toasts')).to_contain_text('No sound for 3 hours.')
    assert 'No sound for 3 hours' in p.title()
    p.get_by_text('Stop recording', exact=True).click()


@requires_vad
def test_wrong_address_keeps_unsent_audio_without_retry(recorder_page, monkeypatch):
    from quill_server import app
    p = recorder_page
    start(p)
    original = app.same_origin
    monkeypatch.setattr(app, 'same_origin', lambda request, url: request.scope['type'] != 'websocket' and original(request, url))
    p.evaluate('window.r = __quillRecorder; r._dropSocket()')
    expect(p.locator('body')).to_contain_text('This address cannot record')
    expect(p.locator('body')).to_contain_text('https://quill.test')
    assert wait_for(lambda: p.evaluate('r.queueBytes > 0'))
    p.wait_for_timeout(2000)
    assert p.evaluate('!r.ws && r.queueBytes > 0')
    p.get_by_text('Stop recording', exact=True).click()
    p.get_by_text('Download the unsaved audio').wait_for()
