"""Review the same private draft on both layouts, with real API calls and no model."""
import re
import wave
from time import perf_counter

import pytest
from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from .bot.botkit import chromium_path
from .conftest import ADMIN
from .test_note_review import Effects, running


HOSTILE = '<img src=x onerror=alert(1)> [try](javascript:alert(2)) **Zed**'
ROWS = [dict(start_ms=6000, end_ms=8000, speaker='Jo ' + HOSTILE, text='Jo paid fifteen dollars on Monday. ' + HOSTILE),
        dict(start_ms=9000, end_ms=10000, speaker='Lin', text='The price includes tax.'),
        dict(start_ms=11000, end_ms=12000, speaker='Jo', text='Yes, it does.'),
        dict(start_ms=13000, end_ms=14000, speaker='Lin', text='The deposit costs two fifty.')]
# Jo and Jo <...> are deliberately distinct; only Lin has a unique first name.
TEXT = '## Costs\n\n- Jo paid $50 on Monday [0:06]\n- Tax was $70 [0:09]\n- [ ] **Lin**: Check invoice [0:11]'


@pytest.fixture
def screen(tmp_path):
    with running(tmp_path, Effects()) as (c, s), sync_playwright() as pw:
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())

        def open_page(width=390, *, audio=False, rows=ROWS, text=TEXT):
            # The supplied transcript is final; don't run voice identification on the silent fixture.
            mid = s.meetings.create(HOSTILE, 'import')['id']
            s.meetings.replace_segments(mid, rows)
            s.meetings.complete(mid, engine='fake', model='fixture')
            if audio:
                folder = s.meetings.session_path(s.meetings.require(mid))
                with wave.open(str(folder / 'fixture.wav'), 'wb') as wav:
                    wav.setparams((1, 2, 16000, 0, 'NONE', ''))
                    wav.writeframes(bytes(16000 * 2 * 20))
                s.meetings.add_uploaded_track(mid, 'u1', 'Jo', 'fixture.wav')
            s.meetings.save_notes(mid, text, 'agent', title=HOSTILE)
            page = browser.new_page(service_workers='block', viewport={'width': width, 'height': 844},
                                    reduced_motion='reduce', color_scheme='dark' if width == 390 else 'light')
            page.set_default_timeout(5000)
            msgs = []
            page.on('console', lambda msg: msgs.append(msg.text))
            page.on('pageerror', lambda error: pytest.fail(error.name))
            assert page.request.post(str(c.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
            started = perf_counter()
            page.goto(f'{c.base_url}/#/meetings/{mid}')
            page.get_by_role('button', name='Next to check').wait_for()
            elapsed = perf_counter() - started
            return page, mid, s, msgs, elapsed

        yield open_page
        browser.close()


def saved(page):
    expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()


def btn(page, label):
    return page.get_by_role('button', name=label, exact=True)


@pytest.mark.parametrize('width', [390, 1280])
def test_inline_evidence_edit_focus_shortcuts_and_hostile_text(screen, width):
    page, mid, state, msgs, _ = screen(width)
    panel = page.locator('.draft-review')
    expect(panel).to_contain_text('2 of 3 lines need a look.')
    expect(panel.get_by_role('heading', name='Costs')).to_be_visible()
    expect(panel.get_by_role('listitem')).to_have_count(3)
    expect(panel.get_by_text('☐')).to_be_visible()
    expect(btn(page, 'Save reviewed notes (2 lines not yet looked at)')).to_be_enabled()
    expect(page.get_by_label('Suggested title', exact=True)).to_have_value(HOSTILE)
    for label in ('Share', 'Follow-up', 'Send'):
        expect(btn(page, label)).to_be_visible()
    next_mark = btn(page, 'Next to check')
    next_mark.press('Enter')
    row = panel.locator('[data-line="3"]')
    expect(row).to_contain_text('Check this line')
    expect(row).to_contain_text('I couldn’t find $50')
    expect(row.locator('.review-claim')).to_be_focused()
    source = row.get_by_role('region')
    expect(source.locator(':scope > div')).to_have_count(3)
    for line in ROWS[:3]:
        expect(source).to_contain_text(line['text'])
        expect(source).to_contain_text(line['speaker'])
    expect(source).not_to_contain_text(ROWS[3]['text'])
    for word in ('Jo', 'Monday', 'fifteen'):
        expect(source.locator('mark').filter(has_text=word).first).to_be_visible()
    expect(row.locator('.review-claim mark').filter(has_text='$50')).to_be_visible()
    expect(panel.locator('img, script, a, [onclick]')).to_have_count(0)
    expect(btn(panel, 'Play')).to_have_count(0)
    expect(panel.get_by_role('button', name=re.compile('Play from'))).to_have_count(0)
    next_mark.press('Space')
    expect(panel.get_by_role('region', name='Source for line 4')).to_be_visible()
    btn(row, 'Show source at 0:06').click()
    expect(source).to_be_visible()
    btn(row, 'Edit').click()
    field = page.get_by_label('Edit line 3')
    expect(field).to_have_value('Jo paid $50 on Monday')
    field.fill('Jo paid $15 on Monday')
    field.press('Enter')
    saved(page)
    expect(row.locator('.review-claim')).to_be_focused()
    expect(row).not_to_contain_text('Check this line')
    expect(panel).to_contain_text('1 line needs a look.')
    assert 'Jo paid $15 on Monday [0:06]' in state.meetings.note_draft(mid)['markdown']
    expect(btn(page, 'Save reviewed notes (1 line not yet looked at)')).to_be_enabled()
    if width == 390:
        assert panel.locator('button:visible').evaluate_all('(bs) => bs.every(b => b.offsetHeight >= 44 && b.offsetWidth >= 44)')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert HOSTILE not in str(msgs)
    assert 'paid' not in page.url + str(msgs) + page.evaluate('JSON.stringify([localStorage,sessionStorage])')
    assert page.get_by_role('tab', name='Notes', exact=True).get_attribute('aria-selected') == 'true'


def test_check_reopen_switch_modes_cancel_delete_and_undo(screen):
    page, mid, s, _, _ = screen()
    row = page.locator('.review-line[data-line="3"]')
    btn(row, 'It’s right, keep it').click()
    saved(page)
    page.reload()
    expect(btn(row, 'Check again')).to_be_visible()
    btn(row, 'Edit').click()
    field = page.get_by_label('Edit line 3')
    field.fill('Changed amount $55 [0:06]')
    btn(page, 'Edit as text').click()
    box = page.get_by_role('textbox', name='AI draft')
    expect(box).to_have_value(re.compile('Changed amount'))
    saved(page)
    box.fill('## New\n' + box.input_value())
    btn(page, 'View notes').click()
    saved(page)
    moved = page.locator('.review-line[data-line="4"]')
    expect(moved).to_contain_text('Check this line')
    btn(moved, 'Edit').click()
    field = page.get_by_label('Edit line 4')
    field.fill('Mistake [0:06]')
    saved(page)
    expect(field).to_be_focused()
    field.press('Escape')
    saved(page)
    expect(moved).to_contain_text('Changed amount')
    btn(moved, 'Edit').click()
    btn(page, 'Delete line').click()
    saved(page)
    expect(moved).to_contain_text('Tax was')
    btn(page, 'Undo').click()
    saved(page)
    expect(moved).to_contain_text('Changed amount')
    s.meetings.replace_segments(mid, ROWS[1:])
    page.reload()
    expect(page.get_by_text('This draft is out of date.', exact=False)).to_be_visible()
    expect(btn(moved, 'Edit')).to_be_disabled()
    expect(btn(moved, 'It’s right, keep it')).to_be_disabled()
    expect(page.get_by_role('button', name='Save reviewed notes')).to_be_disabled()


def test_play_and_add_exact_quoted_speech_even_when_reading_is_ambiguous(screen):
    page, mid, state, _, _ = screen(audio=True)
    btn(page, 'Show source at 0:06').click()
    btn(page, 'Play from 0:03').click()
    expect(page.get_by_role('button', name='Pause')).to_be_visible()
    expect(page.locator('audio')).to_have_js_property('paused', False)
    assert 3 <= page.locator('audio').evaluate('el => el.currentTime') < 5
    expect(page.get_by_role('tab', name='Notes', exact=True)).to_have_attribute('aria-selected', 'true')
    page.get_by_role('button', name=re.compile('things were said')).click()
    left = page.get_by_role('article').filter(has_text='two fifty')
    expect(left).to_contain_text('Lin')
    expect(left).not_to_contain_text('$250')
    btn(left, 'Play from 0:10').click()
    expect(page.get_by_role('slider', name='Seek audio')).to_have_value(re.compile('1[01]...'))
    btn(left, 'Add').click()
    saved(page)
    draft = state.meetings.note_draft(mid)
    assert '- Lin: "The deposit costs two fifty." [0:00:13]' in draft['markdown']
    expect(left).to_have_count(0)
    page.get_by_role('button', name='Save reviewed notes').click()
    expect(page.locator('.draft-review')).to_have_count(0)
    assert state.meetings.require(mid)['ai_notes_md'] == draft['markdown']


def test_correcting_a_task_owner_needs_no_markdown(screen):
    page, mid, state, _, _ = screen(text='- [ ] **Pat**: Ask about tax [0:09]')
    btn(page, 'Edit').click()
    field = page.get_by_label('Edit line 1')
    expect(field).to_have_value('Pat: Ask about tax')
    field.fill('Lin: Ask about tax')
    field.press('Enter')
    saved(page)
    draft = state.meetings.note_draft(mid)
    assert draft['markdown'] == '- [ ] **Lin**: Ask about tax [0:09]'
    assert not draft['warnings']


def test_focus_stays_at_next_omission_after_add(screen):
    page, _, _, _, _ = screen(text='- Tax is included [0:09]')
    page.get_by_role('button', name=re.compile('things were said')).click()
    cards = page.get_by_role('article')
    btn(cards.first, 'Add').click()
    saved(page)
    expect(btn(cards.first, 'Add')).to_be_focused()


def test_template_survives_repaint_and_replacement(screen):
    page, _, _, _, _ = screen(rows=[dict(ROWS[0], text='Please call the supplier. ' * 20, end_ms=60000)])
    select = page.get_by_role('combobox', name='Notes template')
    select.select_option('sales')
    btn(page, 'Replace draft').click()
    btn(page.get_by_role('dialog'), 'Replace draft').click()
    expect(page.get_by_text('unverifiedtask', exact=False).first).to_be_visible()
    expect(select).to_have_value('sales')


def test_phone_double_zoom_and_slow_save(screen):
    page, mid, state, _, _ = screen()
    page.evaluate("document.documentElement.style.zoom = '200%'")
    page.get_by_role('button', name='Next to check').click()
    source = page.get_by_role('region', name='Source for line 3')
    expect(source).to_be_visible()
    assert page.locator('.draft-review, .review-source, .review-main, .review-nav, .review-reason').evaluate_all(
        '(nodes) => nodes.every(n => n.scrollWidth <= n.clientWidth + 1)')
    row = page.locator('.review-line[data-line="3"]')
    btn(row, 'Edit').click()
    holds = []
    page.route('**/notes/draft', lambda route: holds.append(route), times=1)
    field = page.get_by_label('Edit line 3')
    with page.expect_request(lambda r: r.method == 'PATCH' and r.url.endswith('/notes/draft')):
        field.fill('Jo paid $14')
    field.fill('Jo paid $15')
    btn(page, 'Edit as text').click()
    raw = page.get_by_label('AI draft', exact=True)
    expect(raw).to_have_value(re.compile(r'Jo paid \$15 \[0:06\]'))
    raw.fill(raw.input_value().replace('Tax was $70', 'Includes tax'))
    btn(page, 'View notes').click()
    holds[0].continue_()
    saved(page)
    draft = state.meetings.note_draft(mid)
    assert 'Jo paid $15 [0:06]' in draft['markdown'] and 'Includes tax' in draft['markdown']
    assert not draft['warnings']


def test_three_hour_five_part_draft(screen):
    rows = [dict(speaker='Mia', text=f'Order {i} goes to the store.', start_ms=i * 5000, end_ms=i * 5000 + 5000)
            for i in range(2160)]
    lines = []
    for i in range(0, len(rows), 6):
        if i % 432 == 0:
            lines.append(f'# Part {i // 432 + 1}')
        lines.append(f'- Order {i} goes to the store. [{i * 5 // 60}:{i * 5 % 60:02}]')
    page, _, _, _, elapsed = screen(1280, rows=rows, text='\n'.join(lines))
    expect(page.get_by_role('heading', name='Part 5')).to_be_visible()
    btn(page.locator('.review-line[data-line="2"]'), 'Edit').click()
    field = page.get_by_label('Edit line 2')
    field.press('Home')
    started = perf_counter()
    field.press_sequentially('Confirmed delivery time. ')
    per_char = (perf_counter() - started) * 1000 / len('Confirmed delivery time. ')
    saved(page)
    expect(field).to_be_focused()
    print(f'3 h: {elapsed * 1000:.1f} ms to controls, {per_char:.1f} ms/key')
    assert elapsed < 1 and per_char < 50
