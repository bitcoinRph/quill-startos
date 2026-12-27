import time

import numpy as np
import soundfile as sf
from playwright.sync_api import sync_playwright

from quill_server import auth
from quill_server.bot.session import CHROMIUM_ARGS
from .bot.botkit import chromium_path
from .conftest import ADMIN, requires_vad, sign_in, wait_for


def test_renew_daily_and_on_browser_start(client, monkeypatch):
    sign_in(client)
    url = '/api/v1/meetings'
    assert 'set-cookie' not in client.get(url).headers
    assert 'set-cookie' in client.post(url, json={'source': 'browser'}).headers
    tomorrow = time.time() + 86401
    with monkeypatch.context() as patch:
        patch.setattr(time, 'time', lambda: tomorrow)
        assert 'set-cookie' in client.get(url).headers
        assert 'set-cookie' not in client.get(url).headers


def test_password_and_secret_replacement_end_read_access(make_client):
    c = make_client()
    sign_in(c)
    for replacement in ({'admin_password': 'changed'}, {'session_secret': 'z'*32}):
        other = make_client(**replacement)
        other.headers.clear()
        other.cookies.update(c.cookies)
        assert other.get('/api/v1/meetings').status_code == 401


@requires_vad
def test_signed_out_minute_and_drop_keeps_every_sample(live_server, monkeypatch):
    url, state = live_server
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium_path(), args=[
            *CHROMIUM_ARGS, '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(15000)
        assert page.request.post(url + '/api/v1/auth/login', data={'password': ADMIN}).ok
        page.goto(url + '/#/new/recorder')
        assert wait_for(lambda: page.evaluate('!!window.__quillRecorder'))
        mid = page.evaluate('''async () => {
          const r = window.r = __quillRecorder
          window.count = 0
          const send = r.sendBinary.bind(r)
          r.sendBinary = (id, data) => {
            const pcm = new Int16Array(data)
            for (let i=0; i<pcm.length; i++) pcm[i] = ++count
            send(id, data)
          }
          return r.start({mode:'mic', title:'PRIVATE-CALL'})
        }''')
        assert wait_for(lambda: page.evaluate("r.queue('mic').confirmed > 0"), 5)
        monkeypatch.setattr(auth, 'COOKIE_MAX_AGE', -1)
        start = time.monotonic()
        page.get_by_text('Sign in again to see this call. It is still being recorded.', exact=True).wait_for()
        assert not page.request.get(url + '/api/v1/meetings').ok
        page.evaluate("location.hash = '#/new/recorder'")
        page.wait_for_timeout(2000)
        assert 'PRIVATE-CALL' not in page.locator('body').inner_text()
        assert page.evaluate("r.phase === 'recording'")
        n = page.evaluate("r.queue('mic').confirmed")
        assert wait_for(lambda: page.evaluate(f"r.queue('mic').confirmed > {n}"), 5)
        page.evaluate('r._dropSocket()')
        page.wait_for_timeout(max(0, 60000 - (time.monotonic() - start)*1000))
        assert page.evaluate('r.queueBytes') > 32000
        monkeypatch.undo()
        page.locator('input[type=password]').fill(ADMIN)
        page.get_by_role('button', name='Sign in', exact=True).click()
        page.get_by_text('Stop recording', exact=True).click()
        assert wait_for(lambda: page.evaluate("r.phase === 'idle'"))
        count = page.evaluate('count')
        folder = state.meetings.session_path(state.meetings.require(mid))
        pieces = state.meetings.tracks(mid)[0]['segments']
        pcm = np.concatenate([sf.read(folder / s['file'], dtype='int16')[0] for s in pieces])
        print('numbered samples', count, 'stored', len(pcm))
        assert count > 960000 and np.array_equal(pcm, np.arange(1, count+1).astype('int16'))
        browser.close()
