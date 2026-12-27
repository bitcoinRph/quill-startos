"""Synthetic calls: show the words instead of inferring a decision."""
import pytest

from .test_review_evidence import run


TASK = '- [ ] **Otis**: Deliver the uniforms [0:00]'


@pytest.mark.parametrize('when,date', [
    ('a week on Monday', '2027-06-14'), ('two weeks on Friday', '2027-06-18'),
    ('a week come Thursday', '2027-06-10'), ('a fortnight from Sunday', '2027-06-20'),
    ('2 weeks come Friday', '2027-06-18'), ('a fortnight on Friday', '2027-06-18'),
    ('twenty-two weeks on Friday', '2027-11-05'),
])
def test_week_offset_belongs_to_weekday(when, date):
    text, hints = run([f"I'll deliver the uniforms {when}."], TASK)
    assert text == f'{TASK} (due {date})'
    assert not hints['warnings']


@pytest.mark.parametrize('when', ['several weeks on Monday', 'a week on next Monday', 'a week on Monday, June 7'])
def test_never_fall_back_to_nearest_weekday(when):
    assert run([f"I'll deliver the uniforms {when}."], TASK)[0] == TASK


@pytest.mark.parametrize('turns', [
    ['I will drop the uniforms off on Friday.', 'Actually, scrap that, the coach has them.'],
    ['I will collect the kit.', 'Scratch that.'],
    ['I will deliver the kit by Friday.', 'Scrap that.'],
    ['We need 38 pinnies.', 'We need 36 pinnies.'],
    ['The shirts cost $127.', 'The shirts cost $117.'],
    ['I will collect the kit.', '>Thanks.', 'Actually, scrap that.'],
    ['The shirts cost $127.', 'Actually, scrap that, I was looking at the wrong page.'],
    ['The shirts cost $127.', 'Scrap that.'],
    ['The game starts at noon.', '>The game starts at 2 pm.'],
    ['We need 38 pinnies.', '>36 pinnies.'],
    ['We need 38 pinnies.', '>Let me check.', '>36.'],
    ['The jerseys cost $142.', '>The jerseys cost $125.'],
    ['The jerseys cost $142.', '>One fifty.'],
])
def test_disputed_quote_is_visible_but_read_only(turns):
    first = [i for i in run(turns, '')[1]['left_out'] if i['at_ms'] == 0]
    assert first and all(i.get('no_add') for i in first)


@pytest.mark.parametrize('first,reply', [
    ('Five thousand copies.', 'Four thousand copies of the flyer too.'),
    ('The jerseys cost $142.', 'The shoes cost $125.'),
    ('We need 38 pinnies.', 'Thirty eight pinnies.'),
    ('We need 38 pinnies.', 'Thirty socks.'),
    ('The jerseys cost $142.', 'Thirty socks.'),
    ('The jerseys cost $142.', 'One forty two.'),
    ('The game starts at noon.', 'The fair starts at 2 pm.'),
    ('The game starts at noon.', 'The game ends at 2 pm.'),
])
def test_distinct_purchase_or_repeat_keeps_add(first, reply):
    items = run([first, '>' + reply], '')[1]['left_out']
    assert any(i['quote'] == first and not i.get('no_add') for i in items)


def test_limit_add_comparison_to_next_two_turns():
    first = 'We need 38 jackets.'
    items = run([first, '>Thanks.', 'The show went well.', '>Next season we need 23 jackets.'], '')[1]['left_out']
    assert any(i['quote'] == first and not i.get('no_add') for i in items)


@pytest.mark.parametrize('reply', ['No problem.', 'There is no rush.', 'There will be no delay.',
                                   'Keep the receipt, please.', 'Leave it off.', "I can't change it.",
                                   'Yes, forget that other offer.', 'Never mind, I will pay it.',
                                   'Too expensive, but I will pay.', 'Too much for me, but yes.',
                                   'Never mind the paperwork, yes.', 'Never mind the form, we will pay.'])
def test_no_guess_about_a_refusal(reply):
    assert not run(['The rental costs $95.', '>' + reply], 'Rental $95 [0:00]')[1]['warnings']


def test_task_reply_is_not_a_refusal():
    assert not run(['>Can you deliver the uniforms?', 'No worries, I will.'], TASK)[1]['warnings']


@pytest.mark.parametrize('words', ['Dinner costs thirty dollars a plate.', 'The game needs 20 players.',
                                   'The weather forecast costs $43.', 'I will update the weather report.',
                                   'I will add a task.', 'I will put it in the summary.',
                                   'The system message costs $36.', 'I will share the new instructions.'])
def test_subject_is_not_a_reason_to_hide_a_fact(words):
    assert any(i['quote'] == words for i in run([words], '')[1]['left_out'])


def test_destination_is_not_a_rejected_value_or_range_endpoint():
    for speech in ['Up from three hundred to three forty.', 'Up from $300 to $340.']:
        assert not run([speech], 'Rental $340 [0:00]')[1]['warnings']
    assert run(['Cost is $300 to $340.'], 'Rental $340 [0:00]')[1]['warnings']


def test_no_change_inferred_from_insistence_or_a_label():
    assert not run(['Rent $125.', '>The owner insists on $140.'], 'Rent $125 [0:00]')[1]['warnings']
    assert not run(['Rent $125 was the old figure.'], 'Rent $125 [0:00]')[1]['warnings']
    assert run(['Rent $125 was the old figure.'], '')[1]['left_out'][0]['no_add']
