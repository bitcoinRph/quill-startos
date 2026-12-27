"""Exercise the rendered review with local fixtures and the normal draft API."""
import wave

from playwright.sync_api import expect

from .test_rendered_review import HOSTILE, btn, saved, screen  # noqa: F401
from .test_review_screen import shot, ui  # noqa: F401


LABEL = 'Said right after'


def turn(ms, who, text):
    return dict(start_ms=ms, end_ms=ms+450, speaker=who, text=text)


def test_source_switch_edit_and_literal_unicode(screen):
    value = '🚲 <b>Rent</b> is $96.'
    rows = [turn(0, 'Ray', 'Map ready.'), turn(6000, 'Pip', 'Coffee.'), turn(6000, 'Cal', 'Rent is $84.'),
            turn(7000, HOSTILE, '🛠 Tools. ' * 26 + value + ' Bring the lock.'), turn(8000, 'Cal', 'Looking into it.')]
    page, *_ = screen(rows=rows, text='- Rent $84 [0:00, 0:06]')
    row = page.locator('.review-line')
    context = row.locator('.review-context')
    for words in (value, HOSTILE, 'Cal', 'Looking into it.'):
        expect(context).to_contain_text(words)
    expect(context).not_to_contain_text('Tools')
    expect(context.locator('b, img, a, script, button, [tabindex]')).to_have_count(0)
    claim = row.locator('.review-claim')
    claim.click()
    expect(context).to_be_hidden()
    expect(row.get_by_role('region')).to_contain_text('Bring the lock.')
    assert row.inner_text().count(value) == 1
    btn(row, 'Show source at 0:00').click()
    expect(row.get_by_role('region')).to_contain_text('Map ready.')
    btn(row, 'Show source at 0:00').click()
    expect(context).to_be_visible()
    btn(row, 'Edit').click()
    field = page.get_by_label('Edit line 1')
    field.fill('Rent $96')
    expect(context).to_be_hidden()
    field.press('Enter')
    saved(page)
    expect(context).to_be_hidden()
    page.reload()
    expect(claim).to_contain_text('$96')
    expect(context).to_be_hidden()


def test_transcript_arriving_after_draft_and_stale_draft(screen):
    rows = [turn(0, 'Jo', 'Visit Monday.'), turn(2000, 'Vi', 'Wednesday?')]
    page, mid, state, *_ = screen(rows=rows, text='Visit Monday [0:00]')
    held = []
    page.route('**/transcript?*', lambda route: held.append(route), times=1)
    with page.expect_request('**/transcript?*'):
        page.reload()
    expect(page.locator('.review-claim')).to_be_visible()
    held[0].continue_()
    expect(page.locator('.review-context')).to_contain_text('Wednesday?')
    state.meetings.replace_segments(mid, [rows[0], turn(2000, 'Vi', 'Saturday.')])
    page.reload()
    expect(page.get_by_text('This draft is out of date.', exact=False)).to_be_visible()
    expect(page.locator('.review-context')).to_have_count(0)


def test_mark_and_source_do_not_repeat_dialogue(screen):
    rows = [turn(0, 'Ada', 'Pack 14 lamps.'), turn(2000, 'Bo', 'Nine?'), turn(4000, 'Ada', 'Nine.')]
    page, *_ = screen(rows=rows, text='- Pack 14 lamps [0:00]')
    row = page.locator('.needs-check')
    expect(row).to_have_count(1)
    for _ in range(3):
        assert all(row.inner_text().count(t['text']) == 1 for t in rows[1:])
        row.locator('.review-claim').click()


def test_partial_overlap_keeps_the_response_beyond_the_source_window(screen):
    rows = [turn(0, 'Ada', 'Pack 14 lamps.'), turn(1000, 'Bo', 'Crate full.'),
            turn(2000, 'Bo', 'Nine?'), turn(4000, 'Ada', 'Nine.')]
    page, *_ = screen(rows=rows, text='- Pack 14 lamps [0:00]')
    row = page.locator('.needs-check')
    expect(row).to_contain_text('Nine.')
    for _ in range(2):
        assert all(row.inner_text().count(t['text']) == 1 for t in rows[1:])
        row.locator('.review-claim').click()


def test_read_and_tab_through_draft(ui):
    page, c, state, _ = ui
    rows, notes = [], []
    for i in range(30):
        t = 3*i
        claim = ('Inspect the footpath.', 'Sweep the shelter.', 'Take 12 stakes.')[i % 3]
        notes.append(f'- {claim} [{t//60}:{t%60:02}]')
        rows.append(turn(t*1000, 'Reed', claim))
        if i % 3 == 2:
            rows.extend([turn(t*1000+1000, 'Fay', 'We have sixteen stakes.'),
                         turn(t*1000+2000, 'Reed', 'I can carry those.')])
    mid = state.meetings.create('Trail crew rota', 'import')['id']
    state.meetings.replace_segments(mid, rows)
    state.meetings.complete(mid, engine='fake', model='fixture')
    folder = state.meetings.session_path(state.meetings.require(mid))
    with wave.open(str(folder / 'fixture.wav'), 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', ''))
        wav.writeframes(bytes(16000 * 2 * 90))
    state.meetings.add_uploaded_track(mid, 'u1', 'Reed', 'fixture.wav')
    state.meetings.save_notes(mid, '\n'.join(notes), 'agent')
    page.goto(f'{c.base_url}/#/meetings/{mid}')
    lines = page.locator('.review-line')
    expect(lines).to_have_count(30)
    expect(page.get_by_text(LABEL, exact=True)).to_have_count(10)
    expect(btn(page, 'Next to check')).to_be_disabled()
    expect(btn(page, 'Save reviewed notes')).to_be_enabled()
    expect(page.locator('.needs-check')).to_have_count(0)
    assert page.locator('.review-lines').aria_snapshot().count(LABEL) == 10
    lines.first.locator('.review-claim').focus()
    for i in range(30):
        row = lines.nth(i)
        row.evaluate("el => el.scrollIntoView({block: 'center'})")
        assert row.evaluate('''el => {
            const r = el.getBoundingClientRect()
            const rect = sel => document.querySelector(sel).getBoundingClientRect()
            return r.top >= rect('.review-nav').bottom && r.bottom <= rect('.mplayer').top &&
                [r.top+2, r.bottom-2].every(y => el.contains(document.elementFromPoint(r.x+r.width/2, y)))
        }'''), i
        if i in (2, 14, 29):
            shot(page, f'context-{i+1}', row)
        for selector in ('.review-claim', '.cite', '.btn.sm'):
            expect(row.locator(selector)).to_be_focused()
            page.keyboard.press('Tab')
