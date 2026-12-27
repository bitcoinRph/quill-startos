"""Contrast pairs: the same made-up conversation, one faithful line and one suspect line."""
import pytest

from quill_server.features.notecheck import review
from .test_notecheck import BASE


def run(words, text='', **opts):
    rows = [dict(start_ms=i*6000, speaker=['Inez Wu', 'Pavel Moss', 'Inez Wu'][i % 3], text=w)
            for i, w in enumerate(words)]
    return review(text, rows, BASE, [], '', **opts)


TASK = '- [ ] **Pavel**: '
ALT = '- [ ] **Inez**: '
SUMMARY = '## Summary\n'
OPEN = '## Open questions\n'
ASK = ['Pavel, could you file the permit for me? I am out.', 'Sure, I will.']
ANSWER = ['Do we need to seal the skylight?', 'Yes, seal it now.', 'Agreed.']
SPLIT = ['I need the sketch tomorrow. The render can wait until Saturday.']
CASES = [
    (['Inventory'], '**Inventory:**', 'Inventory was lost', 'no_source'),
    (['No vote.'], '- None recorded.', '- A motion passed', 'no_source'),
    (['Inez sold eight prints.'], SUMMARY+'Inez sold eight prints.', SUMMARY+'Inez sold nine prints.', 'number_not_said'),
    (['Pavel will host.'], SUMMARY+'Pavel will host.', SUMMARY+'Rory will host.', 'name_not_said'),
    (['Closed on Tuesday.'], SUMMARY+'Closed on Tuesday.', SUMMARY+'Closed on Sunday.', 'date_not_in_line'),
    (['Allow $180 for ink and $240 for paper.'], SUMMARY+'Ink $180\n- Ink $180 [0:00]',
     SUMMARY+'Ink $240\n- Ink $180 [0:00]', 'summary_conflict'),
    (['These grants are in thousands.', 'Thirty six for music.'], 'Music: $36,000 [0:06]', 'Music: $36,000,000 [0:06]', 'number_not_said'),
    (['Booking in July.', 'The twelfth works.'], 'Book July 12 [0:06]', 'Book June 12 [0:06]', 'date_not_in_line'),
    (['Book 90 seats.', 'Actually make it 80 seats.'], 'Initial plan: 90 seats [0:00]', 'Book 90 seats [0:00]', 'changed_after'),
    (['Cap $320.', 'Correction: $275, not $320.'], 'Cap $275 [0:06]', 'Cap $320 [0:00]', 'changed_after'),
    (ASK, TASK+'File permit [0:00]', ALT+'File permit [0:00]', 'owner_unknown'),
    (['I cannot polish the lens.', 'I will polish it.'], TASK+'Polish lens [0:06]', ALT+'Polish lens [0:00]', 'owner_unknown'),
    (SPLIT, ALT+'Sketch tomorrow and render Saturday [0:00]', ALT+'Sketch and render Saturday [0:00]', 'other_date_in_line'),
    (ANSWER, OPEN+'- Should we paint the porch? [0:00]', OPEN+'- Should we seal the skylight? [0:00]', 'settled_question'),
]


@pytest.mark.parametrize('words,good,bad,kind', CASES)
@pytest.mark.parametrize('faithful', [True, False], ids=['right', 'wrong'])
def test_contrasts(words, good, bad, kind, faithful):
    hints = run(words, good if faithful else bad)[1]['warnings']
    assert [w['kind'] for w in hints] == ([] if faithful else [kind])
    if not faithful and kind in {'settled_question', 'other_date_in_line', 'owner_unknown'}:
        assert hints[0]['quote'] == words[int(words in (ASK, ANSWER))]


def test_duplicate_handoff_shows_both_claims_and_response():
    pair = [ALT+'File the permit [0:00]', TASK+'File permit [0:06]']
    w, = run(ASK, '\n'.join(pair))[1]['warnings']
    assert w['line'] == 1 and w['related_line'] == 2 and w['quote'] == ASK[1]


def test_non_claims_even_with_links_and_a_repair():
    assert not run(['Hi'], '# Week 99\n- **Budget 57:** [0:00]\n- No tasks were assigned.',
                   repairs=[dict(line=2, kind='unknown_time', detail='8:45')])[1]['warnings']


@pytest.mark.parametrize('label', ['Old', 'First', 'Proposed', 'Declined'])
def test_past(label):
    assert not run(CASES[8][0], label+' seating: 90 seats [0:00]')[1]['warnings']


def test_no_guess_on_distant_answers_or_two_scales():
    assert not run(ANSWER[:1]+['Moving on.']*4+ANSWER[1:], OPEN+'Seal skylight? [0:00]')[1]['warnings']
    assert run(['In thousands or millions?', 'Forty for rent.'], 'Rent $40,000 [0:06]')[1]['warnings']


@pytest.mark.parametrize('turns', [
    ['Budget $725?','No, that is off the table.'], ['Not $725.'], ['Cost $725, sorry, $640.'],
    ['Put $725 down.', 'Just kidding, cancel that.'], ['Due by Friday.', 'Actually move it to Tuesday.'],
    ['Can you hear my microphone?', 'We won 4 to 2.', 'He is 8 years old.', 'It is 21 degrees out.', 'Half time.'],
])
def test_no_add_for_retired_or_chat(turns):
    items = run(turns, 'Cost $640 [0:00]', digest='- [0:00] Recap')[1]['left_out']
    assert not [x for x in items if not x.get('no_add')]


def test_one_entry_per_fact():
    items = run(['The kiln costs $870.', 'Yes, $870 for the kiln.'])[1]['left_out']
    assert len(items) == 1


@pytest.mark.parametrize('speech', ['I cannot get there before Thursday.', 'Once we are past Thursday.'])
def test_no_lower_bound(speech):
    assert '(due' not in run([speech], ALT+'Travel [0:00]', add_dates=True)[0]


def test_acceptance_sets_date_only_for_that_task():
    turns = ['Pavel, please mail the pattern.', 'You will have it tomorrow.']
    assert run(turns, TASK+'Mail pattern [0:00]', add_dates=True)[0].endswith('(due 2025-12-31)')
    assert '(due' not in run(turns, TASK+'Repair lathe [0:00]', add_dates=True)[0]
