import pytest
from playwright.sync_api import expect

from quill_server.asr import Utterance
from .conftest import FakeEngine, TEST_WAV, requires_parakeet, seed_meeting, sign_in, state_of, wait_status
from .test_rendered_review import TEXT, btn, screen  # noqa: F401


@pytest.mark.parametrize('change', [{}, {'text': 'number 2'}, {'start_ms': 50}, {'end_ms': 940},
                                    {'speaker': 'Lee'}, {'words': [{'w': 'number', 's': 0, 'e': 99}]}])
def test_only_a_change_to_evidence_invalidates_review(client, change):
    sign_in(client)
    mid = seed_meeting(client, [('Bo', 0, 900, 'number 1')])
    service = state_of(client).meetings
    row = service.segments(mid)[0]
    service.replace_segments(mid, [{**row, 'words': [{'w': 'number', 's': 0, 'e': 100}]}])
    url = f'/api/v1/meetings/{mid}/notes'
    d = client.put(url, json={'source': 'agent', 'markdown': 'Corrected'}).json()
    service.replace_segments(mid, [{**service.segments(mid)[0], 'track_id': 'renamed', **change}])
    after = service.note_draft(mid)
    assert after is not None
    assert after['markdown'] == 'Corrected' and after['stale'] == bool(change)
    if not change:
        assert client.post(url + '/draft/publish', json={'version': d['version'], 'markdown': 'Corrected'}).is_success


def test_can_select_old_corrections_after_change(screen):
    page, mid, state, _, _ = screen(1280)
    state.meetings.replace_segments(mid, [{'speaker': 'Bo', 'start_ms': 0, 'end_ms': 900, 'text': 'new'}])
    page.reload()
    btn(page, 'Select my edits').click()
    editor = page.get_by_role('textbox', name='AI draft')
    expect(editor).to_have_value(TEXT)
    assert editor.evaluate('e => e.readOnly && e.selectionStart === 0 && e.selectionEnd === e.value.length')


@requires_parakeet
def test_identical_second_pass_over_audio_can_publish(make_client):
    class Repeatable(FakeEngine):
        def transcribe(self, samples, language=None):
            return [Utterance(0, len(samples) // 16, 'The order is number 1.', [])]

    c = make_client(engine=Repeatable())
    sign_in(c)
    url = '/api/v1/meetings'
    mid = c.post(url, json={'source': 'upload'}).json()['id']
    url += '/' + mid
    assert c.post(url + '/audio', files={'file': ('call.wav', TEST_WAV.read_bytes(), 'audio/wav')}).is_success
    assert wait_status(c, mid, 'ready')['status'] == 'ready'
    d = c.put(url + '/notes', json={'source': 'agent', 'markdown': 'First'}).json()
    d = c.patch(url + '/notes/draft', json={'version': d['version'], 'markdown': 'Edited'}).json()
    assert c.post(url + '/retranscribe').is_success
    assert wait_status(c, mid, 'ready')['status'] == 'ready'
    assert c.post(url + '/notes/draft/publish', json={'version': d['version'], 'markdown': 'Edited'}).is_success
