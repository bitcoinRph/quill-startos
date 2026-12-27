"""An explicit unit resolves some, but not all, ambiguity."""
import pytest

from quill_server.features.notecheck import check, review
from .test_notecheck import BASE, call


@pytest.mark.parametrize('said,yes,no', [
    ('We start at nine thirty pm.', '21:30', '9:30 am'),
    ('We start at half past nine in the morning.', '9:30 AM', '9:30 PM'),
    ('Tomorrow at 9 30 am.', '9:30', '9:30 pm'),
    ('It is four dollars fifty.', '$4.50', '$4'),
    ('Send EUR 40 to the bank.', '€40', '$40'),
    ('The access code is one, two, zero, seven.', '1207', '1217'),
    ('Get a couple of sheets.', '2 sheets', '5 sheets'),
    ('Due by the twenty eighth.', '28th', '29th'),
    ('They need 1.5 million euros.', '€1.5M', '$1.5M'),
    ('It costs two hundred and fifty thousand.', '250K', '50200'),
    ('The club wants one hundred twenty thousand.', '120k', '20100'),
    ('Leave a quarter to six.', '5:45', '6:15'),
    ('Lunch at a quarter past twelve.', '12:15', '12:45'),
    ('Schedule it for eight in the evening.', '20:00', '8 am'),
    ('The visit is at nine a.m.', '9:00', '9 pm'),
    ('See you at 3:30 p.m.', '15:30', '3:30 am'),
    ('Budget $1.5M for this.', '1,500,000', '$1.50'),
    ('Ask for two hundred fifty thousand dollars.', '$250K', '$50,200'),
    ('The form says five hundred and five thousand.', '505k', '5500'),
])
def test_unit_is_part_of_the_value(said, yes, no):
    def warns(value):
        return check('Note: ' + value + ' [0:00]', call(said), BASE, [], '')['warnings']
    assert not warns(yes)
    assert warns(no)


def test_relative_deadline_is_not_a_lower_bound():
    task = '- [ ] **Kim**: Sign [0:00]'
    for words in ('the day after tomorrow', 'in two weeks', 'at the end of the month'):
        md, _ = review(task, call('I will sign ' + words), BASE, [], '', add_dates=True)
        assert '(due ' in md
        md, _ = review(task, call('I will sign not before ' + words), BASE, [], '', add_dates=True)
        assert md == task
