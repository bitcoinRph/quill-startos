"""Short synthetic exchanges; no model or saved drafts."""
import pytest

from quill_server.features._note_turns import accepting
from .test_review_evidence import run


OFFER = 'The canopy costs $185.'
NOTE = 'Canopy $185 [0:00]'


@pytest.mark.parametrize('reply', [
    'No. We will not spend that.', 'No, that rate is not fine.', 'No, I will never approve it.',
    'No, it doesn’t look right.', "No! I can't promise that works.", 'No, we cannot accept that deal.',
    'No, of course not!', 'No. Keep the canvas we have.', 'No canopies this season.',
])
def test_refusal_keeps_the_mark_and_removes_the_offer(reply):
    assert not accepting(reply)
    turns = [OFFER, '>' + reply]
    warning, = run(turns, NOTE)[1]['warnings']
    assert warning['kind'] == 'withdrawn' and warning['quote'] == reply
    assert not any(item['at_ms'] == 0 for item in run(turns, '')[1]['left_out'])


@pytest.mark.parametrize('reply', [
    'No, the rate is fine.', 'No; go ahead with the rental.', 'No, not today, book it for June.',
    'No! That works for the crew.', 'No? I accept.', 'No. We will take the canopy.',
])
def test_separate_agreement_keeps_the_offer(reply):
    assert accepting(reply)
    turns = [OFFER, '>' + reply]
    assert not run(turns, NOTE)[1]['warnings']
    assert any(item['quote'] == OFFER for item in run(turns, '')[1]['left_out'])


@pytest.mark.parametrize('after', ['problem', 'worries', 'trouble', 'bother', 'rush', 'hurry',
                                   'objection', 'issue', 'doubt', 'later than noon'])
def test_no_is_not_always_a_refusal(after):
    assert not run([OFFER, f'>No {after}.'], NOTE)[1]['warnings']


@pytest.mark.parametrize('ending,refused', [('we will not pay it', True), ('not a great deal', True),
                                            ('we will pay it', False), ('go ahead', False)])
def test_objection_uses_the_same_agreement_check(ending, refused):
    warnings = run([OFFER, f'>Too high, {ending}.'], NOTE)[1]['warnings']
    assert [w['kind'] for w in warnings] == (['value_rejected'] if refused else [])


def test_promise_after_objection_stays_in_the_same_reply():
    assert run([OFFER, '>Too high. We will not pay it.'], NOTE)[1]['warnings']
    assert not run([OFFER, '>Too high. We will pay it.'], NOTE)[1]['warnings']


@pytest.mark.parametrize('when', ['a week on Tuesday', 'two weeks come Tuesday', 'a fortnight from Tuesday'])
def test_week_offset_on_the_call_weekday(when):
    task = '- [ ] **Otis**: Return the canopy [0:00]'
    assert run([f"I'll return the canopy {when}."], task)[0] == task
    assert run(["I'll return the canopy a week from today."], task)[0] == task + ' (due 2027-06-08)'


@pytest.mark.parametrize('change', ['up from seven hundred to seven sixty dollars', 'down from $820 to $760'])
def test_history_must_preserve_the_order(change):
    turns = [f'The fee is {change}.']
    old = '$700' if change.startswith('up') else '$820'
    assert not run(turns, f'Fee went from {old} to $760 [0:00]')[1]['warnings']
    for wrong in (f'from $760 to {old}', old, f'{old} plus $760'):
        assert run(turns, f'Fee {wrong} [0:00]')[1]['warnings']
