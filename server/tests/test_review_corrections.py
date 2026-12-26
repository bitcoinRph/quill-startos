import pytest

from quill_server.features.notecheck import check, review
from .test_notecheck import BASE, call


def left(rows, text='', **kw):
    return check(text, rows, BASE, [], '', **kw)['left_out']


def test_revised_target_including_a_digest_and_repeat():
    rows = call('Aim for fewer than ten missed calls a month.',
                "Let's say under fifteen. Ten is optimistic.", 'Under fifteen it is.')
    assert left(rows[:1])[0]['detail'] == '10'
    assert not left(rows, 'Under 15 [0:20]', digest='[0:00] Ten calls per month')
    item, = left(rows)
    assert item['detail'] == '15' and item['at_ms'] in (10000, 20000)
    assert not left(call('We need 14 seats.', 'Actually make that 18 seats.'), '18 seats [0:10]')
    item, = left(call('Budget $440.', 'Correction, $380 instead.'))
    assert item['detail'] == '$380'


def test_two_possible_numbers_stay_together():
    item, = left(call('Order twelve chairs.', 'Maybe sixteen chairs?'))
    assert item['earlier']['at_ms'] == 0 and item['at_ms'] == 10000
    assert len(left(call('Order twelve chairs.', 'Order sixteen tables.'))) == 2


def test_an_unrelated_scheduling_question_does_not_supersede_the_agreement():
    rows = call('Fewer than ten missed calls a month.', "Let's say under fifteen. Ten is optimistic.",
                'Under fifteen it is. Shall we talk again after the first week?', 'Monday the nineteenth at nine?')
    assert [x['detail'] for x in left(rows) if x['at_ms'] <= 20000] == ['15']
    assert not [x for x in left(rows, 'Under 15 [0:20]') if x.get('earlier') or x['at_ms'] <= 20000]


@pytest.mark.parametrize('speech,good,bad', [
    ('About half of them.', '50%', '40%'), ('Three quarters voted.', '75 percent', '3%'),
    ('Half are booked.', '50 per cent', '0.5%'), ('0.75 percent', '0.75%', 'three quarters'),
    ('One fifth of sales', '20%', '5%'), ('Three out of four', '75%', '25%'),
    ('Fifty percent of our time.', 'one half', 'one quarter'), ('75%', '3/4', '1/4'),
    ('At five to six.', '5:55', '6:05'), ('at twenty minutes to eight pm', '19:40', '7:40 am'),
    ('ten to noon', '11:50 am', '11:50 pm'), ('at midnight', '00:00', 'noon'),
    ('fifteen minutes to twelve pm', '11:45 am', '11:45 pm'),
    ('five to 12 a.m.', '23:55', '11:55 am'), ('ten till midnight', '23:50', '11:50 am'),
    ('at noon', '12 pm', 'midnight'), ('at 15 to 4', '3:45', '4:15'),
    ('Budget thirty five k.', '$35000', '$35'), ('Two point five K', '2500', '2.5'),
    ('a week from today', 'January 6', 'today'), ('two weeks from today', 'January 13', 'today'),
])
def test_equivalent_words(speech, good, bad):
    for form, warning in [(good, False), (bad, True)]:
        assert bool(check(form + ' [0:00]', call(speech), BASE, [], '')['warnings']) == warning, form


@pytest.mark.parametrize('earliest', ['not before', 'not  before', 'no earlier than', 'not until', 'no sooner than'])
def test_lower_bound_is_not_a_deadline(earliest):
    line = '- [ ] **Kim**: Ship [0:00]'
    assert review(line, call('Ship ' + earliest + ' Wednesday'), BASE, [], '', add_dates=True)[0] == line
    assert review(line, call('Ship a week from today'), BASE, [], '', add_dates=True)[0].endswith('(due 2026-01-06)')
