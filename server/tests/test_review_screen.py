"""Private review and recorder transitions in a browser against a local test server."""
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.util import iso
from .bot.botkit import chromium_path
from .conftest import ADMIN
from .test_note_review import Effects, running
from .test_rendered_review import btn, saved

TITLE = 'Marsh trail repairs'
TEXT = '- Replace the planks [0:00:04]'


@pytest.fixture(params=[1280, 390])
def ui(request, tmp_path):
    effects = Effects()
    with running(tmp_path, effects) as (c, state), sync_playwright() as pw:
        effects.watch(state, configure=False)
        browser = pw.chromium.launch(args=[*CHROMIUM_ARGS, '--use-fake-device-for-media-stream'],
                                     executable_path=chromium_path())
        page = browser.new_page(viewport={'width': request.param, 'height': 844}, service_workers='block',
                                timezone_id='UTC', reduced_motion='reduce', permissions=['microphone'])
        page.set_default_timeout(6000)
        page.on('pageerror', lambda err: pytest.fail(err.name))
        assert page.request.post(str(c.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
        yield page, c, state, effects
        browser.close()


def shot(page, name, target):
    page.evaluate('document.fonts.ready')
    expect(target).to_be_in_viewport(ratio=1)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    if root := os.getenv('QUILL_REVIEW_SHOTS'):
        width = page.viewport_size['width']
        page.screenshot(path=Path(root) / f'{width}-{name}.png', animations='disabled')
        print(width, name, target.bounding_box(), target.evaluate('e => e.value || e.innerText'))


def seed(state, hour=9, name='', draft=True):
    mid = state.meetings.create(name, 'import', started_at=f'2026-06-05T{hour:02}:15:00Z')['id']
    state.meetings.replace_segments(mid, [dict(speaker='Lark', text='Replace the planks and clear the reeds.',
                                               start_ms=4000, end_ms=8000)])
    state.meetings.complete(mid, engine='fake', model='fixture')
    if draft:
        state.meetings.save_notes(mid, TEXT, 'agent', title=TITLE)
    return mid


def test_session_titles_and_calendar(ui):
    page, c, state, effects = ui
    mid = seed(state)
    seed(state, 10)
    named = seed(state, 11, 'Bridge inspection')
    base = str(c.base_url)
    path = '/api/v1/meetings'
    assert c.get(path + '/drafts').status_code == 401
    assert page.request.get(base + path + '/drafts').headers['cache-control'] == 'no-store'
    page.goto(base + '/#/')
    drafts = page.get_by_role('region', name='Drafts to review')
    expect(drafts.get_by_text(TITLE, exact=True)).to_have_count(2)
    expect(drafts).to_contain_text('Bridge inspection')
    expect(drafts).to_contain_text('9:15')
    expect(drafts).to_contain_text('10:15')
    expect(page.get_by_role('region', name='Recent meetings').get_by_text(TITLE)).to_have_count(2)
    expect(page.get_by_role('heading', name='Upcoming')).to_be_hidden()
    shot(page, 'home', drafts)
    drafts.locator(f'a[href="#/meeting/{mid}"]').click()
    expect(page.get_by_role('heading', name=TITLE, exact=True)).to_be_in_viewport()
    expect(page.locator('.mpage')).to_contain_text('9:15')
    page.get_by_label('Suggested title').fill(TITLE + ' revised')
    saved(page)
    expect(page.get_by_role('heading', name=TITLE + ' revised', exact=True)).to_be_visible()
    assert TITLE not in page.title() + page.url + page.evaluate('JSON.stringify([localStorage,sessionStorage])')
    for url in (path, f'{path}/{mid}?include=notes', f'{path}/{mid}/notes/draft'):
        response = c.get(url)
        assert response.is_success and TITLE not in response.text
    effects.silent()
    page.goto(f'{base}/#/meeting/{named}')
    expect(page.get_by_label('Meeting title')).to_have_value('Bridge inspection')
    expect(page.get_by_label('Suggested title')).not_to_be_editable()
    expect(page.get_by_role('heading', name=TITLE)).to_have_count(0)
    page.route('**/api/v1/bot', lambda r: r.fulfill(json={'enabled': True, 'bots': []}))
    page.goto(base + '/#/')
    up = page.get_by_role('heading', name='Upcoming')
    expect(up).to_be_visible()
    assert up.bounding_box()['y'] > btn(page, 'Record a call').bounding_box()['y']


def test_split_and_reconnect_once(ui):
    page, c, state, _ = ui
    mid = seed(state)
    page.goto(f'{c.base_url}/#/meeting/{mid}')
    saved(page)
    btn(page, 'Edit').click()
    edit = page.get_by_label('Edit line 1')
    edit.press('End')
    edit.press('Shift+Enter')
    edit.press_sequentially('Clear the reeds')
    expect(edit).to_have_value('Replace the planks\nClear the reeds')
    shot(page, 'editor', edit)
    btn(page, 'Add a line below').click()
    expect(edit).to_have_value('Replace the planks\nClear the reeds\n')
    edit.press('Backspace')
    saved(page)
    page.context.set_offline(True)
    edit.fill('Replace loose planks\nClear the reeds')
    edit.press('Enter')
    expect(edit).to_have_count(0)
    expect(page.get_by_text('Your edits are not saved.', exact=False)).to_be_visible()
    page.locator('.draft-review .primary').click()
    expect(page.get_by_text('Cannot reach', exact=False)).to_be_visible()
    writes = []
    page.on('request', lambda r: writes.append(r.url) if r.method == 'PATCH' else None)
    page.context.set_offline(False)
    saved(page)
    page.evaluate('window.dispatchEvent(new Event("online"))')
    expect(page.locator('body')).not_to_contain_text('Your edits are not saved')
    expect(page.locator('body')).not_to_contain_text('Cannot reach')
    shot(page, 'online', page.get_by_text('Draft saved · not published'))
    assert writes == [f'{c.base_url}/api/v1/meetings/{mid}/notes/draft']
    updated = '- Replace loose planks [0:00:04]\n- Clear the reeds [0:00:04]'
    current = state.meetings.note_draft(mid)
    assert current['markdown'] == updated
    assert not state.meetings.require(mid)['ai_notes_md']
    page.context.set_offline(True)
    btn(page, 'Edit').first.click()
    edit.fill('Keep this change')
    btn(page, 'Save line').click()
    expect(btn(page, 'Retry draft save')).to_be_visible()
    state.meetings.edit_draft(mid, current['version'], 'Other edit')
    page.context.set_offline(False)
    expect(page.get_by_text('Then check the latest draft.', exact=False)).to_be_visible()
    expect(page.locator('.review-lines')).to_contain_text('Keep this change')
    assert state.meetings.note_draft(mid)['markdown'] == 'Other edit'


def test_status_without_controls(ui):
    page, c, state, _ = ui
    mid = seed(state, name='Footbridge survey', draft=False)
    state.db.execute("INSERT INTO note_jobs(meeting_id,state,since) VALUES (?,'waiting',?)", (mid, iso()))
    page.goto(f'{c.base_url}/#/meeting/{mid}')
    panel = page.get_by_role('region', name='Notes', exact=True)
    status = panel.get_by_role('status')
    for job, part, parts, message in [('waiting', None, None, 'Waiting for the transcript and speaker names.'),
                                      ('writing', 1, 1, 'Writing notes'),
                                      ('writing', 2, 6, 'Writing notes, part 2 of 6'),
                                      ('too_short', None, None, 'This call was too short for notes. The transcript is saved.')]:
        state.db.execute('UPDATE note_jobs SET state=?,part=?,parts=? WHERE meeting_id=?', (job, part, parts, mid))
        expect(status).to_have_text(message)
        expect(panel.locator('button, select')).to_have_count(0)
        if parts == 6 or job == 'too_short':
            shot(page, job, status)


def test_recorder_controls_permission_and_reconnection(ui):
    page, c, *_ = ui
    page.goto(f'{c.base_url}/#/new/recorder')
    tabs = page.get_by_role('tablist', name='Ways to start a meeting')
    expect(tabs.get_by_role('tab')).to_have_text(['Record here', 'Join a meeting for me', 'Upload a file'])
    room = btn(page, 'New meeting room')
    expect(room).to_be_visible()
    page.locator('input[value="mic"]').check()
    page.evaluate('''() => {
      const devices = navigator.mediaDevices, get = devices.getUserMedia.bind(devices)
      devices.getUserMedia = async () => { devices.getUserMedia = get; throw new DOMException('Denied','NotAllowedError') }
    }''')
    btn(page, 'Start recording').click()
    expect(page.get_by_text('address bar', exact=False)).to_be_visible()
    btn(page, 'Try again').click()
    expect(page.get_by_role('heading', name='Recording', exact=True)).to_be_visible()
    expect(tabs).to_be_hidden()
    expect(room).to_be_hidden()
    page.wait_for_function('__quillRecorder.conn === "open"')
    stop = btn(page, 'Stop recording')
    shot(page, 'recording', stop)
    page.evaluate('__quillRecorder._dropSocket()')
    expect(page).to_have_title(re.compile('Reconnecting'))
    expect(page.locator('body')).not_to_contain_text('per track')
    expect(page).not_to_have_title(re.compile('Reconnecting'))
    stop.click()
    page.wait_for_url('**/#/meeting/*')
