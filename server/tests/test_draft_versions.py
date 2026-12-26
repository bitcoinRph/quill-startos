"""A review follows the draft; an in-flight model call also follows its inputs."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.db import MIGRATIONS
from quill_server.errors import ApiError

from .bot.botkit import chromium_path
from .conftest import ADMIN, seed_meeting, state_of, use_key
from .llm_fake import LLM, FakeLlm
from .test_note_review import DRAFT, REVIEWED, WORDS, Effects, login, running


@pytest.fixture
def pending(make_client):
    fake = FakeLlm(DRAFT)
    client = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(client, WORDS)
    path = f'/api/v1/meetings/{mid}'
    login(client)
    result = client.post(path + '/notes/generate', json={})
    assert result.status_code == 200
    return client, mid, path, result.json(), fake


def test_key_cannot_replace_a_draft_even_with_its_version(pending):
    client, _, path, draft, fake = pending
    fake.reply = 'Replacement by API key'
    use_key(client)
    response = client.post(path + '/notes/generate', json={'version': draft['version']})
    assert response.status_code == 401 and response.json()['error']['code'] == 'session_required'
    assert len(fake.requests) == 1
    login(client)
    assert client.get(path + '/notes/draft').json()['draft'] == draft


def test_direct_llm_save_is_only_a_draft(make_client):
    effects = Effects()
    client = make_client(webhook_client=effects.client)
    state = state_of(client)
    mid = seed_meeting(client, WORDS)
    state.meetings.save_notes(mid, 'Original', 'user')
    client.portal.call(state.hooks.drain)
    effects.watch(state)
    state.meetings.save_notes(mid, DRAFT, 'llm')
    client.portal.call(state.hooks.drain)
    effects.silent()
    row = state.meetings.require(mid)
    assert (row['ai_notes_md'], row['ai_notes_source']) == ('Original', 'user')
    assert (state.meetings.session_path(row) / 'notes.md').read_text() == 'Original'
    draft = state.meetings.note_draft(mid)
    assert draft is not None and draft['markdown'] == DRAFT
    assert client.get('/api/v1/actions').json()['actions'] == []


@pytest.mark.parametrize('patch', [{'user_notes_md': 'Check owner'}, {'speakers': {'Jo': 'Joseph'}}, {'title': 'Invite'}])
def test_finished_review_survives_normal_page_work(pending, patch):
    client, mid, path, draft, _ = pending
    login(client)
    assert client.patch(path, json=patch).is_success
    review = {'version': draft['version'], 'markdown': REVIEWED}
    assert client.get(path + '/notes/draft').json()['draft'] == draft
    assert client.post(path + '/notes/draft/publish', json=review).status_code == 200
    assert state_of(client).meetings.require(mid)['ai_notes_md'] == REVIEWED


@pytest.mark.parametrize('change', ['personal', 'speaker', 'transcript', 'published'])
def test_running_generation_still_loses_to_input_changes(pending, change):
    client, mid, _, draft, _ = pending
    state = state_of(client)
    snapshot = state.meetings.notes_snapshot(mid, draft['version'])
    if change == 'personal':
        state.meetings.update(mid, user_notes_md='Correction')
    elif change == 'speaker':
        state.meetings.rename_speakers(mid, {'Jo': 'Joseph'})
    elif change == 'transcript':
        replace_transcript(state, mid)
    else:
        state.meetings.publish_draft(mid, draft['version'], REVIEWED)
    with pytest.raises(ApiError) as err:
        state.meetings.store_draft(snapshot, 'Late replacement')
    assert (err.value.status, err.value.code) == (409, 'notes_conflict')
    current = state.meetings.note_draft(mid)
    if change == 'published':
        assert current is None
    else:
        assert current is not None and current['markdown'] == DRAFT


def replace_transcript(state, mid):
    state.meetings.replace_segments(mid, [{'speaker': 'Jo', 'start_ms': 0, 'end_ms': 900, 'text': 'Do not send it. ' * 13}])


@pytest.mark.parametrize('change', ['transcript', 'publication'])
def test_stale_review_cannot_be_revived_by_reloading(pending, change):
    client, mid, path, draft, fake = pending
    login(client)
    state = state_of(client)
    assert state.db.scalar('PRAGMA user_version') == len(MIGRATIONS) == 2
    if change == 'transcript':
        replace_transcript(state, mid)
    else:
        # Public PUT is already blocked by a pending draft. Simulate a second writer.
        state.db.execute("UPDATE meetings SET ai_notes_md='New publication', ai_notes_source='user' WHERE id=?", (mid,))
    latest = client.get(path + '/notes/draft').json()['draft']
    review = {'version': latest['version'], 'markdown': REVIEWED}
    r = client.post(path + '/notes/draft/publish', json=review)
    assert r.status_code == 409 and r.json()['error']['code'] == 'notes_conflict'
    assert latest['version'] == draft['version'] and latest['stale'] is True
    assert state.meetings.require(mid)['ai_notes_md'] == ('New publication' if change == 'publication' else '')
    assert client.get('/api/v1/actions').json()['actions'] == []
    if change == 'publication':
        assert client.delete(path + '/notes/draft', params={'version': latest['version']}).status_code == 204
    else:
        fake.reply = 'Do not send it.'
        replacement = client.post(path + '/notes/generate', json={'version': latest['version']}).json()
        assert replacement['version'] != latest['version'] and not replacement['stale']
        assert client.post(path + '/notes/draft/publish', json=review).status_code == 409
        assert client.post(path + '/notes/draft/publish', json={
            'version': replacement['version'], 'markdown': replacement['markdown'],
        }).status_code == 200


@pytest.mark.parametrize('conflict', [False, True])
def test_phone_review_keeps_edits(tmp_path, conflict):
    effects = Effects()
    with running(tmp_path, effects) as (client, state), sync_playwright() as pw:
        effects.watch(state)
        mid = state.meetings.create('Invite', 'api')['id']
        path = f'/api/v1/meetings/{mid}'
        state.meetings.replace_segments(mid, [{'speaker': 'Jo', 'start_ms': 0, 'end_ms': 900, 'text': WORDS[0][-1]}])
        state.meetings.complete(mid, engine='fake', model='fixture')
        assert client.post(path + '/notes/generate', json={}).is_success
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        page = browser.new_page(viewport={'width': 375, 'height': 760}, service_workers='block')
        page.set_default_timeout(6000)
        assert page.request.post(str(client.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
        page.goto(f'{client.base_url}/#/meetings/{mid}')
        page.get_by_role('button', name='Edit as text').click()
        editor = page.get_by_role('textbox', name='AI draft')
        editor.fill(REVIEWED)
        if conflict:
            replace_transcript(state, mid)
        else:
            page.get_by_role('tab', name='My notes').click()
            page.get_by_role('textbox', name='Your notes').fill('Check the invite')
            expect(page.get_by_text('Saved', exact=True)).to_be_visible()
            page.get_by_role('tab', name='Speakers').click()
            name = page.get_by_role('textbox', name='Name for Jo', exact=True)
            name.fill('Joseph')
            name.blur()
            expect(page.get_by_role('textbox', name='Name for Joseph')).to_be_visible()
            page.get_by_role('tab', name='Notes', exact=True).click()
            expect(editor).to_have_value(REVIEWED)
        save = page.get_by_role('button', name='Save reviewed notes')
        with page.expect_response(lambda r: r.url.endswith('/notes/draft/publish')) as response:
            save.click()
        if conflict:
            assert response.value.status == 409
            expect(editor).to_have_value(REVIEWED)
            alert = page.get_by_role('alert')
            expect(alert).to_contain_text('Your edits are not saved')
            expect(alert).to_contain_text('before you reload')
            alert.get_by_role('button', name='Select my edits').click()
            assert editor.evaluate('el => el.value.slice(el.selectionStart, el.selectionEnd)') == REVIEWED
            dialogs = []

            def confirm_reload(dialog):
                dialogs.append(dialog.type)
                dialog.accept()

            page.once('dialog', confirm_reload)
            page.reload()
            assert dialogs == ['beforeunload']
            expect(page.get_by_text('This draft is out of date.', exact=False)).to_be_visible()
            expect(save).to_be_disabled()
            effects.silent()
        else:
            assert response.value.status == 200
            expect(editor).to_have_count(0)
            row = state.meetings.require(mid)
            assert (row['user_notes_md'], row['ai_notes_md']) == ('Check the invite', REVIEWED)
            assert state.meetings.segments(mid, with_words=False)[0]['speaker'] == 'Joseph'
            assert len(effects.events) == 1
        browser.close()
