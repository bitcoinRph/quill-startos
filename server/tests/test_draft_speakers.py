"""A second recognition pass supplies track defaults, not final speaker names."""
import numpy as np
import pytest
import soundfile as sf
from playwright.sync_api import expect

from quill_server.asr import Utterance, Word
from quill_server.offline import OfflineResult
from .conftest import sign_in, state_of, wait_status
from .test_rendered_review import btn, screen  # noqa: F401
from .test_speakers import RATE, speakers_client, tone  # noqa: F401


@pytest.mark.parametrize('kind,rename,split', [('upload', False, False), ('system', True, False),
                                              ('upload', True, True)])
def test_second_pass_keeps_named_turns_and_corrections(speakers_client, monkeypatch, kind, rename, split):
    c, voices = speakers_client
    sign_in(c)
    state = state_of(c)
    meetings = state.meetings
    row = meetings.create('Repeat', 'upload')
    mid = row['id']
    url = f'/api/v1/meetings/{mid}'
    path = meetings.session_path(row) / 'call.wav'
    sf.write(path, np.concatenate([tone('A'), tone('B')]), RATE)
    meetings.add_uploaded_track(mid, 'call', 'Ann', path.name, kind=kind)
    voices.diarizer.is_ready = split
    words = [Word(w, i * 1000, i * 1000 + 900) for i, w in enumerate('Order paper Send invoice'.split())]
    utterances = ([Utterance(0, 4000, 'Order paper Send invoice', words)] if split else
                  [Utterance(0, 2000, 'Order paper', words[:2]), Utterance(2000, 4000, 'Send invoice', words[2:])])
    monkeypatch.setattr(type(state.models), 'vad_ready', property(lambda self: True))
    monkeypatch.setattr('quill_server.jobs.transcribe_file', lambda *args: OfflineResult(utterances, 4000))

    def transcribe():
        assert c.post(url + '/retranscribe').is_success
        assert wait_status(c, mid, 'ready', timeout=5)['status'] == 'ready'
        c.portal.call(state.hooks.drain)

    transcribe()
    assert [s['speaker'] for s in meetings.segments(mid)] == ['Speaker 1', 'Speaker 2']
    if rename:
        assert c.patch(url, json={'speakers': {'Speaker 2': 'Lee'}}).is_success
    before = meetings.segments(mid)
    draft = meetings.save_notes(mid, 'First', 'agent')
    draft = meetings.edit_draft(mid, draft['version'], 'Send invoice [0:02]')
    transcribe()
    current = meetings.note_draft(mid)
    published = c.post(url + '/notes/draft/publish', json={'version': draft['version'], 'markdown': draft['markdown']})
    assert ([s['speaker'] for s in meetings.segments(mid)], current['stale'], published.status_code) == (
        ['Speaker 1', 'Lee' if rename else 'Speaker 2'], False, 200)
    assert meetings.segments(mid) == before and current == draft
    assert meetings.require(mid)['ai_notes_md'] == draft['markdown']


def test_authoritative_participant_name_is_not_a_mixed_track_default(client):
    m = state_of(client).meetings
    mid = m.create('Tasks', 'bot')['id']
    m.add_uploaded_track(mid, 'call', 'Ann', 'call.wav', kind='participant')
    turn = dict(track_id='call', speaker='Ann', text='I will send the invoice.', start_ms=0, end_ms=2000)
    m.replace_segments(mid, [turn])
    m.save_notes(mid, '- [ ] **Ann**: Send the invoice [0:00]', 'agent')
    m.update_track_identity(mid, 'call', 'Lee', None)
    m.replace_segments(mid, [dict(turn, speaker='Lee')], from_audio=True)
    assert m.segments(mid)[0]['speaker'] == 'Lee'
    draft = m.note_draft(mid)
    assert draft and draft['stale']


@pytest.mark.parametrize('via_voice', [False, True])
def test_real_rename_reopens_task_owner_without_losing_text(speakers_client, via_voice):
    c, voices = speakers_client
    sign_in(c)
    state = state_of(c)
    m = state.meetings
    row = m.create('Tasks', 'upload')
    mid = row['id']
    sf.write(m.session_path(row) / 'call.wav', tone('A'), RATE)
    m.add_uploaded_track(mid, 'call', 'Ann', 'call.wav')
    m.replace_segments(mid, [dict(track_id='call', speaker='Ann', text='I will send the invoice.',
                                  start_ms=0, end_ms=2000)])
    m.complete(mid, engine='fake', model='fixture')
    c.portal.call(state.hooks.drain)
    text = '- [ ] **Speaker 1**: Send the invoice [0:00]'
    draft = m.save_notes(mid, text, 'agent')
    assert not draft['warnings']
    if via_voice:
        c.portal.call(voices.enroll, 'Lee', mid, 'Speaker 1')
        c.portal.call(voices.identify, mid)
    else:
        m.rename_speakers(mid, {'Speaker 1': 'Lee'})
    assert m.segments(mid)[0]['speaker'] == 'Lee'
    updated = m.note_draft(mid)
    assert updated['markdown'] == text and not updated['stale']
    assert any(w['kind'] == 'owner_unknown' and w['line'] == 1 for w in updated['warnings'])
    assert updated['version'] != draft['version']
    assert not m.edit_draft(mid, updated['version'], text.replace('Speaker 1', 'Lee'))['warnings']


def test_speaker_panel_rename_shows_new_task_warning_in_open_review(screen):
    page, *_ = screen(1280, rows=[dict(speaker='Ann', start_ms=0, end_ms=2000, text='I will send the invoice.')],
                      text='- [ ] **Ann**: Send the invoice [0:00]')
    expect(btn(page, 'Next to check')).to_be_disabled()
    page.get_by_role('tab', name='Speakers').click()
    field = page.get_by_label('Name for Ann')
    field.fill('Lee')
    field.press('Enter')
    expect(btn(page, 'Next to check')).to_be_enabled()
    expect(page.locator('.review-reason')).to_contain_text('Lee said')
