"""An edit changes only the private review, including on the way out of the page."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.errors import ApiError
from quill_server.features.ask.context import ContextBuilder

from .bot.botkit import chromium_path
from .conftest import ADMIN, use_key
from .test_draft_versions import replace_transcript
from .test_note_review import DRAFT, REVIEWED, WORDS, Effects, login, running


@pytest.fixture
def pending_review(tmp_path):
    effects = Effects()
    with running(tmp_path, effects) as (client, state):
        mid = state.meetings.create('Invite', 'api')['id']
        state.meetings.replace_segments(mid, [{'speaker': 'Jo', 'start_ms': 0, 'end_ms': 900, 'text': WORDS[0][-1]}])
        state.meetings.complete(mid, engine='fake', model='fixture')
        path = f'/api/v1/meetings/{mid}'
        login(client)
        assert client.put(path + '/notes', json={'markdown': 'Published'}).is_success
        effects.watch(state)
        assert client.post(path + '/notes/generate', json={}).is_success
        yield client, state, mid, path + '/notes/draft', effects


def test_edit_only_the_current_private_draft(pending_review):
    c, s, mid, path, effects = pending_review
    initial = c.get(path).json()['draft']
    snapshot = s.meetings.notes_snapshot(mid, initial['version'])
    body = {'version': initial['version'], 'markdown': REVIEWED + ' privateedit'}
    use_key(c)
    assert c.patch(path, json=body).status_code == 401
    login(c)
    assert c.patch(path, json={**body, 'markdown': ' \n'}).status_code == 400
    assert c.patch(path, json={**body, 'source': 'user'}).status_code == 422
    r = c.patch(path, json=body)
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    edit = r.json()
    assert edit['version'] != initial['version'] and edit['markdown'] == body['markdown']
    assert edit['status'] == 'draft' and edit['source'] == 'llm'
    assert c.patch(path, json=body).status_code == 409
    assert c.post(path + '/publish', json=body).status_code == 409
    assert c.delete(path, params={'version': body['version']}).status_code == 409
    with pytest.raises(ApiError) as late:
        s.meetings.store_draft(snapshot, 'Late replacement')
    assert late.value.code == 'notes_conflict'
    assert c.get(path).json()['draft'] == edit
    row = s.meetings.require(mid)
    assert (row['ai_notes_md'], row['ai_notes_source']) == ('Published', 'user')
    assert (s.meetings.session_path(row) / 'notes.md').read_text() == 'Published'
    assert c.get('/api/v1/actions').json()['actions'] == []
    assert c.get('/api/v1/meetings?q=privateedit').json()['meetings'] == []
    token = c.post(f'/api/v1/meetings/{mid}/shares', json={}).json()['token']
    share = c.get('/api/v1/public/shares/' + token)
    assert 'Published' in share.text and 'privateedit' not in share.text
    ctx = ContextBuilder(s)
    assert 'privateedit' not in ctx.meeting(mid, 'invite').text + ctx.library('invite').text
    with ZipFile(BytesIO(c.get('/api/v1/export').content)) as archive:
        assert all(b'privateedit' not in archive.read(name) for name in archive.namelist())
    replace_transcript(s, mid)
    body['version'] = edit['version']
    assert c.patch(path, json=body).status_code == 409
    assert c.post(path + '/publish', json=body).status_code == 409
    assert c.get(path).json()['draft'] == {**edit, 'stale': True}
    effects.silent()


@pytest.fixture
def review_page(pending_review):
    client, _, mid, _, _ = pending_review
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        page = browser.new_context(service_workers='block').new_page()
        page.set_default_timeout(5000)
        assert page.request.post(str(client.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
        page.goto(f'{client.base_url}/#/meetings/{mid}')
        page.get_by_role('button', name='Edit as text').click()
        editor = page.get_by_role('textbox', name='AI draft')
        expect(editor).to_have_value(DRAFT)
        yield page, editor
        browser.close()


def test_sidebar_click_inside_debounce_and_reload(review_page, pending_review):
    page, editor = review_page
    c, _, _, path, effects = pending_review
    editor.fill(REVIEWED)
    page.get_by_role('link', name='Meetings', exact=True).click()
    expect(editor).to_have_count(0)
    page.go_back()
    page.get_by_role('button', name='Edit as text').click()
    expect(editor).to_have_value(REVIEWED)
    editor.fill('Last correction')
    expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()
    page.reload()
    page.get_by_role('button', name='Edit as text').click()
    expect(editor).to_have_value('Last correction')
    editor.fill('   ')
    expect(page.get_by_text('Empty edit not saved. The last draft is kept.')).to_be_visible()
    expect(page.get_by_role('button', name='Save reviewed notes')).to_be_disabled()
    assert c.get(path).json()['draft']['markdown'] == 'Last correction'
    effects.silent()


def test_reload_inside_debounce(review_page):
    page, editor = review_page
    editor.fill(REVIEWED)
    page.once('dialog', lambda dialog: dialog.accept())
    page.reload()
    page.get_by_role('button', name='Edit as text').click()
    expect(editor).to_have_value(REVIEWED)


def test_publish_in_same_tick_as_edit(review_page, pending_review):
    page, editor = review_page
    _, s, mid, _, effects = pending_review
    editor.evaluate('''(el, text) => {
        el.value = text
        el.dispatchEvent(new Event('input'))
        el.closest('section').querySelector('button.primary').click()
    }''', REVIEWED)
    expect(editor).to_have_count(0)
    assert s.meetings.require(mid)['ai_notes_md'] == REVIEWED
    assert len(effects.events) == 1


def test_pagehide_flushes_pending_edit(review_page):
    page, editor = review_page
    assert editor.evaluate('''(el, text) => {
        let sent = false
        const request = window.fetch
        window.fetch = (url, init) => {
            if (String(url).endsWith('/notes/draft') && init.method === 'PATCH') sent = init.keepalive
            return request(url, init)
        }
        el.value = text
        el.dispatchEvent(new Event('input'))
        window.dispatchEvent(new PageTransitionEvent('pagehide'))
        return sent
    }''', REVIEWED)
    expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()


@pytest.mark.parametrize('failure', ['offline', '500', 'signed out'])
def test_failed_save_keeps_editor_and_allows_retry(review_page, pending_review, failure):
    page, editor = review_page
    c, _, _, path, effects = pending_review
    if failure == 'signed out':
        page.context.clear_cookies()
    elif failure == 'offline':
        page.context.set_offline(True)
    else:
        page.route('**/notes/draft', lambda route: route.fulfill(status=500))
    editor.fill(REVIEWED)
    page.get_by_role('link', name='Meetings', exact=True).click()
    expect(page.get_by_role('alert')).to_contain_text('Your edits are not saved')
    expect(editor).to_have_value(REVIEWED)
    assert c.get(path).json()['draft']['markdown'] == DRAFT
    page.context.set_offline(False)
    page.unroute('**/notes/draft')
    if failure == 'signed out':
        assert page.request.post(str(c.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
    retry = page.get_by_role('button', name='Retry draft save')
    if failure != 'offline':
        retry.click()
    expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()
    expect(retry).to_have_count(0)
    assert c.get(path).json()['draft']['markdown'] == REVIEWED
    effects.silent()


def test_two_tabs_and_stale_review(review_page, pending_review):
    page, editor = review_page
    c, s, mid, path, effects = pending_review
    other = page.context.new_page()
    other.goto(page.url)
    other.get_by_role('button', name='Edit as text').click()
    second = other.get_by_role('textbox', name='AI draft')
    expect(second).to_have_value(DRAFT)
    editor.fill(REVIEWED)
    expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()
    second.fill('Different correction')
    expect(other.get_by_role('alert')).to_contain_text('Your edits are not saved. Copy them somewhere private')
    other.get_by_role('button', name='Select my edits').click()
    assert second.evaluate('el => el.value.slice(el.selectionStart, el.selectionEnd)') == 'Different correction'
    assert c.get(path).json()['draft']['markdown'] == REVIEWED
    replace_transcript(s, mid)
    page.reload()
    page.get_by_role('button', name='Edit as text').click()
    expect(editor).to_have_value(REVIEWED)
    expect(editor).not_to_be_editable()
    editor.select_text()
    assert editor.evaluate('el => el.selectionEnd') == len(REVIEWED)
    expect(page.get_by_role('button', name='Save reviewed notes')).to_be_disabled()
    effects.silent()


@pytest.mark.parametrize('label', ['Save reviewed notes', 'Replace draft', 'Discard draft'])
def test_action_waits_for_running_save(review_page, pending_review, label):
    page, editor = review_page
    c, s, mid, path, effects = pending_review
    held = []
    page.route('**/notes/draft', lambda r: held.append(r) if r.request.method == 'PATCH' else r.continue_())
    with page.expect_request(lambda r: r.method == 'PATCH' and r.url.endswith(path)):
        editor.fill('Earlier edit')
    editor.fill(REVIEWED)
    page.get_by_role('button', name=label).click()
    if label != 'Save reviewed notes':
        page.get_by_role('dialog').get_by_role('button', name=label).click()
    expect(editor).not_to_be_editable()
    assert c.get(path).json()['draft']['markdown'] == DRAFT
    effects.silent()
    with page.expect_response(lambda r: '/notes/' in r.url and r.request.method in ('POST', 'DELETE')) as result:
        held[0].continue_()
    assert result.value.ok
    assert len(held) == 1
    if label == 'Save reviewed notes':
        assert s.meetings.require(mid)['ai_notes_md'] == REVIEWED
        assert len(effects.events) == 1
    else:
        assert s.meetings.require(mid)['ai_notes_md'] == 'Published'
        draft = c.get(path).json()['draft']
        assert (draft['markdown'] if draft else None) == (DRAFT if label == 'Replace draft' else None)
        effects.silent()
