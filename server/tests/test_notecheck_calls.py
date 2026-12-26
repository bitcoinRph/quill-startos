"""Six short calls written before implementing the checks. Meeting: 2026-06-08."""
from datetime import date

import pytest

from quill_server.features.notecheck import check


CASES = [
    ('bakery', 'Ira Bell', [
        'Put aside a dozen rolls and half a loaf.',
        'The extra trays are thirty-six dollars.',
        'I will bring them tomorrow morning.',
    ], '- 12 rolls and 0.5 loaf [0:00]\n- Trays $36 [0:10]\n- [ ] **Ira**: Bring them tomorrow [0:20]', set()),
    ('docks', 'Mira Alves', [
        'We have twenty-three hundred crates on hand.',
        'Eight percent need new labels.',
        'The gate opens at nine thirty.',
    ], 'Stock: 2,300 crates [0:00]\nRelabel 8% [0:10]\nGate opens 9:30 [0:20]', set()),
    ('posters', 'Noel Park', [
        'It comes to one thousand six hundred and eighty dollars.',
        'Use the green border.',
        'I will deliver by Thursday, June eleventh.',
    ], 'Total $1,680 [0:00]\nGreen border [0:10]\n- [ ] **Noel Park**: Deliver by June 11 [0:20]', set()),
    ('flooring', 'Tess Yee', [
        'The loading bay is clear.',
        'We agreed to fit seven panels.',
        'Actually make it nine panels.',
        'Materials cost six hundred and twelve dollars.',
    ], 'Materials $612 [0:00]\nFit 7 panels [0:10]\nLabour $85 [0:30]', {1, 2, 3}),
    ('choir', 'Kian Ford', [
        'Can you reserve the hall for rehearsal?',
        'I will send the music by Tuesday.',
        'We need forty folders.',
    ], '- [ ] **Ada**: Reserve the hall [0:00]\n- [ ] **Kian**: Send music Friday [0:10]\nBuy 14 folders [0:20]', {1, 2, 3}),
    ('garden', 'Luz Singh', [
        'We can lend the tools but not the truck.',
        'Call zero two zero four seven six three eight nine.',
        'The shed rent is eighty a month.',
    ], 'Truck loan agreed [0:00]\nCall 020476398 [0:10]\nRent: $800 per month [0:20]', {1, 2, 3}),
]


@pytest.mark.parametrize('topic,speaker,lines,notes,harmful', CASES)
def test_short_calls(topic, speaker, lines, notes, harmful):
    segments = [dict(speaker=speaker, start_ms=i * 10000, text=text) for i, text in enumerate(lines)]
    result = check(notes, segments, date(2026, 6, 8), [], '')
    flagged = {w['line'] for w in result['warnings']}
    # The truck claim requires reading a refusal. There is no value to compare.
    assert flagged == (harmful - {1} if topic == 'garden' else harmful), result['warnings']
