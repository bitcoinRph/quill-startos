"""Recorder alerts with Quill's own headers and a controlling service worker."""
import shutil
import subprocess
from pathlib import Path

import pytest

from .bot.botkit import chromium_path
from .conftest import ADMIN, requires_vad, wait_for


@pytest.mark.skipif(not shutil.which('node'), reason='node is not installed')
def test_recorder_alert_rules():
    subprocess.run(['node', str(Path(__file__).with_name('qa_recorder_alerts.mjs'))], check=True, timeout=60)


@pytest.fixture(scope='module')
def chromium():
    playwright = pytest.importorskip('playwright.sync_api')
    with playwright.sync_playwright() as p:
        exe = chromium_path() or p.chromium.executable_path
        if not Path(exe).is_file():
            pytest.skip('Chromium is not installed')
        browser = p.chromium.launch(executable_path=exe, headless=True)
        yield browser
        browser.close()


@pytest.fixture
def recorder_page(chromium, live_server):
    base, _ = live_server
    ctx = chromium.new_context(service_workers='allow')
    assert ctx.request.post(f'{base}/api/v1/auth/login', data={'password': ADMIN}).ok
    page = ctx.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    page.add_init_script('''
        window.requests = 0
        window.violations = []
        document.addEventListener('securitypolicyviolation', event => violations.push(event.violatedDirective))
        if (window.Notification) Notification.requestPermission = async () => { requests++; return 'denied' }
        navigator.mediaDevices.getUserMedia = async () => {
          const ctx = new AudioContext()
          await ctx.resume()
          return ctx.createMediaStreamDestination().stream
        }
    ''')
    response = page.goto(f'{base}/#/new/recorder')
    assert "worker-src 'self'" in response.headers['content-security-policy']
    assert wait_for(lambda: page.evaluate('!!navigator.serviceWorker.controller'), 10)
    page.reload()
    assert page.evaluate('navigator.serviceWorker.controller.scriptURL').endswith('/sw.js')
    page.get_by_text('Start recording', exact=True).wait_for()
    assert page.evaluate('requests') == 0
    yield page
    violations = page.evaluate('violations')
    ctx.close()
    assert not violations
    assert not errors


def test_permission_only_on_opt_in_and_denial_is_visible(recorder_page):
    page = recorder_page
    page.add_init_script('''
        Object.defineProperty(Notification, 'permission', {configurable: true, value: 'default'})
    ''')
    page.reload()
    page.evaluate('''() => {
        navigator.mediaDevices.getDisplayMedia = async () => { throw Error('Picker opened') }
        Notification.requestPermission = async () => {
          requests++
          Object.defineProperty(Notification, 'permission', {value: 'denied'})
          return 'denied'
        }
    }''')
    page.get_by_role('radio', name='Microphone + tab audio').check()
    page.get_by_text('Start recording', exact=True).click()
    page.get_by_text('Picker opened').wait_for()
    assert page.evaluate('requests') == 0
    page.get_by_role('checkbox', name='Desktop alerts').click()
    assert page.evaluate('requests') == 1
    page.get_by_text('blocked desktop alerts', exact=False).wait_for()
    page.evaluate("delete window.Notification; location.hash = '#/meetings'")
    page.get_by_text('Start recording', exact=True).wait_for(state='detached')
    page.evaluate("location.hash = '#/new/recorder'")
    page.get_by_text('does not support desktop alerts', exact=False).wait_for()


@requires_vad
@pytest.mark.parametrize('throws', [False, True])
def test_alerts_during_real_recording(recorder_page, live_server, throws):
    page = recorder_page
    _, state = live_server
    page.context.grant_permissions(['notifications'])
    page.reload()
    toggle = page.get_by_role('checkbox', name='Desktop alerts')
    assert not toggle.is_checked()
    toggle.check()
    page.reload()
    assert toggle.is_checked()
    # Keep the browser's real constructor in the success case. Observe the calls
    # and simulate clicks, not the operating system's notification tray.
    page.evaluate('''throws => {
        window.alerts = []
        window.focusCalls = 0
        window.focus = () => focusCalls++
        window.Notification = new Proxy(Notification, {construct(target, args) {
          const entry = {args}
          alerts.push(entry)
          if (throws) throw Error('no desktop')
          const notification = Reflect.construct(target, args)
          entry.notification = notification
          for (const type of ['show', 'error']) notification.addEventListener(type, () => { entry.event = type })
          return notification
        }})
    }''', throws)
    page.get_by_role('radio', name='Microphone only').check()
    page.get_by_label('Title', exact=True).fill('PrivateTitle')
    page.get_by_text('Start recording', exact=True).click()
    assert wait_for(lambda: page.evaluate("__quillRecorder.conn === 'open'"), 10)
    mid = page.evaluate('__quillRecorder.meetingId')
    before = page.title()

    def advance_to(ms):
        page.evaluate('''ms => {
            const w = __quillRecorder.silence
            const frames = (ms - w.quietMs) / 100
            for (let i = 0; i < frames; i++) w.frame('mic', 0)
        }''', ms)

    advance_to(899_900)
    page.locator('#toasts').get_by_text('still recording').wait_for()
    assert 'No sound for 15 minutes' in page.title() and page.title() != before
    page.evaluate("location.hash = '#/meetings'")
    page.locator('.rec-bar').wait_for(state='detached')
    page.evaluate('__quillRecorder.change()')
    assert 'No sound for 15 minutes' in page.title()
    assert page.evaluate('alerts.length') == 1
    assert page.evaluate("__quillRecorder.phase === 'recording'")
    advance_to(2_699_900)
    assert wait_for(lambda: page.evaluate('__quillRecorder.silence.quietMs >= 2700000'), 10)
    assert page.evaluate("__quillRecorder.phase === 'recording'")
    assert 'No sound for 45 minutes' in page.title()
    assert page.evaluate('requests') == 0
    assert page.evaluate('alerts.length') == 1
    assert 'PrivateTitle' not in page.evaluate('JSON.stringify(alerts.map(a => a.args))')
    if not throws:
        assert page.evaluate('alerts.every(a => !!a.notification)')
        # A headless browser can accept the request without an OS tray. Report
        # the events separately from the browser API and click handler checks.
        wait_for(lambda: page.evaluate('alerts.every(a => !!a.event)'), 2)
        print('Notification events:', page.evaluate('alerts.map(a => a.event)'))
        page.evaluate("alerts[0].notification.dispatchEvent(new Event('click'))")
        assert page.evaluate('focusCalls') == 1
        assert page.url.endswith('#/meetings')
    page.evaluate("location.hash = '#/new/recorder'")
    page.get_by_text('Stop recording', exact=True).click()
    page.wait_for_url(f'**/#/meeting/{mid}')
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    assert page.evaluate("__quillRecorder.phase === 'idle' && !__quillRecorder.streams.length")
    assert wait_for(lambda: page.title() == 'PrivateTitle · Quill', 5)
    assert page.evaluate('alerts.length') == 1
