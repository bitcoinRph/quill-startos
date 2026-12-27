import pytest

from .test_review_evidence import GAP, run


@pytest.mark.parametrize('turns', [
    ['>Can you pack the lanterns by Thursday?', 'I will pack the batteries.'],
    ['>Can you pack the lanterns by Thursday?', 'I can if it stops raining.'],
    ['>Can you pack the lanterns by Thursday?', 'Sure, maybe on Friday.'],
    ['I will pack the lanterns before the festival on Thursday.'],
    ['I will pack the lanterns. I will paint the boat by Thursday.'],
    ['I will pack the lanterns by Thursday.', 'I changed my mind.'],
])
def test_no_borrowed_date(turns):
    task = '- [ ] **Otis**: Pack the lanterns [0:00]'
    assert run(turns, task)[0] == task


def test_revision_with_neighbour_in_same_turn():
    turns = ['The shed costs $710. The fence costs $930.', *GAP, 'The fence was cut to $800.']
    items = run(turns, '')[1]['left_out']
    assert {item['detail'] for item in items} == {'$710', '$800'}
    assert not run(turns, 'Shed $710 [0:00]')[1]['warnings']
    assert run(turns, 'Fence $930 [0:00]')[1]['warnings']


def test_neighbour_of_rejected_price_is_still_true():
    turns = ['The shed costs $710. The fence costs $930.', 'No, the fence is $800.']
    assert not run(turns, 'Shed $710 [0:00]')[1]['warnings']
    assert run(turns, 'Fence $930 [0:00]')[1]['warnings']


def test_standalone_duty_after_split_number_keeps_its_timestamp():
    turns = ['The trail has sixty', 'two bridges. I will count the gates.']
    items = run(turns, '')[1]['left_out']
    assert any('gates' in x['quote'] and x['at_ms'] == 7000 for x in items)
    assert any(x['detail'] == '62' and x['at_ms'] == 0 for x in items)
