"""One careful and one careless note per utterance, fixed before changing the reader."""
import pytest

from quill_server.features.notecheck import check, review
from .test_notecheck import BASE, call


PAIRS = [
    ('Insurance covers two hundred sixty thousand dollars.', '$260,000', '$60,200'),
    ('We sold one hundred and thirty thousand tickets.', '130,000', '30,100'),
    ('Reserve three hundred forty five thousand gallons.', '345000', '45300'),
    ('That leaves two million six hundred and ten thousand.', '2610000', '2010600'),
    ('It costs two fifty.', '$2.50', '$25'),
    ('Allow two fifty for transport.', '250', '50'),
    ('Meet at two fifty.', '2:50', '2:15'),
    ('Tag says forty nine ninety five.', '$49.95', '$49.50'),
    ('Stock is forty nine ninety five.', '4995', '499'),
    ('Started in nineteen ninety nine.', '1999', '1990'),
    ('Each pack is nineteen ninety nine.', '19.99', '19'),
    ('Expect fifteen guests.', '15', '50'),
    ('Invest one point five million.', '$1.5M', '15 million'),
    ('The award is 1.5 million.', '1500000', '1.5'),
    ('The estimate is $25k.', '25000', '25'),
    ('A quarter million, or $250K.', '250k', '$25k'),
    ('Budget twenty five thousand.', '25k', '250K'),
    ('Invoice is six hundred dollars.', '600', '60'),
    ('We budgeted $600.', '$600', '$900'),
    ('Unlock at nine.', '9:00', '9:05'),
    ('Show up half past ten.', '10:30', '10:15'),
    ('Depart quarter to one.', '12:45', '1:45'),
    ('Conference at 9 30 am.', '9:30 am', '9:03 am'),
    ('Start at nine oh five.', '09:05', '9:50'),
    ('Call six one seven, five five five, zero one nine two.', '(617) 555-0192', '6175550193'),
    ('Pin zero eight ... three one ... seven two.', '083172', '83172'),
    ('Code is eighty two, fourteen, twenty six.', '821426', '821427'),
    ('Dial 212, 555, 0101.', '212-555-0101', '212-555-1001'),
    ('Inspect it twice.', '2 times', '3 times'),
    ('Use a third of the mix.', '1/3', '1/2'),
    ('Bring a couple of chairs.', '2 chairs', '4 chairs'),
    ('A scoop is three dollars and seven cents.', '$3.07', '$3.70'),
    ('It costs ninety five cents.', '$0.95', '$95'),
    ('They want $12 and 40 cents.', '$12.40', '$12'),
    ('Bring it by the eighth.', 'the 8th', 'the 9th'),
    ('Ship on the twenty-first.', 'on the 21st', 'on the 20th'),
    ('Call the day after tomorrow.', 'January 1', 'tomorrow'),
    ('Due at the end of the month.', 'December 31', 'December 30'),
    ("Close on New Year's Eve.", 'December 31', 'January 1'),
    ('Return in two weeks.', 'January 13', 'January 6'),
    ('The ticket is 40 euros.', '€40', '$40'),
    ('We charge £70.', '70 pounds', '€70'),
]


@pytest.mark.parametrize('spoken,good,bad', PAIRS)
@pytest.mark.parametrize('warn', [False, True], ids=['quiet', 'warn'])
def test_readings(spoken, good, bad, warn):
    result = check('Note: ' + (bad if warn else good) + ' [0:00]', call(spoken), BASE, [], '')
    assert bool(result['warnings']) is warn, result


@pytest.mark.parametrize('words', ['She is away until Monday, I will send it after that.',
                                   'I will send it after Friday.', 'Not before January 6.'])
def test_earliest_is_not_due(words):
    task = '- [ ] **Kim**: Send it [0:00]'
    assert review(task, call(words), BASE, [], '', add_dates=True)[0] == task


def test_only_show_the_words_in_the_quote():
    rows = call('It costs two fifty.', 'Budget: two hundred and fifty thousand dollars.',
                'I have about thirty minutes.', 'Two problems then.')
    a, b = check('', rows, BASE, [], '')['left_out']
    assert a['detail'] == a['said'] == 'two fifty'
    assert b['detail'] == '$250,000' and b['said'] == 'two hundred and fifty thousand dollars'
    assert all(item['said'] in item['quote'] for item in (a, b))
