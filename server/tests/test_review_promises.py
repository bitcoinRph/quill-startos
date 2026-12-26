"""Invented contrast pairs. Each date has to belong to the linked task and speaker."""
import pytest

from quill_server.features.notecheck import review


def run(turns, note='', **kw):
    rows = [dict(speaker='Veda' if turn.startswith('>') else 'Rune Dale',
                 start_ms=i * 5000, text=turn.lstrip('>')) for i, turn in enumerate(turns)]
    return review(note, rows, '2027-06-01', [], '', add_dates=True, **kw)


ASK = '>Can you digitize the atlas?'
WHEN = '>Can you digitize the atlas by Thursday?'


@pytest.mark.parametrize('yes,no', [
    (['I can digitize the atlas by Thursday.'], ["I can't digitize the atlas by Thursday."]),
    (["I'm going to digitize the atlas Thursday."], ['I was going to digitize the atlas Thursday.']),
    (['Let me digitize the atlas by Thursday.'], ['Let me know if I should digitize the atlas Thursday.']),
    (['I can digitize the atlas no later than Thursday.'], ['I can digitize the atlas no earlier than Thursday.']),
    (['I will digitize the atlas before the end of Thursday.'], ['I will digitize the atlas before we sail on Thursday.']),
    (['I am going to digitize the atlas by Thursday.'], ['I would have digitized the atlas by Thursday.']),
    (['I’ll digitize the atlas no later than Thursday.'], ['I’ll digitize the atlas every Thursday.']),
    (['I can digitize the atlas Thursday.'], ['I could digitize the atlas Thursday.']),
    (['I will digitize it by Thursday.'], ['I will digitize the almanac by Thursday.']),
    (['Digitize it by Thursday, June third.'], ['Digitize it by Thursday, June third?', '>No.']),
    (['I’ll digitize the atlas Thursday.'], ['>I’ll digitize the atlas Thursday.']),
    (['I will digitize the atlas Thursday.'], ['I digitized the atlas Thursday. I can digitize it again.']),
    ([WHEN, 'I can.'], [WHEN, 'I can if the scanner works.']),
    ([WHEN, 'Yes, I can.'], [WHEN, 'I can digitize the index.']),
    ([ASK, 'Will do, by Thursday.'], [ASK, 'Will do, maybe by Thursday.']),
    ([ASK, 'You’ll have it by Thursday.'], [ASK, 'You’ll have it from Veda by Thursday.']),
    ([ASK, "You'll get it from me by Thursday."], [ASK, "You'll get it from the curator by Thursday."]),
    ([ASK, 'I will have it ready by Thursday.'], [ASK, 'I will have the folio ready by Thursday.']),
    ([ASK, 'I can do that before the end of Thursday.'], [ASK, 'I can do that after Thursday.']),
    ([ASK, 'Will do, no later than Thursday.'], [WHEN, 'Will do, by Friday.']),
    ([ASK, 'Let me do it by Thursday.'], [ASK, 'Let me see if I can by Thursday.']),
    ([ASK, 'I’m going to digitize it by Thursday.'], [ASK, 'I’m going to frame it by Thursday.']),
    ([WHEN, 'Of course.'], [WHEN, 'I can.', 'Actually I cannot.']),
    ([ASK, 'I can digitize the atlas by Thursday.'], [ASK, 'Maybe I can digitize the atlas by Thursday.']),
    (['I can digitize the atlas by Thursday.'], ['I can digitize the atlas by Thursday.', '>Move it to Friday.']),
    (['I can digitize the atlas by Thursday.'], ['I can digitize the atlas for Thursday.']),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_task_date(yes, no, valid):
    note = '- [ ] **Rune**: Digitize the atlas [0:00]'
    assert run(yes if valid else no, note)[0] == note + (' (due 2027-06-03)' if valid else '')


@pytest.mark.parametrize('turns,keep,drop', [
    (['Aim for 27 etchings.', '>How about 34?', 'Agreed.'], '34', '27'),
    (['We need 27 etchings.', '>34 etchings.', 'Agreed.'], '34', '27'),
    (['We need 27 etchings.', '>34?', '34 it is.'], '34', '27'),
    (['We need 27 etchings.', '>Try 34 etchings.', 'Yes, 34 etchings.'], '34', '27'),
    (['We need 27 etchings.', '>Forget the 27 etchings.', 'We need 34 etchings.'], '34', '27'),
    (['We need 27 etchings.', '>Scrap the etchings.', 'We need 34 prints.'], '34', '27'),
    (['We need 13 easels and 27 etchings, sorry, 34 etchings.'], '13 easels', '27'),
    (['We need 27 etchings, sorry, 34 etchings, and 13 easels.'], '13 easels', '27'),
    (['The ink costs $81, not $18, and the resin costs $72.'], '$72', '$18'),
    (['The resin costs $72. The ink costs $81, sorry, $18.'], '$72', '$81'),
    (['The ink costs $81, sorry, $18. The resin costs $72.'], '$72', '$81'),
    (['The ink is $81.', '>No, the ink is $18. The resin costs $72.'], '$72', '$81'),
    (['You have to prime the canvas before we paint.', '>Forget the $81.'], 'prime the canvas', '$81'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_add_quotes(turns, keep, drop, valid):
    items = run(turns, digest='[0:00] Recap')[1]['left_out']
    offered = [item['quote'] for item in items if not item.get('no_add')]
    if valid:
        assert any(keep in quote for quote in offered), items
    else:
        assert not any(drop in quote for quote in offered), items
        assert not any(item['quote'].startswith(('Forget', 'Scrap')) for item in items)


@pytest.mark.parametrize('turns,good,bad', [
    (['We need 27 etchings.', '>34 etchings.', 'Agreed.'], '34 etchings [0:05]', '27 etchings [0:00]'),
    (['27 etchings, no, sorry, 34 etchings.', '>The catalog said 41.', 'The catalog was wrong.'],
     '34 etchings [0:00]', '27 etchings [0:00]'),
    (['The catalog said 41 etchings.', '>No, sorry, 34 etchings.', 'The catalog was wrong.'],
     '34 etchings [0:05]', '41 etchings [0:00]'),
    (['The ink costs $81.', '>Forget the $81.', 'The resin costs $72.'], 'Resin $72 [0:10]', 'Ink $81 [0:00]'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_agreement(turns, good, bad, valid):
    result = run(turns, good if valid else bad)[1]
    assert bool(result['warnings']) is not valid
    if valid:
        assert not [i for i in result['left_out'] if i['detail'] in ('34', '$72')]
