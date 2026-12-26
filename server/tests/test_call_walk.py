"""Count trusted clicks against a separate Quill process. No remote model or devices."""
import asyncio
import multiprocessing
import os
import re
import socket
from pathlib import Path

import httpx
import pytest
import uvicorn

from quill_server.app import create_app
from quill_server.asr import Utterance
from quill_server.config import Config
from quill_server.state import AppState
from quill_server.util import iso
from .bot.botkit import chromium_path
from .conftest import ADMIN, MODELS_DIR, TEST_WAV, FakeEngine, requires_parakeet, wait_for
from .llm_fake import FakeLlm


class GardenCall(FakeEngine):
    def transcribe(self, samples, language=None):
        return [Utterance(0, len(samples) // 16, 'We discussed the harbor garden plan. ' * 10, [])]


def serve(directory, sock):
    def reply(body):
        if FakeLlm.system_of(body).startswith('You title'):
            return 'Harbor garden planning'
        stamps = re.findall(r'\[\d+:\d\d:\d\d\]', FakeLlm.user_of(body))
        return 'We discussed the harbor garden plan. ' + (stamps or ['[0:00:00]'])[0]

    model = FakeLlm(reply)

    failed = False

    async def respond(request):
        nonlocal failed
        await asyncio.sleep(1.3)
        if b'Winter planting' in request.content and not failed:
            failed = True
            return httpx.Response(503)
        return model.handler(request)

    config = Config.from_env({
        'QUILL_DATA_DIR': str(directory), 'QUILL_MODELS_DIR': str(MODELS_DIR),
        'QUILL_ADMIN_PASSWORD': ADMIN, 'QUILL_COMPRESS_AUDIO': 'false',
        'QUILL_LLM_BASE_URL': 'http://llm.test/v1', 'QUILL_LLM_MODEL': 'fake',
    })
    state = AppState.create(config, engine=GardenCall(),
                            notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)))

    async def label_speakers(mid):
        await asyncio.sleep(1.8)

    state.hooks.on('transcript.ready', label_speakers)
    for title in ('Garden supplies', 'Greenhouse plans', 'Winter planting', 'Test clip', 'Long meeting'):
        mid = state.meetings.create(title, 'api')['id']
        state.meetings.replace_segments(mid, [dict(track_id='', speaker='Jo', start_ms=i*1000, end_ms=i*1000+900,
            text='We discussed the harbor garden plan. ' * (1 if title == 'Test clip' else 14))
            for i in range(60 if title == 'Long meeting' else 1)])
        state.meetings._set(mid, {'status': 'ready'})
        if title in ('Garden supplies', 'Greenhouse plans'):
            status = 'incomplete' if title == 'Garden supplies' else 'recovered'
            state.meetings._set(mid, {'capture_status': status})
            state.meetings.replace_segments(mid, [
                dict(track_id='', speaker='Jo', start_ms=0, end_ms=2500, text='Order twelve planters.'),
                dict(track_id='', speaker='Kim', start_ms=3000, end_ms=6000, text='Maybe sixteen planters?'),
                dict(track_id='', speaker='Jo', start_ms=7000, end_ms=9000, text='The bench costs $80.'),
            ])
            state.meetings.save_notes(mid, '## Garden\n- The bench costs $90. [0:07]', 'agent')
        elif title == 'Winter planting':
            state.db.execute("INSERT INTO note_jobs(meeting_id,state,since,resumed) VALUES (?,'writing',?,1)", (mid, iso()))
    server = uvicorn.Server(uvicorn.Config(create_app(state=state), log_level='warning'))
    server.run(sockets=[sock])


@pytest.fixture
def process(tmp_path):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        base = f'http://127.0.0.1:{sock.getsockname()[1]}'
        child = multiprocessing.get_context('spawn').Process(target=serve, args=(tmp_path, sock))
        child.start()
        try:
            def up():
                assert child.is_alive()
                try:
                    return httpx.get(base, trust_env=False).is_success
                except httpx.ConnectError:
                    return False
            assert wait_for(up, 15)
            yield base
        finally:
            child.terminate()
            child.join(10)
            if child.is_alive():
                child.kill()
                child.join()


DEVICES = """
window.clicks = []
addEventListener('click', e => {
  if (e.isTrusted) clicks.push(e.target.closest('button,a')?.textContent)
}, true)
Object.defineProperty(navigator, 'userAgentData', {value: {platform:'Windows'}})
async function audio(shared) {
  const ctx = new AudioContext()
  const out = ctx.createMediaStreamDestination()
  const source = ctx.createBufferSource()
  source.buffer = await ctx.decodeAudioData(await (await fetch('/clip.wav')).arrayBuffer())
  source.loop = true
  if (!shared || !window.quiet) source.connect(out)
  source.start()
  await ctx.resume()
  return out.stream
}
navigator.mediaDevices.getDisplayMedia = async options => {
  window.picked = options.video.displaySurface
  if (window.noShare) return new MediaStream()
  return audio(true)
}
navigator.mediaDevices.getUserMedia = async () => {
  if (window.deny) throw new DOMException('Mic denied', 'NotAllowedError')
  return audio(false)
}
"""


def shot(page, name):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    if page.viewport_size['width'] == 390 and page.locator('.mpage').count():
        assert page.evaluate('''() => {
          const rect = sel => document.querySelector(sel).getBoundingClientRect()
          return rect('.mpage').bottom <= rect('.bottomnav').top
        }''')
    if root := os.getenv('QUILL_WALK_SHOTS'):
        page.screenshot(path=Path(root) / f"{page.viewport_size['width']}-{name}.png", animations='disabled')


@requires_parakeet
@pytest.mark.parametrize('width', [1280, 390])
def test_record_to_review(process, width):
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chromium_path(), args=['--autoplay-policy=no-user-gesture-required'])
        page = browser.new_page(viewport={'width': width, 'height': 844}, service_workers='block')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        assert page.request.post(process + '/api/v1/auth/login', data={'password': ADMIN}).ok
        page.route(process + '/clip.wav', lambda r: r.fulfill(path=TEST_WAV, content_type='audio/wav'))
        page.add_init_script(DEVICES)
        page.goto(process + '/#/')
        text = page.get_by_text
        text('2 drafts to review').wait_for()
        text('Share system audio').wait_for()
        drafts = page.locator('[aria-label="Drafts to review"] .mtitle')
        assert drafts.all_text_contents() == ['Greenhouse plans', 'Garden supplies']
        shot(page, 'home')
        page.evaluate('''new MutationObserver(() => {
          if (document.body.innerText.includes('No notes yet')) window.empty = true
        }).observe(document.body, {subtree:true, childList:true})''')
        record = text('Record a call', exact=True)
        record.click()
        bar = page.locator('.rec-bar')
        bar.get_by_text('Recording', exact=True).wait_for()
        assert page.evaluate('picked') == 'monitor'
        assert bar.locator('.meter').count() == 2
        assert page.evaluate('clicks') == ['Record a call']
        assert wait_for(lambda: page.evaluate('__quillRecorder.elapsedMs() > 3000'), 10)
        shot(page, 'recording')
        stop = text('Stop recording', exact=True)
        stop.click()
        page.wait_for_url('**/#/meeting/*')
        text('Waiting for the transcript and speaker names.').wait_for()
        shot(page, 'waiting')
        picker = page.get_by_label('Notes template')
        picker.focus()
        text('Writing notes, part 1 of 1', exact=True).wait_for()
        assert picker.evaluate('el => el === document.activeElement')
        for name in ['Share', 'Follow-up', 'Send']:
            assert page.get_by_role('button', name=name, exact=True).is_visible()
        shot(page, 'writing')
        save = text('Save reviewed notes', exact=True)
        save.wait_for()
        assert page.evaluate('clicks') == ['Record a call', 'Stop recording']
        assert not page.evaluate('window.empty')
        assert page.get_by_label('Suggested title').input_value() == 'Harbor garden planning'
        shot(page, 'review')
        save.click()
        text('Published notes').first.wait_for()
        assert page.evaluate('clicks') == ['Record a call', 'Stop recording', 'Save reviewed notes']
        print(width, page.evaluate('clicks'), '1 to start, 0 to draft, 3 to publish')
        path = '/api/v1/meetings/' + page.url.rsplit('/', 1)[1]
        meeting = page.request.get(process + path + '?include=notes').json()
        assert meeting['title'] == 'Harbor garden planning' and 'garden plan' in meeting['ai_notes_md']
        shot(page, 'published')
        page.evaluate("location.hash = '#/'")
        drafts.first.click()
        page.locator('.draft-review').wait_for()
        assert page.get_by_label('Meeting title').input_value() == 'Greenhouse plans'
        text('Recovered recording').first.wait_for()
        shot(page, 'recovered')
        text('Next to check', exact=True).click()
        text('Check this line').wait_for()
        shot(page, 'check')
        page.locator('.review-missing').click()
        cards = page.get_by_role('article')
        pair = cards.filter(has_text='twelve').filter(has_text='sixteen')
        assert pair.get_by_text('Add', exact=True).count() == 1
        assert cards.filter(has_text='$80').get_by_text('Add', exact=True).count() == 1
        assert cards.count() == 2
        shot(page, 'alternatives')
        page.evaluate("location.hash = '#/'")
        drafts.last.click()
        page.locator('.draft-review').get_by_text('Incomplete recording').first.wait_for()
        shot(page, 'incomplete')
        check_retry_paths(page, process)
        check_capture(page)
        assert not errors
        browser.close()


def check_retry_paths(page, process):
    def open_call(title):
        rows = page.request.get(process + '/api/v1/meetings', params={'q': title}).json()['meetings']
        page.goto(process + '/#/meeting/' + rows[0]['id'])
        assert wait_for(lambda: page.get_by_label('Meeting title').input_value() == title, 5)

    text = page.get_by_text
    retry = text('Try again', exact=True)
    generate = text('Generate notes', exact=True)
    open_call('Winter planting')
    text('Writing notes was interrupted. Try again.').wait_for()
    shot(page, 'interrupted')
    retry.click()
    text('The notes model did not answer. Try again.').wait_for()
    assert not page.evaluate('window.empty')
    shot(page, 'failed')
    retry.click()
    page.locator('.draft-review').wait_for()
    open_call('Test clip')
    generate.click()
    text('This call was too short for notes. The transcript is saved.').wait_for()
    shot(page, 'short')
    open_call('Long meeting')
    template = page.get_by_label('Notes template')
    chosen = template.select_option(index=1)
    generate.click()
    text(re.compile(r'Writing notes, part 3 of \d+, about')).wait_for()
    assert template.input_value() == chosen[0]
    print(page.locator('.notes-body').inner_text()[:75])
    shot(page, 'progress')


def check_capture(page):
    text = page.get_by_text
    retry = text('Try again', exact=True)
    page.evaluate("location.hash = '#/'; window.noShare = true")
    text('More ways to record').wait_for()
    text('Record a call', exact=True).click()
    text('No sound was shared.').wait_for()
    shot(page, 'no-share')
    page.evaluate('window.noShare = false; window.deny = true')
    retry.click()
    text('Allow access to your microphone.').wait_for()
    shot(page, 'denied')
    page.evaluate('window.deny = false; window.quiet = true')
    retry.click()
    bar = page.locator('.rec-bar')
    bar.get_by_text('Waiting for call sound').wait_for()
    assert 'Recording' not in page.locator('.topbar').inner_text()
    shot(page, 'silent')
    mid = page.evaluate('window.quiet = false; __quillRecorder.meetingId')
    retry.click()
    bar.get_by_text('Recording', exact=True).wait_for()
    assert mid == page.evaluate('__quillRecorder.meetingId')
    page.get_by_label('Your notes').fill('Remember the seedlings')
    text('Pause', exact=True).click()
    bar.get_by_text('Paused').wait_for()
    shot(page, 'paused')
    text('Resume', exact=True).click()
    page.evaluate("location.hash = '#/meetings'")
    bar.wait_for(state='detached')
    pill = page.locator('.topbar .rec-pill')
    pill.filter(has_text='Recording').wait_for()
    shot(page, 'away')
    pill.click()
    assert page.get_by_label('Your notes').input_value() == 'Remember the seedlings'
    text('Stop recording', exact=True).click()
    page.wait_for_url('**/#/meeting/*')
    page.evaluate("location.hash = '#/'")
    text('More ways to record').click()
    page.get_by_role('radio', name='Microphone only').check()
    shot(page, 'options')
    text('Start recording', exact=True).click()
    bar.get_by_text('Recording', exact=True).wait_for()
    text('Stop recording', exact=True).click()
    page.wait_for_url('**/#/meeting/*')
    page.evaluate('window.noShare = true')
    text('Record a call', exact=True).click()
    bar.get_by_text('Recording', exact=True).wait_for()
    assert page.evaluate('__quillRecorder.mode') == 'mic'
    shot(page, 'mic')
    text('Stop recording', exact=True).click()
    page.wait_for_url('**/#/meeting/*')
    page.evaluate("localStorage.clear(); navigator.mediaDevices.getDisplayMedia = undefined; location.hash = '#/'")
    text('Allow the microphone. Only sound').wait_for()
    text('Record a call', exact=True).click()
    bar.get_by_text('Recording', exact=True).wait_for()
    assert bar.locator('.meter').count() == 1
    text('Stop recording', exact=True).click()
    page.wait_for_url('**/#/meeting/*')
