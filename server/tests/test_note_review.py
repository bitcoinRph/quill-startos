"""Only a signed-in review of the current AI draft can trigger publication."""
from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
import uvicorn

from quill_server.app import create_app
from quill_server.db import MIGRATIONS
from quill_server.features.ask.context import ContextBuilder
from quill_server.state import AppState

from .conftest import ADMIN, API_KEY, FakeEngine, make_config, seed_meeting, state_of, use_key, wait_for
from .llm_fake import LLM, FakeLlm

DRAFT = '## Action items\n- [ ] **Pat**: unverifiedtask [0:00:00]'
REVIEWED = '## Action items\n- [ ] **Jo**: Send the invite [0:00:00]'
WORDS = [('Jo', 0, 900, 'I will send the invite. ' * 10)]


class Effects:
    def __init__(self):
        self.events = []
        self.sent = []

    def client(self):
        def capture(req):
            self.sent.append((req.url.path, json.loads(req.content)))
            return httpx.Response(200, text='ok')

        return httpx.AsyncClient(transport=httpx.MockTransport(capture))

    def watch(self, state, *, configure=True):
        state.hooks.on('notes.ready', lambda mid, **kw: self.events.append((mid, kw)))
        dest = state.features['destinations']
        dest.client_factory = self.client
        if configure:
            dest.create('slack', 'Fake', {'url': 'https://fake.test/slack'}, True)
            state.webhooks.create('https://fake.test/native', ['notes.ready'])
            state.webhooks.create('https://fake.test/compat', ['note.generated', 'note.edited'], flavor='granola')

    def silent(self):
        assert self.events == []
        assert self.sent == []


def login(c):
    c.headers.pop('Authorization', None)
    assert c.post('/api/v1/auth/login', json={'password': ADMIN}).status_code == 200


@pytest.mark.parametrize('answer', [DRAFT, ''])
def test_automatic_notes_never_publish(make_client, answer):
    effects = Effects()
    fake = FakeLlm(answer)
    c = make_client(auto_notes=True, notes_client=fake.client(), webhook_client=effects.client, **LLM)
    s = state_of(c)
    effects.watch(s)
    mid = seed_meeting(c, WORDS)
    c.portal.call(s.meetings.drain_background)
    c.portal.call(s.hooks.drain)
    assert fake.requests
    effects.silent()
    assert not s.meetings.require(mid)['ai_notes_md']
    assert c.get('/api/v1/actions').json()['actions'] == []
    path = f'/api/v1/meetings/{mid}/notes/draft'
    login(c)
    draft = c.get(path).json()['draft']
    assert (draft['markdown'] if draft else '') == answer
    if draft:
        c.portal.call(s.notes.auto_generate, mid)
        assert len(fake.requests) == 1 and c.get(path).json()['draft'] == draft


def test_review_guard_replacement_discard_and_write_failure(make_client, monkeypatch):
    fake = FakeLlm('replacement')
    effects = Effects()
    c = make_client(notes_client=fake.client(), webhook_client=effects.client, **LLM)
    s = state_of(c)
    mid = seed_meeting(c, WORDS)
    path = f'/api/v1/meetings/{mid}/notes'
    login(c)
    assert c.put(path, json={'markdown': 'Original'}).json()['ai_notes_source'] == 'user'
    c.portal.call(s.hooks.drain)
    effects.watch(s)
    assert c.put(path, json={'markdown': DRAFT, 'source': 'llm'}).is_success
    effects.silent()
    draft = path + '/draft'
    publish = draft + '/publish'
    first = c.get(draft).json()['draft']
    review = {'version': first['version'], 'markdown': REVIEWED}
    use_key(c)
    assert c.post(publish, json=review).status_code == 401  # bearer alone is not a human session
    assert c.delete(draft, params={'version': first['version']}).status_code == 401
    login(c)
    for source in ['agent', 'user', 'llm']:
        assert c.put(path, json={'markdown': DRAFT, 'source': source}).status_code == 409
    assert c.post(publish, json={**review, 'markdown': ' \n '}).status_code == 400
    assert c.post(publish, json={**review, 'source': 'user'}).status_code == 422
    assert c.post(path + '/generate', json={}).status_code == 409
    replace = {'version': first['version']}
    fake.status = 500
    assert c.post(path + '/generate', json=replace).status_code == 502
    assert c.get(draft).json()['draft'] == first
    fake.status = 200
    second = c.post(path + '/generate', json=replace).json()
    assert second['markdown'] == 'replacement' and second['version'] != first['version']
    assert c.post(publish, json=review).status_code == 409
    assert c.delete(draft, params=replace).status_code == 409
    with monkeypatch.context() as mp:
        def full(*args):
            raise OSError('private storage detail')

        mp.setattr('quill_server.meetings.atomic_write', full)
        r = c.post(publish, json={**review, 'version': second['version']})
        assert r.status_code == 500 and 'private' not in r.text
    assert c.get(draft).json()['draft'] == second
    assert c.delete(draft, params={'version': second['version']}).status_code == 204
    assert c.get(draft).json()['draft'] is None
    assert c.post(publish, json={**review, 'version': second['version']}).status_code == 409
    assert s.meetings.require(mid)['ai_notes_md'] == 'Original'
    c.portal.call(s.hooks.drain)
    effects.silent()
    assert c.put(path, json={'markdown': 'Independent'}).json()['ai_notes_md'] == 'Independent'


@pytest.mark.parametrize('winner', ['human', 'generate', 'personal'])
def test_in_flight_generation_loses_to_newer_notes(make_client, winner):
    started, release = threading.Event(), threading.Event()

    async def slow(request):
        first = not started.is_set()
        if first:
            started.set()
            assert await asyncio.to_thread(release.wait, 10)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'late' if first else 'current'}}]})

    c = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)), **LLM)
    mid = seed_meeting(c, WORDS)
    path = f'/api/v1/meetings/{mid}'
    login(c)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(c.post, path + '/notes/generate', json={})
        try:
            assert started.wait(5)
            if winner == 'human':
                assert c.put(path + '/notes', json={'markdown': 'mine'}).is_success
            elif winner == 'personal':
                assert c.patch(path, json={'user_notes_md': 'personal'}).is_success
            else:
                # A second Generate now joins the first. Submit the competing model draft directly.
                assert c.put(path + '/notes', json={'source': 'llm', 'markdown': 'current'}).is_success
        finally:
            release.set()
        assert pending.result().status_code == 409
    draft = c.get(path + '/notes/draft').json()['draft']
    assert (draft['markdown'] if draft else '') == ('current' if winner == 'generate' else '')
    assert state_of(c).meetings.require(mid)['ai_notes_md'] == ('mine' if winner == 'human' else '')


@contextmanager
def running(root, effects):
    s = AppState.create(make_config(root, **LLM), engine=FakeEngine(), notes_client=FakeLlm(DRAFT).client(),
                        webhook_client=effects.client)
    server = uvicorn.Server(uvicorn.Config(create_app(state=s), host='127.0.0.1', port=0, log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        assert wait_for(lambda: server.started, 15)
        port = server.servers[0].sockets[0].getsockname()[1]
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', headers={'Authorization': f'Bearer {API_KEY}'}) as c:
            yield c, s
    finally:
        server.should_exit = True
        thread.join(15)
        assert not thread.is_alive()


def test_upgrade_snapshot_browser_review_and_effects(tmp_path):
    from playwright.sync_api import expect, sync_playwright
    from quill_server.bot.session import CHROMIUM_ARGS
    from .bot.botkit import chromium_path

    cfg = make_config(tmp_path)
    mid = 'not_aaaaaaaaaaaaaa'
    session = cfg.sessions_dir / 'legacy'
    session.mkdir(parents=True)
    (session / 'notes.md').write_text('Historical')
    with sqlite3.connect(cfg.db_path) as old:
        old.executescript(MIGRATIONS[0] + 'PRAGMA user_version=1;')
        old.execute("INSERT INTO meetings(id,title,session_dir,created_at,updated_at,ai_notes_md,ai_notes_source) "
                    "VALUES (?, 'Invite', 'legacy','2026-01-01','2026-01-01','Historical','llm')", (mid,))
    old.close()
    effects = Effects()
    path = f'/api/v1/meetings/{mid}'
    draft = path + '/notes/draft'
    with running(tmp_path, effects) as (c, s):
        effects.watch(s)
        s.meetings.replace_segments(mid, [{'track_id': '', 'speaker': 'Jo', 'start_ms': 0, 'end_ms': 900, 'text': WORDS[0][-1]}])
        s.meetings.complete(mid, engine='fake', model='fixture')
        assert c.get(draft, headers={'Authorization': ''}).status_code == 401
        token = c.post(path + '/shares', json={}).json()['token']
        login(c)
        response = c.post(path + '/notes/generate', json={})
        assert response.is_success
        effects.silent()
        first = response.json()
        assert first['status'] == 'draft' and first['markdown'] == DRAFT
        assert c.get(draft).headers['cache-control'] == 'no-store'
        assert c.get(draft).json()['draft'] == first
        published = c.get(path + '?include=notes').json()
        assert published['ai_notes_md'] == 'Historical' and published['ai_notes_source'] == 'llm'
        assert (session / 'notes.md').read_text() == 'Historical'
        assert c.get('/api/v1/actions').json()['actions'] == []
        share = c.get('/api/v1/public/shares/' + token, headers={'Authorization': ''})
        assert 'Historical' in share.text and 'unverifiedtask' not in share.text
        assert c.get('/api/v1/meetings?q=unverifiedtask').json()['meetings'] == []
        for route in [path + '?include=notes', '/v1/notes/' + mid]:
            r = c.get(route)
            assert r.is_success and 'unverifiedtask' not in r.text
        ctx = ContextBuilder(s)
        assert 'unverifiedtask' not in ctx.meeting(mid, 'invite').text + ctx.library('invite').text
        with ZipFile(BytesIO(c.get('/api/v1/export').content)) as archive:
            data = b''.join(archive.read(name) for name in archive.namelist())
            assert b'Historical' in data and b'unverifiedtask' not in data
    effects.silent()
    restored = tmp_path / 'restored'
    shutil.copytree(cfg.data_dir, make_config(restored).data_dir)
    with running(restored, effects) as (c, s), sync_playwright() as p:
        effects.watch(s, configure=False)
        login(c)
        assert c.get(draft).json()['draft'] == first
        browser = p.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        page = browser.new_page(viewport={'width': 375, 'height': 760}, service_workers='block')
        page.set_default_timeout(6000)
        assert page.request.post(str(c.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
        page.goto(f'{c.base_url}/#/meetings/{mid}')
        expect(page.get_by_text('AI draft — check against the transcript', exact=True)).to_be_visible()
        page.get_by_role('button', name='Edit as text').click()
        editor = page.get_by_role('textbox', name='AI draft')
        expect(editor).to_have_value(DRAFT)
        editor.fill(REVIEWED)
        save = page.get_by_role('button', name='Save reviewed notes')
        expect(save).to_be_visible()
        assert save.bounding_box()['x'] + save.bounding_box()['width'] <= 375
        effects.silent()
        save.click()
        expect(editor).to_have_count(0)
        assert wait_for(lambda: len(effects.sent) == 3, 5)
        assert c.get(draft).json()['draft'] is None
        login(c)
        retry = {'version': first['version'], 'markdown': REVIEWED}
        assert c.post(draft + '/publish', json=retry).status_code == 409
        assert c.get(path + '?include=notes').json()['ai_notes_md'] == REVIEWED
        assert c.get('/api/v1/actions').json()['actions'][0]['text'] == 'Send the invite'
        page.get_by_role('button', name='Regenerate').click()
        page.get_by_role('button', name='Edit as text').click()
        expect(editor).to_have_value(DRAFT)
        assert c.get(path + '?include=notes').json()['ai_notes_md'] == REVIEWED
        previous = c.get(draft).json()['draft']['version']
        editor.fill(' ')
        expect(save).to_be_disabled()
        for label in ['Replace draft', 'Discard draft']:
            page.get_by_role('button', name=label).click()
            page.get_by_role('dialog').get_by_role('button', name=label).click()
            if label == 'Replace draft':
                page.get_by_role('button', name='Edit as text').click()
                expect(editor).to_have_value(DRAFT)
                assert c.get(draft).json()['draft']['version'] != previous
        expect(editor).to_have_count(0)
        assert c.get(draft).json()['draft'] is None
        assert c.get(path + '?include=notes').json()['ai_notes_md'] == REVIEWED
        browser.close()
    assert effects.events == [(mid, {'source': 'llm', 'first_notes': False})]
    assert len(effects.sent) == 3
    sent = dict(effects.sent)
    assert sent['/native']['type'] == 'notes.ready' and sent['/compat']['event_type'] == 'note.edited'
    assert 'Send the invite' in str(sent['/slack']) and 'unverifiedtask' not in str(sent)


def test_auto_in_flight_cannot_replace_a_human_save(make_client):
    started, release = threading.Event(), threading.Event()

    async def slow(request):
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        return FakeLlm(DRAFT).handler(request)

    effects = Effects()
    c = make_client(auto_notes=True, notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)),
                    webhook_client=effects.client, **LLM)
    s = state_of(c)
    effects.watch(s)
    mid = seed_meeting(c, WORDS)
    path = f'/api/v1/meetings/{mid}/notes'
    try:
        assert started.wait(5)
        login(c)
        assert c.put(path, json={'markdown': 'Written by hand'}).is_success
    finally:
        release.set()
    c.portal.call(s.meetings.drain_background)
    c.portal.call(s.hooks.drain)
    assert c.get(path + '/draft').json()['draft'] is None
    assert s.meetings.require(mid)['ai_notes_md'] == 'Written by hand'
    assert effects.events == [(mid, {'source': 'user', 'first_notes': True})]
    assert 'unverifiedtask' not in str(effects.sent)


def test_parallel_reviews_and_failed_sqlite_write(tmp_path):
    effects = Effects()
    with running(tmp_path, effects) as (c, s):
        effects.watch(s)
        login(c)
        mid = s.meetings.create('Invite', 'api')['id']
        path = f'/api/v1/meetings/{mid}/notes'
        s.meetings.replace_segments(mid, [{'speaker': 'Jo', 'start_ms': 0, 'end_ms': 900, 'text': WORDS[0][-1]}])
        s.meetings.complete(mid, engine='fake', model='fixture')
        s.db.execute("CREATE TEMP TRIGGER broken BEFORE INSERT ON note_drafts BEGIN SELECT RAISE(ABORT,'private'); END")
        failed = c.post(path + '/generate', json={})
        assert failed.status_code == 500 and 'private' not in failed.text
        assert c.get(path + '/draft').json()['draft'] is None
        s.db.execute('DROP TRIGGER broken')
        draft = c.post(path + '/generate', json={}).json()
        stale = {'version': draft['version'], 'markdown': DRAFT, 'source': 'user'}
        effects.silent()
        gate = threading.Barrier(2)

        def approve():
            gate.wait(timeout=5)
            return c.post(path + '/draft/publish', json={'version': draft['version'], 'markdown': REVIEWED}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = [pool.submit(approve) for _ in range(2)]
            assert sorted(f.result() for f in responses) == [200, 409]
        assert c.put(path, json=stale).status_code == 422  # version must not be ignored by ordinary PUT
        assert wait_for(lambda: len(effects.sent) == 3, 5)
    assert effects.events == [(mid, {'source': 'llm', 'first_notes': True})]
    assert len(effects.sent) == 3 and 'unverifiedtask' not in str(effects.sent)
    assert dict(effects.sent)['/compat']['event_type'] == 'note.generated'


def test_mcp_draft_cannot_be_resaved_as_agent(make_client):
    from mcp.server.mcpserver.exceptions import ToolError
    from quill_server.mcp_server import QuillTools

    c = make_client(notes_client=FakeLlm(DRAFT).client(), **LLM)
    s = state_of(c)
    mid = seed_meeting(c, WORDS)
    tools = QuillTools(s)
    assert 'Unpublished AI draft' in c.portal.call(tools.generate_notes, mid)
    with pytest.raises(ToolError, match='notes_conflict'):
        tools.save_notes(mid, DRAFT, title='Unreviewed')
    assert s.meetings.require(mid)['title'] == 'Seeded'
    assert 'unverifiedtask' not in tools.get_meeting(mid)
    s.meetings.delete(mid)
    assert s.db.scalar('SELECT COUNT(*) FROM note_drafts') == 0


def test_commit_failure_preserves_public_snapshot_and_review(make_client):
    effects = Effects()
    c = make_client(notes_client=FakeLlm(DRAFT).client(), webhook_client=effects.client, **LLM)
    s = state_of(c)
    mid = seed_meeting(c, WORDS)
    path = f'/api/v1/meetings/{mid}/notes'
    login(c)
    assert c.put(path, json={'markdown': 'Previous'}).is_success
    c.portal.call(s.hooks.drain)
    effects.watch(s)
    draft = c.post(path + '/generate', json={}).json()
    # Fail COMMIT itself, after the session file was written. SQLite leaves the transaction open.
    s.db.execute('CREATE TABLE late_error (id TEXT REFERENCES meetings(id) DEFERRABLE INITIALLY DEFERRED)')
    s.db.execute("CREATE TRIGGER late_failure AFTER UPDATE OF ai_notes_md ON meetings "
                 "BEGIN INSERT INTO late_error VALUES ('missing'); END")
    try:
        r = c.post(path + '/draft/publish', json={'version': draft['version'], 'markdown': REVIEWED})
        assert r.status_code == 500
        c.portal.call(s.hooks.drain)
        effects.silent()
        row = s.meetings.require(mid)
        assert row['ai_notes_md'] == 'Previous'
        assert (s.meetings.session_path(row) / 'notes.md').read_text() == 'Previous'
        assert c.get(path + '/draft').json()['draft'] == draft
        assert c.get('/api/v1/actions').json()['actions'] == []
    finally:
        if s.db._conn.in_transaction:
            s.db.execute('ROLLBACK')


def test_export_uses_committed_notes_even_if_session_mirror_is_ahead(make_client):
    c = make_client(notes_client=FakeLlm(DRAFT).client(), **LLM)
    s = state_of(c)
    mid = seed_meeting(c, WORDS)
    path = f'/api/v1/meetings/{mid}/notes'
    login(c)
    assert c.put(path, json={'markdown': 'Previous'}).is_success
    assert c.post(path + '/generate', json={}).is_success
    # Simulate a crash between the file rename and SQLite commit.
    directory = s.meetings.session_path(s.meetings.require(mid))
    (directory / 'notes.md').write_text(DRAFT)
    with ZipFile(BytesIO(c.get('/api/v1/export').content)) as archive:
        notes = [archive.read(n) for n in archive.namelist() if n.endswith('/notes.md')]
        assert notes == [b'Previous']
