from quill_server.features.notecheck import check, review

from .conftest import seed_meeting, sign_in
from .llm_fake import FakeLlm, LLM
from .test_notecheck import BASE, call
from .test_notecheck_review import SPEECH


def test_units_are_not_turned_into_prices_and_cents_survive():
    result = check('', call('We need 3 seats at $100 each.', 'The renewal costs $85.50.'), BASE, [], '')
    assert [item['detail'] for item in result['left_out']] == ['$100', '$85.50', '3']


def test_unsure_forms_are_not_separate_guesses():
    for notation in ['3/8', '2.8k', 'A99B', '€1.234,50']:
        assert not check(f'Estimate {notation} [0:00]', call('No figures.'), BASE, [], '')['warnings']
    assert not check('Use 1/2 [0:00]', call('Use half.'), BASE, [], '')['warnings']
    w, = check('Use code 0032222 [0:00]', call('Use code 0032223.'), BASE, [], '')['warnings']
    assert w['kind'] == 'number_not_said'


def test_event_is_not_a_deadline_and_two_cues_are_not_two_due_dates():
    task = '- [ ] **Kim**: Send the invite [0:00]'
    text, _ = review(task, call('Send the invite for January second.'), BASE, [], '', add_dates=True)
    assert text == task
    text, _ = review(task, call('Send it by Friday, January second.'), BASE, [], '', add_dates=True)
    assert text == task + ' (due 2026-01-02)'


def test_model_cannot_assign_a_date_copied_from_elsewhere(make_client):
    fake = FakeLlm('## Action items\n- [ ] **Eve Lewis**: Inspect the pump (due 2029-06-06) [0:00]')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, SPEECH, 'Renewal 2029-06-06')
    sign_in(c)
    draft = c.post(f'/api/v1/meetings/{mid}/notes/generate').json()
    assert '(due' not in draft['markdown']
    assert [w['kind'] for w in draft['warnings']] == ['date_removed']


def test_invalid_edited_link_weak_owner_and_distant_number():
    rows = call('Check the door.', 'Okay.', 'Understood.', 'Cost was $780.')
    rows[0]['speaker'] = 'Kim'
    text = 'Door fixed [9:59]\n- [ ] **Una**: Check door [0:00]\n- Cost was $780 [0:00]'
    assert [w['kind'] for w in check(text, rows, BASE, [], '')['warnings']] == [
        'no_source', 'owner_unknown', 'number_elsewhere']


def test_same_second_omissions_are_independent_and_pronouns_are_not_counts():
    rows = call('We need 3 labels. Which one hurts?', 'I will pack the trunk.')
    rows[1].update(speaker='Isla', start_ms=350)
    left = check('', rows, BASE, [], '')['left_out']
    assert [(e['speaker'], e['detail']) for e in left] == [('Isla', rows[1]['text']), ('Kim Moon', '3')]


def test_no_duplicate_repairs_and_unconfirmed_requests_have_evidence():
    rows = call('Can you bring a ladder?')
    rows[0]['speaker'] = 'Leo'
    issue = dict(kind='unknown_time', line=1, detail='9:09')
    _, result = review('Check link\n- [ ] **Zara**: Bring 7 ladders [0:00]', rows, BASE, [], '', repairs=[issue, issue])
    repaired, owner, number = result['warnings']
    assert repaired == issue and owner['kind'] == 'owner_unknown'
    assert number['kind'] == 'number_not_said' and number['quote'] == owner['quote'] == rows[0]['text']


def test_reviewer_error_does_not_lose_an_edit_or_hide_the_email(make_client, monkeypatch, caplog):
    from quill_server.features import notecheck
    from .conftest import state_of

    def fail(*args, **kw):
        raise ValueError('privatecanary')

    fake = FakeLlm('Subject: Estimate\n\nWe need $99.')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, SPEECH)
    sign_in(c)
    service = state_of(c).meetings
    draft = service.save_notes(mid, 'Price $999 [0:00]', 'agent')
    assert draft is not None
    path = f'/api/v1/meetings/{mid}'
    monkeypatch.setattr(notecheck, 'scan', fail)
    edited = c.patch(path + '/notes/draft', json={'version': draft['version'], 'markdown': 'New draft'}).json()
    email = c.post(path + '/follow-up').json()
    assert edited['markdown'] == 'New draft' and not edited['left_out']
    assert email['body_markdown'] == 'We need $99.'
    assert [w['kind'] for w in edited['warnings']] == [w['kind'] for w in email['warnings']] == ['check_unavailable']
    assert 'privatecanary' not in str((edited, email, caplog.text))


def test_long_chain_of_decimal_points_is_one_unreadable_form():
    assert not check('1' + '.111' * 25000 + ' [0:00]', call('No price.'), BASE, [], '')['warnings']
