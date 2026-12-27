import asyncio
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from quill_server.app import create_app
from quill_server.state import AppState
from quill_server.util import iso
from .conftest import FakeEngine, make_config, seed_meeting, sign_in, state_of, wait_for
from .llm_fake import FakeLlm, LLM
from .test_note_review import WORDS


def opened(tmp_path, client):
    state = AppState.create(make_config(tmp_path, **LLM), engine=FakeEngine(), notes_client=client)
    return TestClient(create_app(state=state))


def seed(c, status):
    mid = seed_meeting(c, WORDS)
    state_of(c).db.execute('INSERT INTO note_jobs(meeting_id,state,since) VALUES (?,?,?)', (mid, status, iso()))
    return mid


@pytest.mark.parametrize('status', ['waiting', 'writing'])
def test_resume_once(tmp_path, status):
    fake = FakeLlm('Recovered draft')
    with opened(tmp_path, fake.client()) as c:
        path = f'/api/v1/meetings/{seed(c, status)}/notes/draft'
    with opened(tmp_path, fake.client()) as c:
        sign_in(c)
        assert wait_for(lambda: c.get(path).json()['draft'], 2)
        assert c.get(path).json()['draft']['markdown'] == 'Recovered draft'
    with opened(tmp_path, fake.client()):
        assert len(fake.requests) == 1


def test_second_interruption_needs_manual_retry(tmp_path):
    fake = FakeLlm('Manual retry')
    started = threading.Event()
    calls = []

    async def stall(request):
        calls.append(request)
        started.set()
        await asyncio.Future()

    with opened(tmp_path, fake.client()) as c:
        mid = seed(c, 'writing')
    with opened(tmp_path, lambda: httpx.AsyncClient(transport=httpx.MockTransport(stall))) as c:
        assert started.wait(2)
        s = state_of(c)
        c.portal.call(s.notes.recover)
        assert s.notes.job_status(mid)['state'] == 'writing'
    with opened(tmp_path, fake.client()) as c:
        sign_in(c)
        path = f'/api/v1/meetings/{mid}/notes'
        result = c.get(path+'/draft').json()
        assert result['state'] == 'failed' and result['reason'] == 'interrupted'
        assert not fake.requests and len(calls) == 1
        assert c.post(path+'/generate').json()['markdown'] == 'Manual retry'
