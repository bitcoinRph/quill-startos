"""Matched positive and negative controls, independent of saved model drafts."""
import pytest

from quill_server.features.notecheck import review


def run(turns, note):
    rows = [dict(speaker='Nell' if t.startswith('>') else 'Otis', text=t.lstrip('>'), start_ms=i*7000)
            for i, t in enumerate(turns)]
    return review(note, rows, '2027-06-01', [], '', add_dates=True)


@pytest.mark.parametrize('right,wrong,date', [
    (["I'll mend the sail by Thursday."], ["I mended it Thursday. I'll mend the sail again."], '2027-06-03'),
    (['I will mend the sail Thursday the tenth.'], ['I will mend the sail on Tuesday.'], '2027-06-10'),
    (['>Could you mend the sail by Thursday?', 'Yes.'], ['>Could you mend the sail by Thursday?', 'I cannot.'], '2027-06-03'),
    (['>Please mend the sail by Thursday.', 'Sure.'], ['>Please mend the sail by Thursday.', 'Maybe.'], '2027-06-03'),
    (["I'll mend the sail tomorrow."], ["I'll mend the sail for the race on Thursday."], '2027-06-02'),
    (["I'll mend the sail on Thursday."], ["I'll mend the net on Thursday. I'll mend the sail too."], '2027-06-03'),
    (['I will mend the sail on June 10.'], ["I'll mend the sail, not this Thursday, the one after."], '2027-06-10'),
    (['I will mend the sail today.'], ['I will mend the sail by Thursday.', "Actually I won't be able to."], '2027-06-01'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_authority(right, wrong, date, valid):
    line = '- [ ] **Otis**: Mend the sail [0:00]'
    assert run(right if valid else wrong, line)[0] == line + (f' (due {date})' if valid else '')


@pytest.mark.parametrize('speech,note,missing,unsafe', [
    (['The mower costs $840. The rake is $42.', 'No, the rake costs $36.'], 'Rake $36 [0:07]', 'mower', '$42'),
    (['Seeds $260.', 'Mulch $260.'], 'Seeds $260 [0:00]', 'Mulch', 'Seeds'),
    (['The orchard yielded twelve thousand.', 'Not eighty.'], '', 'twelve thousand', 'eighty'),
    (['Please consult your arborist.', 'Can you hear us?'], '', 'arborist', 'hear us'),
    (['The levy is $87, sorry, $78. I will prune the pear tree.'], '', 'prune', '$87'),
    (['I must call the nursery.', 'The weather is sunny.'], '', 'nursery', 'sunny'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_recovery(speech, note, missing, unsafe, valid):
    items = run(speech, note)[1]['left_out']
    offered = ' '.join(item['quote'] for item in items if not item.get('no_add'))
    if valid:
        assert missing in offered
    else:
        assert unsafe not in offered


GAP = ['Now for introductions.'] * 20


@pytest.mark.parametrize('speech,right,wrong', [
    (['The rope is $96.', 'That was the old plan. It costs $84.'], 'Rope $84 [0:07]', 'Rope $96 [0:00]'),
    (['The tent fee is $74.', 'Not $47. The email was wrong.'], 'Fee $74 [0:00]', 'Fee $47 [0:00]'),
    (['Pack 76 pegs, no, sorry, 67 pegs.'], '67 pegs [0:00]', '76 pegs [0:00]'),
    (['Three in four hiked.'], '75% hiked [0:00]', '25% hiked [0:00]'),
    (['Between six and nine thousand hikers.'], '6000 to 9000 hikers [0:00]', '6000 to 8000 hikers [0:00]'),
    (['The total was sixty', 'two hundred dollars.'], '$6200 [0:00]', '$7200 [0:00]'),
    (['Figures are in millions.', 'Next slide.', 'Trails: three.'], 'Trails 3M [0:14]', 'Trails 3K [0:14]'),
    *[(['Trail fund $860.', *GAP, revision], 'Initial trail fund $860 [0:00]', 'Trail fund $860 [0:00]')
      for revision in ['Trail fund is now $810.', 'Trail fund: make it $810.', 'Trail fund: not $860 but $810.',
                       'Trail fund $810 instead of $860.']],
    (['The hike starts June 10.', *GAP, 'Push the hike to June 17.'], 'Hike June 17 [2:27]', 'Hike June 10 [0:00]'),
])
@pytest.mark.parametrize('valid', [True, False], ids=['right', 'wrong'])
def test_readings(speech, right, wrong, valid):
    warnings = run(speech, right if valid else wrong)[1]['warnings']
    assert bool(warnings) is not valid
