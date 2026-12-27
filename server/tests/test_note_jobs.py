"""The server owns one notes job per meeting, not one per browser tab."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from quill_server.app import create_app
from quill_server.state import AppState
from quill_server.util import iso
from .conftest import FakeEngine, make_config, seed_meeting, sign_in, state_of, use_key
from .llm_fake import FakeLlm, LLM
from .test_diarization import meeting_with, silence, stored, text_of, words
from .test_note_review import WORDS
from .test_speakers import ToneDiarizer, ToneEmbedder, tone


def settle(c):
    c.portal.call(state_of(c).meetings.drain_background)


def test_diarization_finishes_before_the_first_notes_prompt(make_client):
    llm = FakeLlm('a fresh draft')
    c = make_client(auto_notes=True, notes_client=llm.client(), **LLM)
    sign_in(c)
    service = state_of(c).features['speakers']
    service.embedder, service.diarizer = ToneEmbedder(), ToneDiarizer()
    service.diarizer.is_ready = True
    a, b = words(500, 60, step=100), words(7000, 2)
    mid = meeting_with(c, [silence(0.5), tone('A', 3), tone('B', 3), silence(0.5), tone('A', 2)],
                       [(500, 6500, text_of(a), a), (7000, 9000, text_of(b), b)], kind='system')
    settle(c)
    names = {seg['speaker'] for seg in stored(c, mid)}
    assert len(names) == 2 and len(llm.requests) == 1
    prompt = llm.user_of(llm.requests[0])
    assert all(f'{name}:' in prompt for name in names)
    result = c.get(f'/api/v1/meetings/{mid}/notes/draft').json()
    assert result['state'] == 'none' and not result['draft']['stale']


@pytest.mark.parametrize('automatic', [True, False])
def test_generate_joins_without_replaying_work(make_client, automatic, monkeypatch):
    started, joined, release = threading.Event(), threading.Event(), threading.Event()
    calls = []

    async def handler(request):
        calls.append(request)
        started.set()
        assert await asyncio.to_thread(release.wait, 8)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'one'}}]})

    c = make_client(auto_notes=automatic, notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), **LLM)
    sign_in(c)
    s = state_of(c)
    mid = seed_meeting(c, WORDS)
    path = f'/api/v1/meetings/{mid}/notes'
    with ThreadPoolExecutor() as pool:
        first = None if automatic else pool.submit(c.post, path + '/generate')
        try:
            assert started.wait(5)
            status = c.get(path + '/draft').json()
            assert status['state'] == 'writing' and status['since'] and not status['reason']
            generate = s.notes.generate_draft

            async def click(*args, **kwargs):
                joined.set()
                return await generate(*args, **kwargs)

            monkeypatch.setattr(s.notes, 'generate_draft', click)
            second = pool.submit(c.post, path + '/generate')
            assert joined.wait(5)
        finally:
            release.set()
        draft = second.result().json()
        assert draft['markdown'] == 'one' and len(calls) == 1
        if first:
            assert draft == first.result().json()
        assert c.get(path + '/draft').json()['draft'] == draft


@pytest.mark.parametrize('change', ['speaker', 'personal', 'mark', 'twice', 'discard'])
def test_auto_refreshes_inputs_once_but_respects_review(make_client, change):
    def reply(body):
        m = s.meetings
        mid = s.db.scalar('SELECT id FROM meetings')
        if len(fake.requests) == 1:
            if change == 'speaker':
                m.rename_speakers(mid, {WORDS[0][0]: 'Dana'})
            elif change == 'mark':
                s.features['highlights'].add(mid, 0, 'Dana', 'me')
            elif change == 'discard':
                draft = m.save_notes(mid, 'new', 'agent')
                assert draft
                m.discard_draft(mid, draft['version'])
            else:
                m.update(mid, user_notes_md='Dana')
            return 'outdated'
        if change == 'twice':
            m.update(mid, user_notes_md='again')
        return 'fresh'

    fake = FakeLlm(reply)
    c = make_client(auto_notes=True, notes_client=fake.client(), **LLM)
    s = state_of(c)
    sign_in(c)
    mid = seed_meeting(c, WORDS)
    settle(c)
    status = c.get(f'/api/v1/meetings/{mid}/notes/draft').json()
    if change == 'discard':
        assert len(fake.requests) == 1 and status['draft'] is None
        return
    assert len(fake.requests) == 2 and 'Dana' in fake.user_of(fake.requests[1])
    if change == 'twice':
        assert status['state'] == 'failed' and status['reason'] and status['draft'] is None
    else:
        assert status['draft']['markdown'] == 'fresh' and status['state'] == 'none'


def test_duration_and_failure_status_are_private_and_a_retry_clears_them(make_client):
    fake = FakeLlm('ok')
    fake.status = 500
    c = make_client(auto_notes=True, notes_client=fake.client(), **LLM)
    sign_in(c)
    short = seed_meeting(c, [('Ann', 0, 90000, 'hello ' * 49)])
    mid = seed_meeting(c, WORDS)
    settle(c)
    res = c.get(f'/api/v1/meetings/{short}/notes/draft').json()
    assert res['state'] == 'too_short' and res['reason'] and res['since']
    path = f'/api/v1/meetings/{mid}/notes'
    result = c.get(path + '/draft').json()
    assert result['state'] == 'failed' and '500' in result['reason'] and result['since']
    use_key(c)
    assert 'reason' not in c.get(path + '/draft').json() and 'since' not in c.get(path + '/draft').json()
    sign_in(c)
    fake.status = 200
    assert c.post(path + '/generate').is_success
    result = c.get(path + '/draft').json()
    assert result['state'] == 'none' and not result['since'] and not result['reason']


def test_reopen_marks_only_an_unfinished_job_interrupted(tmp_path):
    def open_client():
        state = AppState.create(make_config(tmp_path, **LLM), engine=FakeEngine(), notes_client=FakeLlm().client())
        return TestClient(create_app(state=state))

    with open_client() as c:
        mid = seed_meeting(c, WORDS)
        done = seed_meeting(c, [('Ann', 0, 1000, 'hi')])
        sign_in(c)
        assert c.post(f'/api/v1/meetings/{done}/notes/generate').status_code == 409
        state_of(c).db.execute("INSERT INTO note_jobs(meeting_id,state,since,resumed) VALUES (?,'writing',?,1)", (mid, iso()))
    with open_client() as c:
        sign_in(c)
        result = c.get(f'/api/v1/meetings/{mid}/notes/draft').json()
        assert result['state'] == 'failed' and result['reason'] == 'interrupted' and result['since']
        assert c.get(f'/api/v1/meetings/{done}/notes/draft').json()['state'] == 'too_short'
