import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.mcp_server import QuillTools
from .bot.botkit import chromium_path
from .conftest import ADMIN, API_KEY, seed_meeting, state_of
from .llm_fake import FakeLlm, LLM
from .test_note_review import DRAFT, Effects, WORDS, login, running
from .test_qa_import_paths import TRANSCRIPT, meta_naming


@pytest.mark.parametrize('claim', [None, 'agent', 'user', 'llm'])
def test_key_writes_only_a_private_agent_draft(make_client, claim):
    effects = Effects()
    c = make_client(webhook_client=effects.client, notes_client=FakeLlm().client(), **LLM)
    s = state_of(c)
    effects.watch(s)
    mid = seed_meeting(c, WORDS, None)
    p = f'/api/v1/meetings/{mid}'
    path = p + '/notes'
    share = c.post(p + '/shares', json={}).json()['token']
    data = {'markdown': DRAFT, 'title': 'titlecanary'}
    if claim:
        data['source'] = claim
    result = c.put(path, json=data)
    assert result.is_success and 'review in Quill' in result.text
    draft = s.meetings.note_draft(mid)
    assert draft and draft['source'] == 'agent' and draft['title'] == 'titlecanary'
    assert 'review in Quill' in c.get(path + '/draft').text
    tools = QuillTools(s)
    for value in [result.text, c.get(path + '/draft').text, tools.get_meeting(mid), tools.list_meetings(),
                  c.get('/api/v1/meetings').text, c.get('/v1/notes/' + mid).text,
                  c.get('/api/v1/public/shares/' + share).text, c.get('/api/v1/actions').text]:
        assert 'unverifiedtask' not in value and 'titlecanary' not in value and draft['version'] not in value
    with ZipFile(BytesIO(c.get('/api/v1/export').content)) as archive:
        assert all('titlecanary' not in n and b'titlecanary' not in archive.read(n) for n in archive.namelist())
    body = {'version': draft['version'], 'markdown': 'overwrite'}
    assert c.put(path, json=data).status_code == 409
    assert c.post(path + '/generate').status_code == 409
    assert c.post(path + '/generate', json={'version': draft['version']}).status_code == 401
    assert c.patch(path + '/draft', json=body).status_code == 401
    assert c.delete(path + '/draft', params={'version': draft['version']}).status_code == 401
    assert c.post(path + '/draft/publish', json=body).status_code == 401
    assert c.patch(p, json={'title': 'overwrite'}).status_code == 401
    assert c.delete(p).status_code == 401
    c.portal.call(s.hooks.drain)
    effects.silent()
    login(c)
    mixed = {'Authorization': f'Bearer {API_KEY}'}
    assert c.get(path + '/draft', headers=mixed).json()['draft'] is None
    assert c.post(path + '/draft/publish', headers=mixed, json=body).status_code == 401
    assert c.get(path + '/draft').json()['draft'] == draft
    edited = c.patch(path + '/draft', json={**body, 'title': 'Edited'}).json()
    assert edited['source'] == 'agent' and edited['title'] == 'Edited'
    assert c.get(p).json()['title'] != 'Edited'
    reviewed = c.post(path + '/draft/publish', json={**body, 'version': edited['version']}).json()
    assert reviewed['title'] == 'Edited' and reviewed['ai_notes_source'] == 'agent'
    assert reviewed['ai_notes_md'] == 'overwrite'


def test_key_generation_is_a_receipt_even_with_warnings(make_client):
    fake = FakeLlm(lambda b: 'titlecanary' if FakeLlm.system_of(b).startswith('You title') else 'textcanary [9:59:59]')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, WORDS, None)
    path = f'/api/v1/meetings/{mid}/notes'
    for response in [c.post(path + '/generate'), c.get(path + '/draft')]:
        assert 'review in Quill' in response.text
        for marker in ['canary', '9:59:59', 'warnings', 'version', 'digest']:
            assert marker not in response.text
    login(c)
    draft = c.get(path + '/draft').json()['draft']
    assert draft['title'] == 'titlecanary' and draft['warnings']
    assert c.patch(f'/api/v1/meetings/{mid}', json={'title': 'My title'}).is_success
    saved = c.post(path + '/draft/publish', json={'version': draft['version'], 'markdown': 'ok', 'title': 'late'})
    assert saved.json()['title'] == 'My title'


def test_browser_review_edits_the_private_agent_title(tmp_path):
    with running(tmp_path, Effects()) as (c, s), sync_playwright() as pw:
        mid = s.meetings.create()['id']
        s.meetings.replace_segments(mid, [dict(speaker='Jo', start_ms=0, end_ms=50000, text=WORDS[0][-1])])
        s.meetings.complete(mid, engine='fake', model='fixture')
        QuillTools(s).save_notes(mid, DRAFT, 'Private suggestion')
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        page = browser.new_page(service_workers='block')
        assert page.request.post(str(c.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
        for tab in ('recorder', 'upload'):
            page.goto(f'{c.base_url}/#/new/{tab}')
            expect(page.locator('input[placeholder^="Meeting "]')).to_have_value('')
        page.goto(f'{c.base_url}/#/meetings/{mid}')
        expect(page.locator('.draft-review')).to_contain_text('agent')
        title = page.get_by_role('textbox', name='Suggested title')
        expect(title).to_have_value('Private suggestion')
        with page.expect_response(lambda r: r.request.method == 'PATCH' and r.url.endswith('/notes/draft')):
            title.fill('Checked name')
        assert s.meetings.require(mid)['title'].startswith('Meeting ')
        page.reload()
        expect(title).to_have_value('Checked name')
        page.get_by_role('button', name='Save reviewed notes').click()
        expect(title).to_have_count(0)
        assert s.meetings.require(mid)['title'] == 'Checked name'
        page.get_by_role('button', name='Follow-up').click()
        expect(page.get_by_text('AI draft. Check it before you send it.')).to_be_visible()
        browser.close()


def test_follow_up_checks_the_date_not_the_year(make_client):
    fake = FakeLlm('Subject: 2026-01-01\n\nTry 2026-01-02, not 2026-02-03 or 2031-02-30.')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, [('Jo', 0, 1000, '2026-01-02')], 'Review 2026-01-01')
    mail = c.post(f'/api/v1/meetings/{mid}/follow-up').json()
    assert '2026-01-01' in mail['subject'] and '2026-01-02' in mail['body_markdown']
    assert '02-03' not in str(mail) and '2031' not in str(mail) and '02-30' not in str(mail)


def test_typed_date_like_title_does_not_get_a_model_suggestion(make_client):
    fake = FakeLlm('Notes')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, WORDS, 'Meeting 2026-12-26 16:23')
    login(c)
    draft = c.post(f'/api/v1/meetings/{mid}/notes/generate').json()
    assert draft['source'] == 'llm' and draft['title'] == '' and len(fake.requests) == 1


def test_import_keeps_user_notes_separate_and_never_trusts_notes_md(client):
    s = state_of(client)
    files = [('file', ('meta.json', json.dumps(meta_naming('mic.wav')))),
             ('file', ('transcript.json', json.dumps(TRANSCRIPT))),
             ('file', ('folder/notes.md', 'agentcanary'))]
    url = '/api/v1/imports/quill'
    result = client.post(url, data={'title': 'suggestion'}, files=files)
    assert result.status_code == 201 and 'suggestion' not in result.text
    mid = result.json()['id']
    row = s.meetings.require(mid)
    draft = s.meetings.note_draft(mid)
    assert draft and draft['title'] == 'suggestion' and draft['source'] == 'agent' and not draft['stale']
    assert draft['markdown'] == 'agentcanary' and not row['ai_notes_md']
    assert not (s.meetings.session_path(row) / 'notes.md').exists()
    with ZipFile(BytesIO(client.get('/api/v1/export').content)) as archive:
        assert all(b'agentcanary' not in archive.read(n) for n in archive.namelist())

    files.append(('file', ('folder\\user-notes.md', 'My own note')))
    assert client.post(url, files=files).status_code == 401
    assert len(client.get('/api/v1/meetings').json()['meetings']) == 1
    login(client)
    mid = client.post(url, data={'title': 'Typed'}, files=files).json()['id']
    row = s.meetings.require(mid)
    assert row['title'] == 'Typed' and not row['ai_notes_md'] and row['user_notes_md'] == 'My own note'
    draft = s.meetings.note_draft(mid)
    assert draft and draft['markdown'] == 'agentcanary' and draft['source'] == 'agent'
    assert client.post(url, files=files + [files[-1]]).status_code == 400
