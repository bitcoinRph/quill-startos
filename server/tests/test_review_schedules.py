"""Invented paired controls for scheduling, bargaining and quoted corrections."""
import pytest

from quill_server.features.notecheck import review


def run(turns, note=''):
    rows = [dict(speaker='Pia' if t.startswith('>') else 'Enzo', text=t.lstrip('>'), start_ms=i*4000)
            for i, t in enumerate(turns)]
    return review(note, rows, '2027-03-01', [], '', add_dates=True)


def additions(turns, note=''):
    return [item['quote'] for item in run(turns, note)[1]['left_out'] if not item.get('no_add')]


@pytest.mark.parametrize('spoken,other,same', [
    ('The archive opens at eight forty.', 'Cafe opens 08:40', 'Archive opens 8:40'),
    ('The observatory closes at 21:45.', 'Observatory opens 21:45', 'Observatory closes at a quarter to ten pm'),
    ('The audition is on the fifth of March.', 'Concert March 5', 'Audition 2027-03-05'),
    ('The rehearsal is on Wednesday.', 'Audition Wednesday', 'Rehearsal March 3'),
    ('The studio visit is on Tuesday.', 'Lab visit Tuesday', 'Studio visit tomorrow'),
    ('The shipment arrives Friday.', 'Train arrives Friday', 'Shipment on March 5th'),
    ('We meet at half past four.', 'Shuttle at 4:30', 'Meeting 16:30'),
    ('The recital begins at noon.', 'Lunch at noon', 'Recital at 12 PM'),
    ('The grant is due by Friday.', 'Tax due Friday', 'Grant deadline March 5'),
    ('Pickup is at five.', 'Dropoff 5:00', 'Pickup at 5 PM'),
    ('The tour starts Saturday at 14:20.', 'Tour Saturday', 'Tour March 6 at 2:20 pm'),
    ('The tour starts Saturday at 14:20.', 'Tour 14:20', 'Tour Saturday 14:20'),
    ('The audition is on Wednesday.', 'Audition moved. Concert Wednesday.', 'Audition Wed.'),
    ('The ferry leaves at 6:05 am.', 'Ferry 6:05 pm', 'Ferry six oh five am'),
])
@pytest.mark.parametrize('missing', [True, False], ids=['right', 'wrong'])
def test_subject_and_value(spoken, other, same, missing):
    assert additions([spoken], (other if missing else same) + ' [0:00]') == ([spoken] if missing else [])


@pytest.mark.parametrize('right,wrong', [
    (['The train departs at 18:50.'], ['The train departed at 18:50.']),
    (['The finals are on May 24.'], ['The finals are on February 24.']),
    (['The workshop starts at four forty.'], ['This call starts at four forty.']),
    (['We meet on Friday.'], ['We met on Friday.']),
    (['The concert is tomorrow.'], ['Enjoy tomorrow!']),
    (['The lab opens at eight.'], ['I woke at eight.']),
    (['The broadcast is on Tuesday.'], ['The broadcast is on Tuesday.', '>Cancel the broadcast.']),
    (['The clinic opens at eleven.'], ['The clinic opens at eleven.', '>Scratch that.']),
    (['The webinar starts Friday.'], ['The webinar might start Friday.']),
    (['The lift closes at 18:00.'], ['Does the lift close at 18:00?']),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_event_or_noise(right, wrong, valid):
    assert bool(run(right if valid else wrong)[1]['left_out']) is valid


@pytest.mark.parametrize('turns,keep,drop', [
    (['The dance starts Friday.', '>Actually the dance starts Saturday.'], 'Saturday', 'Friday'),
    (['The shuttle leaves at noon.', '>Make that 13:15.'], '13:15', 'noon'),
    (['The play is on Tuesday.', 'The play is now on Friday.'], 'Friday', 'Tuesday'),
    (['The shuttle leaves at 11:00.', '>Correction, 11:40.'], '11:40', '11:00'),
    (['The dance starts Friday.', 'The play starts Friday.'], 'play', 'dance'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_one_live_slot(turns, keep, drop, valid):
    quotes = additions(turns, 'Dance Friday [0:00]' if drop == 'dance' else '')
    assert any((keep if valid else drop) in q for q in quotes) is valid


@pytest.mark.parametrize('reply,answer', [
    ([">That won't fit. Eight?"], 'Yes.'),
    (['>Too many.', '>Eight?'], 'Sure.'),
    (['>That is too much. Try eight.'], 'Eight works.'),
    (['>Too many, how about eight?'], 'Agreed.'),
    (['>Fourteen is too many. Eight?'], 'Yes, eight.'),
    ([">That doesn't fit. Eight kayaks."], 'Fine.'),
    (['>Eight?'], 'Yes.'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_counter_requires_assent(reply, answer, valid):
    turns = ['Reserve fourteen kayaks.', *reply, answer if valid else 'Let me think.']
    quotes = additions(turns)
    assert not any('fourteen' in q.lower() for q in quotes)
    assert [q for q in quotes if 'eight' in q.lower()] == quotes
    assert len(quotes) == int(valid)


@pytest.mark.parametrize('source,denial', [
    ('The manifest says 46 drums.', 'No, the manifest was wrong. We need 38 drums.'),
    ('The ledger says 46 drums.', 'The ledger was wrong. Make it 38 drums.'),
    ('The memo said 46.', 'Not 46. We need 38 drums.'),
    ('The invoice says 46 drums.', 'Ignore the invoice. We need 38 drums.'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_discussed_source(source, denial, valid):
    turns = ['We need 43 drums, no, sorry, 38 drums.', '>' + source, denial]
    note = '38 drums [0:00]' if valid else '43 drums [0:00]'
    result = run(turns, note)[1]
    assert bool(result['warnings']) is not valid
    assert not any('46' in q for q in additions(turns, note))


@pytest.mark.parametrize('task,right,wrong', [
    ('Sign the waiver', 'I’ll have the waiver signed by Friday.', 'I’ll have the release signed by Friday.'),
    ('Sign the waiver', 'I will have the waiver signed by Friday.', 'I will have Pia sign the waiver by Friday.'),
    ('Return the slides', 'I’ll get the slides back to you Friday.', 'I’ll get the slides back from you Friday.'),
    ('Send the slides', 'I will get the slides back to you on Friday.', 'I will get the negatives back to you Friday.'),
    ('Return the slides', 'I’ll get the slides back to you by Friday.', 'I’ll get the slides back to you after Friday.'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_result_promise(task, right, wrong, valid):
    note = f'- [ ] **Enzo**: {task} [0:00]'
    assert run([right if valid else wrong], note)[0] == note + (' (due 2027-03-05)' if valid else '')


@pytest.mark.parametrize('middle', ['No, the manifest says 43 drums.', 'The manifest said 43 drums, not 38.'])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_challenge_then_reaffirmation(middle, valid):
    turns = ['We need 43 drums.', '>No, sorry, 38 drums.', middle, '>The manifest was wrong. We need 38 drums.']
    note = '38 drums [0:04]' if valid else '43 drums [0:08]'
    assert bool(run(turns, note)[1]['warnings']) is not valid


@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_slots_outrank_stock(valid):
    turns = [f'{i} envelopes.' for i in range(20, 34)] + ['The market opens at 8:10.', 'Stall fee $68.']
    quotes = additions(turns)
    assert len(quotes) == 12
    assert ((turns[-2] if valid else turns[0]) in quotes[:2]) is valid


@pytest.mark.parametrize('subject,old,new', [
    ('The dome opens at', 'six', 'Eight'),
    ('The parade starts', 'Tuesday', 'Thursday'),
    ('The regatta is on', 'March 12', 'March 19'),
    ('The rental costs', '$160', '$135'),
    ('Reserve seats for', 'twenty', 'Fifteen'),
])
@pytest.mark.parametrize('refusal', ["That won't work.", 'Too late.', 'No,', "I can't make it."])
@pytest.mark.parametrize('answer', ['{}, yes.', '{} works.', 'Okay!', '', 'Possibly.', 'Yes, if we can.'])
def test_short_exchange(subject, old, new, refusal, answer):
    original = f'{subject} {old}.'
    turns = [original, f'>{refusal} {new}?']
    if answer:
        turns.append(answer.format(new))
    result = run(turns, original + ' [0:00]')[1]
    if answer in ('', 'Possibly.', 'Yes, if we can.'):
        assert not result['warnings']
        assert not additions(turns, original + ' [0:00]')
        if subject.startswith(('The dome', 'The parade', 'The regatta')):
            assert additions(turns) == [original]
        return
    warning, = result['warnings']
    assert (warning['kind'], warning['at_ms'], warning['quote']) == ('changed_after', 8000, turns[-1])
    quote, = additions(turns)
    assert new in quote and old not in quote and refusal not in quote
    if '{}' not in answer:
        assert subject.split()[1] in quote
    assert additions(turns, original + ' [0:00]') == [quote]
    current = run(turns, f'{subject} {new} [0:04]')[1]
    assert not current['warnings'] and not current['left_out']


@pytest.mark.parametrize('other', ['The east pier opens at 8:45', 'The west pier closes at 8:45'])
@pytest.mark.parametrize('reply', ['Agreed.', '8:45 works.', '8:45, yes.'])
def test_another_slot_is_not_a_counter(other, reply):
    original = 'The west pier opens at 7:15.'
    turns = [original, ">That doesn't work. " + other + '?', reply]
    assert not run(turns, original + ' [0:00]')[1]['warnings']
    assert original in additions(turns)


@pytest.mark.parametrize('reply', ['>Agreed.', 'Noon works.', 'Maybe.', 'Yes, for the matinee.'])
def test_counter_needs_same_speaker_value_and_subject(reply):
    first = 'The premiere starts at seven.'
    turns = [first, '>Too early.', '>Nine?', reply]
    assert not run(turns, first + ' [0:00]')[1]['warnings']
    assert additions(turns) == [first]


def test_short_hour_resolves_in_context_without_touching_another_event():
    turns = ['The dock opens at seven. The pool opens at seven.', '>Too early.', '>Nine?', 'Sure.']
    notes = 'Dock opens 7:00 [0:00]\nPool opens 7:00 [0:00]'
    warning, = run(turns, notes)[1]['warnings']
    assert warning['line'] == 2 and warning['quote'] == turns[-1]
    assert not run(turns, 'Pool opens 09:00 [0:08]')[1]['warnings']
    assert additions(turns, 'Pool opens 09:00 [0:08]') == ['The dock opens at seven.']


def test_parallel_event_with_shared_role_and_day():
    turns = ['The south hall meeting is on March 18.', 'The north hall meeting is on March 18 too.']
    assert additions(turns, 'South hall meeting March 18 [0:00]') == [turns[1]]


def test_extra_event_needs_its_own_date():
    turns = ['The meeting is on March 18.', 'The committee meeting is on March 18 too.']
    assert additions(turns, 'Meeting March 18 [0:00]') == [turns[1]]


@pytest.mark.parametrize('yes', [False, True])
@pytest.mark.parametrize('first,refusal,proposal', [
    ('The clinic opens at five.', 'Not five.', 'Six'),
    ('The reading starts on Wednesday.', 'Wednesday is too soon.', 'Friday'),
    ('The inspection is on March 17.', 'March 17 is no good.', 'March 22'),
    ('The deposit is $120.', 'Too steep.', '$95'),
    ('Order thirteen benches.', 'Thirteen is too many.', 'Eleven'),
])
def test_repeated_value_inside_refusal(first, refusal, proposal, yes):
    turns = [first, '>' + refusal, '>' + proposal + '?', proposal + (', yes.' if yes else '?')]
    result = run(turns, first + ' [0:00]')[1]
    assert [w['quote'] for w in result['warnings']] == ([turns[-1]] if yes else [])
    assert additions(turns, first + ' [0:00]') == ([turns[-1]] if yes else [])


@pytest.mark.parametrize('first,reply,echo', [
    ('The vault opens at 7:30.', 'No, 8:45?', '8:45 works.'),
    ('The rent is $1,450.', 'Too high, $1,300?', '$1,300, yes.'),
    ('The van leaves at four.', 'Too soon. Five?', 'Five works.'),
    ('Pack thirty cartons.', 'Too many. Twenty?', 'Twenty, yes.'),
])
def test_added_echo_stays_added(first, reply, echo):
    turns = [first, '>' + reply, echo]
    assert additions(turns) == [echo]
    assert not additions(turns, f'- Enzo: "{echo}" [0:00:08]')


def test_unrelated_question_after_no_does_not_remove_first_slot():
    first = 'The jury meets Monday.'
    turns = [first, '>No. The council meets Tuesday?', 'Tuesday works.']
    assert not run(turns, first + ' [0:00]')[1]['warnings']
    assert first in additions(turns)


def test_objection_without_an_alternative_still_rejects_quantity():
    turns = ['The frame costs $370.', ">I can't afford that."]
    assert not additions(turns)
    assert run(turns, 'Frame $370 [0:00]')[1]['warnings']


def test_never_append_the_superseded_deadline():
    turns = ['I will pack the sails by Tuesday.', '>Too soon. Thursday?', 'Agreed.']
    task = '- [ ] **Enzo**: Pack the sails [0:00]'
    assert run(turns, task)[0] == task


def test_clock_reading_is_available_at_the_reply_after_a_split_turn():
    turns = ['The courier arrives at four.', '>Too soon.', '>Six?', 'Six works.']
    result = run(turns, 'Courier arrival 6:00 [0:12]')[1]
    assert not result['warnings'] and not result['left_out']


def test_counter_proposer_cannot_accept_their_own_price():
    turns = ['Hire is $750.', '>Too much. $620?', '>$620, yes.']
    assert not additions(turns)
    assert not run(turns, 'Hire $750 [0:00]')[1]['warnings']


@pytest.mark.parametrize('result,valid', [('printed', True), ('laminated', False), ('reprinted', False)])
def test_match_action_to_promised_result(result, valid):
    task = '- [ ] **Enzo**: Print the badges [0:00]'
    words = f'I will have the badges {result} by Thursday.'
    assert run([words], task)[0] == task + (' (due 2027-03-04)' if valid else '')
