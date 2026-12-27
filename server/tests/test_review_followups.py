from playwright.sync_api import expect
import pytest

from .test_check_signals import ASK, ALT, TASK, OPEN, run
from quill_server.features.notecheck import check
from .test_notecheck import BASE
from .test_note_review import WORDS
from quill_server.util import iso
from .test_rendered_review import screen, btn  # noqa: F401


@pytest.mark.parametrize('turns', [
    ['I will order 48 lamps.', 'Make that 32 lamps.'],
    ['Set the retainer at $620.', 'Scratch that, the retainer is $590.'],
    ['The retainer is $620.', 'That is $620.', 'No, only $590.'],
    ['The retainer is $620.', 'We have a printer too.', 'We withdrew the $620 retainer.'],
    ['Can you book the hall by Friday?', 'Move the deadline to Saturday instead.'],
    ['Bring 48 lamps.', 'No lamps after all.'],
    ['The retainer is $620. Wait, I meant $590.'],
    ['I will get 48 lamps. Actually cancel that.'],
])
def test_previous_offer_never_returns_through_another_card(turns):
    items = run(turns, digest='\n'.join(['[0:00] Missing detail', '[0:06] Missing detail']))[1]['left_out']
    for item in items:
        if not item.get('no_add'):
            assert not any(x in item['quote'] for x in ('48', '620', 'Friday')), item


def test_decline_by_the_addressee():
    hints = run([ASK[0], 'No, I can’t.'], TASK+'File permit [0:00]')[1]['warnings']
    assert any(w['kind']=='owner_unknown' and w['speaker']=='Pavel Moss' for w in hints)


def test_summary_swaps_known_participants():
    text = '## Summary\nPavel will file the permit.\n## Tasks\n- Inez will file the permit [0:00]'
    warning, = run(['I will file the permit.', 'Thanks!'], text)[1]['warnings']
    assert warning['kind'] == 'summary_conflict' and warning['related_line'] == 4


def test_unrelated_promise_is_not_the_acceptance():
    turns = ['Can you mail the permit?', 'I will buy stamps on Tuesday.']
    assert '(due' not in run(turns, TASK+'Mail permit [0:00]', add_dates=True)[0]


def test_handoff_after_an_initial_promise():
    turns = ['I will file the permit.', 'Thanks.', 'Actually, Pavel, can you file the permit?', 'Yes, I will.']
    rows = [dict(speaker=['Inez Wu','Pavel Moss'][i%2], start_ms=6000*i, text=t) for i,t in enumerate(turns)]
    text = ALT+'File permit [0:00]\n'+TASK+'File permit [0:18]'
    w, = check(text, rows, BASE, [], '')['warnings']
    assert w['line'] == 1 and w['related_line'] == 2


def test_failed_interruption_keeps_retry(screen):
    page, _, state, *_ = screen()
    mid = state.meetings.create('Trial run', 'import')['id']
    state.meetings.replace_segments(mid, [dict(speaker=s, start_ms=a, end_ms=b, text=t) for s,a,b,t in WORDS])
    state.meetings.complete(mid, engine='fake', model='fixture')
    state.db.execute("INSERT INTO note_jobs(meeting_id,state,since,resumed,reason) VALUES (?,'failed',?,1,'interrupted')", (mid, iso()))
    page.evaluate("id => location.hash='#/meeting/'+id", mid)
    expect(page.locator('.notes-body')).to_contain_text('interrupted')
    btn(page, 'Try again').click()
    expect(page.locator('.draft-review')).to_be_visible()


def test_no_interpreting_a_different_or_tentative_answer_as_a_decision():
    for response in ['Yes, paint the railings.', 'Maybe we should seal it.', 'We could seal the hatch.']:
        hints = run(['Should we seal the hatch?', response, 'Okay.'], OPEN+'Seal hatch? [0:00]')[1]
        assert not hints['warnings']


def test_comparison_has_both_claims_and_deciding_quote(screen):
    rows = [dict(speaker=name, text=words, start_ms=6000*i, end_ms=6000*i+4000)
            for i, (name, words) in enumerate(zip(['Inez Wu','Pavel Moss'], ASK))]
    page, *_ = screen(rows=rows, text=ALT+'File permit [0:00]\n'+TASK+'File the permit [0:06]')
    reason = page.locator('.review-reason:visible')
    expect(reason).to_contain_text('line 2')
    expect(reason).to_contain_text('Pavel')
    expect(reason).to_contain_text(ASK[1])


def test_css_zoom_play_tools_and_save(screen):
    page, *_ = screen(text='## Supplies\n' + '- Pack tiles [0:06]\n- Check crates [0:09]\n'*12 + '- Buy 33 bags [0:06]', audio=True)
    page.set_viewport_size(dict(width=390, height=664))
    page.evaluate("document.documentElement.style.zoom = '200%'")
    height, fixed, full = page.evaluate('''() => {
      const box = sel => document.querySelector(sel).getBoundingClientRect()
      const y=box('.review-nav').bottom, end=box('.mplayer').top
      return [innerHeight, innerHeight-end+y, [...document.querySelectorAll('li.review-line')].filter(e=>{
        const r=e.getBoundingClientRect(); return r.top>=y && r.bottom<=Math.min(end,innerHeight)
      }).length]
    }''')
    print('CSS zoom', height, fixed, full)
    assert 0 < fixed <= height * .35 and full >= 2
    for label in ['Play', 'Back to meetings', 'Go to save options', 'Next to check']:
        expect(btn(page, label)).to_be_in_viewport(ratio=1)
    btn(page, 'Play').click()
    btn(page, 'Pause').click()
    btn(page, 'Meeting tools and sections').click()
    expect(btn(page, 'Edit as text')).to_be_in_viewport(ratio=1)
    btn(page, 'Go to save options').click()
    expect(page.get_by_role('button', name='Save reviewed notes')).to_be_in_viewport(ratio=1)
