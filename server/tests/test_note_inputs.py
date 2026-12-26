import asyncio

import httpx
import pytest

from quill_server.features.actions import parse_action_items, parse_item
from quill_server.features._note_repair import repair, source_dates
from .conftest import seed_meeting, sign_in, state_of
from .llm_fake import LLM, FakeLlm


def generate(c, text, title="Memo"):
    sign_in(c)
    mid = seed_meeting(c, [("Dana Li", 0, 50000, text)], title)
    return c.post(f"/api/v1/meetings/{mid}/notes/generate")


@pytest.mark.parametrize('text', ['memo ' * 100, 'memo ' * 50, '项目' * 30, 'これはメモです' * 10, 'ประชุม' * 14])
def test_memo_needs_words_not_a_minute(make_client, text):
    fake = FakeLlm('Memo')
    assert generate(make_client(notes_client=fake.client(), **LLM), text).is_success
    assert len(fake.requests) == 1


def test_iso_dates_next_to_non_latin_characters():
    dates = source_dates('期限は2026-02-01です')
    assert dates == {'2026-02-01'}
    text, warnings = repair('期限は2026-02-01と2026-02-02です', [], [], dates=dates)
    assert '2026-02-01' in text and '02-02' not in text and warnings[0]['detail'] == '2026-02-02'


def test_repair_uses_the_call_not_the_clock_or_a_guess(make_client):
    fake = FakeLlm('## Action items\n- [ ] Dana: send the log (due 2026-03-01)\n'
                   '- [ ] Friday: check this\n  after lunch\n  - more detail\n'
                   '- [x] Jo Ng: follow up (due 2026-03-02)\n- [ ] Note: read this\n'
                   '- [ ] Dana Li: meet (due 2026-03-03)\n- [ ] Jo: file (due 2026-03-04)\n'
                   '- [ ] Unknown: call (due 2026-04-01)')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, [('Dana Li', 0, 50000, '2026-03-04 and 2026 ' * 20)], 'Plan 2026-03-01')
    path = f'/api/v1/meetings/{mid}'
    sign_in(c)
    assert c.patch(path, json={'attendees': ['Jo Ng'], 'user_notes_md': '2026-03-02'}).is_success
    assert c.post(path + '/highlights', json={'at_ms': 10, 'text': '2026-03-03'}).is_success
    draft = c.post(path + '/notes/generate').json()
    tasks, questions = draft['markdown'].split('## Open questions\n')
    assert questions == '- Friday: check this\n  after lunch\n  - more detail\n- Note: read this\n- Unknown: call'
    assert [i['owner'] for i in parse_action_items(tasks)] == ['Dana', 'Jo Ng', 'Dana Li', 'Jo']
    assert [i['due'] for i in parse_action_items(tasks)] == [f'2026-03-0{i}' for i in range(1, 5)]
    assert '[x]' not in tasks and '**Dana**:' in tasks
    item = parse_item('Friday: check', False)
    assert item and item['owner'] is None
    assert [w['detail'] for w in draft['warnings'] if w['kind'] == 'date_removed'] == ['2026-04-01']


@pytest.mark.parametrize('host, override, expected', [('example.org', '', 120), ('ollama.startos', '', 900),
                                                     ('127.0.0.1', '', 900), ('localhost', '17', 17)])
def test_note_timeout_does_not_change_other_requests(make_client, host, override, expected):
    limits = []
    def capture(request):
        limits.append(request.extensions['timeout']['read'])
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}}]})
    c = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(capture), timeout=600),
                    llm_base_url=f'http://{host}/v1', llm_model='fake', extras={'NOTES_TIMEOUT_S': override})
    assert generate(c, 'memo ' * 100).is_success
    c.portal.call(state_of(c).notes.llm.complete, [])
    assert limits == [expected, 600]


def test_note_request_has_a_wall_clock_limit(make_client):
    calls = []
    async def slow(request):
        calls.append(request)
        await asyncio.sleep(3)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'late'}}]})
    c = make_client(notes_client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)),
                    extras={'NOTES_TIMEOUT_S': '1'}, **LLM)
    r = generate(c, 'memo ' * 100)
    assert r.status_code == 502 and 'timed out' in r.text and len(calls) == 2
