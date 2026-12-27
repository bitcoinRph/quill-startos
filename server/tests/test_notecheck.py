from datetime import date

import pytest

from quill_server.features._note_values import numbers
from quill_server.features.notecheck import check, review
from quill_server.features.actions import parse_item


BASE = date(2025, 12, 30)


def call(*lines):
    return [dict(speaker='Kim Moon', start_ms=i * 10000, text=text) for i, text in enumerate(lines)]


@pytest.mark.parametrize('key,forms', [
    ('2100', ['$2,100', '2100', 'twenty-one hundred', 'two thousand one hundred']),
    ('15', ['fifteen', '15']), ('0.5', ['half', '0.50']), ('12', ['a dozen', '12']),
    ('10', ['10%', 'ten percent']), ('9:30', ['09:30', 'nine thirty']),
    ('300', ['three hundred a month', '$300', '300 a month']),
    ('1.5', ['one and a half percent', '1.5%', 'one point five']),
    ('0031123478', ['zero zero three one one two three four seven eight', '003-112-3478', '0031123478']),
])
def test_one_reading(key, forms):
    for form in forms:
        assert [n.key for n in numbers(form)] == [key]
        assert not check(form + ' [0:00]', call(forms[0]), BASE, [], '')['warnings']


def test_values_nearby_or_elsewhere_and_non_call_sources():
    rows = call('Hi.', 'We need ten boxes.', 'No rush.', 'The total is four hundred dollars.')
    text = '## Totals\n- 10 boxes for $400 [0:00]\n- $401 [0:10]\n- Cost $39 [0:30]\nNo receipt'
    elsewhere, invented, unlinked = check(text, rows, BASE, [], 'My notes: $39')['warnings']
    assert elsewhere == dict(kind='number_elsewhere', line=2, detail='$400', times=[0], at_ms=30000,
                             speaker='Kim Moon', quote=rows[-1]['text'])
    assert invented['kind'] == 'number_not_said' and invented['detail'] == '$401'
    assert unlinked['kind'] == 'no_source' and unlinked['line'] == 5
    assert not check('Code A734K [0:00]', rows, BASE, [], '')['warnings']


def test_same_second_keeps_both_speakers_and_a_correction_has_a_quote():
    rows = call('Order 17 boxes.', 'Get 20 labels.', 'Actually make it 19 boxes.')
    rows[1].update(start_ms=100, speaker='Dan')
    w, = check('Order 17 boxes and 20 labels [0:00]', rows, BASE, [], '')['warnings']
    assert (w['kind'], w['at_ms'], w['quote']) == ('changed_after', 20000, rows[-1]['text'])


@pytest.mark.parametrize('words,due', [
    ('tomorrow', '2025-12-31'), ('Friday', '2026-01-02'), ('Friday, January second', '2026-01-02'),
    ('January 2nd', '2026-01-02'), ('Thursday, January second', None), ('December 29', None),
    ('2025-12-29', None), ('January 39', None), ('Friday or Saturday', None), ('next Friday', None),
])
def test_due_from_exact_task_link_only(words, due):
    line = '- [ ] **Kim**: Deliver [0:10]'
    text, hints = review(line, call('Tomorrow', 'I will deliver by ' + words), BASE, [], '', add_dates=True)
    if due:
        assert text == line + f' (due {due})'
        assert not hints['warnings']
        item = parse_item(text.removeprefix('- [ ] '), False)
        assert item['due'] == due and item['source_ms'] == 10000
    else:
        assert text == line and hints['warnings'][0]['kind'] == 'other_date_in_line'
    assert review(line, call(words, 'No date given.'), BASE, [], '', add_dates=True)[0] == line
    assert review(line, call('', words), BASE, [], '')[0] == line  # editing


def test_uncertain_deadline_and_wrong_day_in_note():
    text = '- [ ] **Kim**: Deliver by Monday [0:00]'
    result, hints = review(text, call('Deliver Friday.'), BASE, [], '', add_dates=True)
    assert result == text and hints['warnings'][0]['kind'] == 'date_not_in_line'
    wednesday = date(2025, 12, 31)
    assert review(text, call('Deliver next Friday.'), wednesday, [], '', add_dates=True)[0] == text


def test_omissions_are_ranked_deduplicated_and_counted():
    rows = call(*(f'{i} units.' for i in range(1, 16)), 'Cost: $730.', 'Cost: $730.', 'I will call the dean.')
    result = check('', rows, BASE, [], '')
    entries = result['left_out']
    assert len(entries) == 12 and result['left_out_more'] == 5
    assert entries[0] == dict(detail='$730', at_ms=150000, speaker='Kim Moon', quote='Cost: $730.', kind='number')
    assert entries[1]['kind'] == 'commitment'
    rows = call('Can you paint the fence?', 'We agreed to close the alley.', 'No red cars.', 'Due by Friday.')
    left = check('Paint the fence', rows, BASE, [], '', digest='[0:20] Red cars forbidden')['left_out']
    assert [(e['at_ms'], e['kind']) for e in left] == [(10000, 'commitment'), (30000, 'deadline'), (20000, 'digest')]


def test_hostile_inputs_and_empty_transcript():
    assert not check('', [], BASE, [], '')['warnings']
    rows = [dict(start_ms=0, speaker=f'Name {i}', text='العربية מלון 日本語') for i in range(200)]
    rows.append(dict(start_ms=1000, speaker='Kim', text='<img src=x> \u202e $123'))
    md = '\n'.join(['a' * 100000, '8' * 100000, '[1:01,' * 20000, ' '.join(f'${i}' for i in range(3000))])
    result = check(md, rows, BASE, [], '')
    assert any(w['detail'] == '$2999' for w in result['warnings'])
    assert check('', rows, BASE, [], '')['left_out'][0]['quote'] == rows[-1]['text']
    task = '- [ ] **Name**: Fix the door [0:00]'
    assert check(task, rows, BASE, [], '')['warnings'][0]['kind'] == 'owner_unknown'
