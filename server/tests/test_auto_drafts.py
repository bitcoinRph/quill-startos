"""Only signed-in people can see the queue and job details."""
import asyncio
import threading

from quill_server.config import Config
from .conftest import sign_in, use_key, seed_meeting, state_of, review_draft
from .llm_fake import FakeLlm, LLM
from .test_note_jobs import settle, WORDS


def test_server_default_and_opt_out():
    env = {'QUILL_LLM_BASE_URL': 'http://llm.test/v1', 'QUILL_LLM_MODEL': 'fake'}
    assert Config.from_env(env).auto_notes
    assert not Config.from_env(dict(env, QUILL_AUTO_NOTES='off')).auto_notes


def test_automatic_draft_never_overwrites_a_later_transcript_or_publication(make_client):
    c = make_client(auto_notes=True, notes_client=FakeLlm('Garden plan [0:00]').client(), **LLM)
    sign_in(c)
    s = state_of(c)
    assert s.db.scalar('PRAGMA user_version') == 3
    for changed in ('transcript', 'publication'):
        mid = seed_meeting(c, WORDS)
        settle(c)
        path = f'/api/v1/meetings/{mid}/notes/draft'
        original = c.get(path).json()['draft']
        if changed == 'transcript':
            s.meetings.replace_segments(mid, [dict(speaker='Kim', start_ms=0, end_ms=900, text='Plans changed.')])
        else:
            s.db.execute("UPDATE meetings SET ai_notes_md='Revised', ai_notes_source='user' WHERE id=?", (mid,))
        latest = c.get(path).json()['draft']
        assert latest['stale'] and latest['version'] == original['version']
        rejected = review_draft(c, mid, latest)
        assert rejected.status_code == 409 and rejected.json()['error']['code'] == 'notes_conflict'
        assert s.meetings.require(mid)['ai_notes_md'] == ('Revised' if changed == 'publication' else '')
        assert c.get('/api/v1/actions').json()['actions'] == []
        assert c.delete(path, params={'version': latest['version']}).status_code == 204


def test_list_search_and_publication(make_client):
    fake = FakeLlm('Under 15 with privatemarker [0:00]')
    c = make_client(auto_notes=True, notes_client=fake.client(), **LLM)
    old = seed_meeting(c, WORDS, 'Past')
    new = seed_meeting(c, WORDS, 'Recent')
    settle(c)
    path = '/api/v1/meetings'
    def search(q):
        return [r['id'] for r in c.get(path, params={'q': q}).json()['meetings']]
    assert c.get(path + '/drafts').status_code == 401
    assert not search('privatemarker')
    sign_in(c)
    assert not search('privatemarker')
    listed = c.get(path + '/drafts')
    assert listed.headers['cache-control'] == 'no-store'
    assert [r['id'] for r in listed.json()['meetings']] == [new, old]
    assert 'privatemarker' not in listed.text
    c.patch(f'{path}/{old}', json={'user_notes_md': 'Try maple_%syrup'})
    assert search('maple_%') == [old] and not search('maple_x')
    draft = c.get(f'{path}/{new}/notes/draft').json()['draft']
    assert review_draft(c, new, draft).is_success
    assert [r['id'] for r in c.get(path + '/drafts').json()['meetings']] == [old]
    use_key(c)
    assert search('under 15') == [new] and search('privatemarker') == [new]


def test_wait_and_measured_progress(make_client, monkeypatch):
    started, release = threading.Event(), threading.Event()
    observations = []
    def answer(body):
        observations.append(s.notes.job_status(mid))
        return 'Planning [0:00:00]'
    c = make_client(auto_notes=True, notes_client=FakeLlm(answer).client(), **LLM)
    s = state_of(c)
    original = s.hooks.wait_for
    async def hold(*a):
        started.set()
        await asyncio.to_thread(release.wait, 8)
        await original(*a)
    monkeypatch.setattr(s.hooks, 'wait_for', hold)
    mid = seed_meeting(c, [('Jo', i*1000, i*1000+900, 'Planning the project. ' * 24) for i in range(80)])
    path = f'/api/v1/meetings/{mid}/notes/draft'
    try:
        assert started.wait(3)
        assert set(c.get(path).json()) == {'draft', 'message'}
        sign_in(c)
        pending = c.get(path).json()
        assert pending['state'] == 'waiting' and pending['since'] and not pending['part']
    finally:
        release.set()
    settle(c)
    assert len(observations) > 2
    for i, status in enumerate(observations, 1):
        assert status['state'] == 'writing' and status['since'] and status['reason'] is None
        assert status['part'] == i and status['parts'] == len(observations)
        assert (status['remaining_seconds'] is None) == (i == 1)
    done = c.get(path).json()
    assert done['draft'] and done['state'] == 'none'
    assert all(done[k] is None for k in ('part','parts','since','reason','remaining_seconds'))
