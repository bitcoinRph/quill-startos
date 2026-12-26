"""Run from server: python -m tests.check_draft_review /path/to/shots (local synthetic QA files)."""
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.features._text import parse_clock
from .bot.botkit import chromium_path
from .conftest import ADMIN
from .test_note_review import Effects, running


def evidence(state):
    qa = Path(__file__).resolve().parents[2] / '.qa'
    rows = []
    for line in (qa / 'evidence/call.txt').read_text().splitlines():
        start, rest = line.split(' ', 1)
        name, text = rest.split('|', 1)
        ms = parse_clock(start)
        assert ms is not None
        rows.append(dict(start_ms=ms, end_ms=ms + 4000, speaker=name, text=text))
    mid = state.meetings.create('Whitlock Plumbing', 'api')['id']
    state.meetings.replace_segments(mid, rows)
    state.meetings.complete(mid, engine='fake', model='fixture')
    state.db.execute("UPDATE meetings SET started_at='2025-12-30T15:00:00Z' WHERE id=?", (mid,))
    state.meetings.store_draft(state.meetings.notes_snapshot(mid), (qa / 'outputs/gemma-split.md').read_text())
    return mid


def walk(page, width, shots):
    taps = 0
    started = perf_counter()

    def tap(control):
        nonlocal taps
        if width == 390:
            control.tap()
        else:
            control.click()
        taps += 1

    def shot(name):
        page.screenshot(path=shots / f'{width}-{name}.png')

    def edit(text, replacement, name):
        claim = page.get_by_role('button', name=re.compile(re.escape(text))).first
        tap(claim)
        source = page.get_by_role('region', name=re.compile('Source for line'))
        expect(source).to_be_visible()
        if name:
            shot(name)
        row = page.get_by_role('listitem').filter(
            has=page.get_by_role('button', name=re.compile(re.escape(text)))).first
        tap(row.get_by_role('button', name='Edit', exact=True))
        field = page.get_by_role('textbox', name=re.compile('Edit line'))
        field.fill(replacement)
        if name == 'target':
            shot('editing')
        tap(page.get_by_role('button', name='Save line'))
        expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()

    expect(page.get_by_role('button', name='Next to check')).to_be_visible()
    shot('review')
    # The merged deadline appears twice. Correct the summary and split the task.
    edit('Send the call log and the price list', '- Dana will send the call log tomorrow and the price list by Wednesday [3:36].', 'dates')
    edit('Send the call log and the price list', 'Dana Whitlock: Send the call log tomorrow.\nDana Whitlock: Send the price list by Wednesday.', None)
    edit('Success metric:', 'Success metric: fewer than 15 missed calls a month [4:49].', 'target')
    edit('Ask Housecall Pro', '- Open question: Does the plan include the API? No owner yet [3:46].', 'owner')
    tap(page.get_by_role('button', name=re.compile('things were said')))
    for said in ('four hundred and twenty dollars', 'twenty one hundred', 'three hundred a month'):
        card = page.get_by_role('article').filter(has_text=said)
        if said.startswith('four'):
            expect(card).to_be_visible()
            shot('left-out')
        tap(card.get_by_role('button', name='Add', exact=True))
        expect(page.get_by_text('Draft saved · not published', exact=True)).to_be_visible()
    save = page.get_by_role('button', name=re.compile('Save reviewed notes'))
    save.scroll_into_view_if_needed()
    shot('save')
    tap(save)
    expect(page.get_by_text('Published notes', exact=False).first).to_be_visible()
    elapsed = perf_counter() - started
    expect(page.get_by_role('tab', name='Notes', exact=True)).to_have_attribute('aria-selected', 'true')
    expect(page.get_by_text('Success metric: fewer than 15', exact=False)).to_be_visible()
    shot('published')
    print(f'{width}: {taps} taps, {elapsed:.2f} seconds incl. screenshots')


def main(shots):
    shots.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp, running(Path(tmp), Effects()) as (client, state), sync_playwright() as pw:
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        for width in (390, 1280):
            mid = evidence(state)
            page = browser.new_page(service_workers='block', viewport=dict(width=width, height=844), has_touch=width == 390)
            page.set_default_timeout(5000)
            page.on('pageerror', lambda e: print('browser error:', e.name))
            assert page.request.post(str(client.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
            page.goto(f'{client.base_url}/#/meetings/{mid}')
            walk(page, width, shots)
            published = state.meetings.require(mid)['ai_notes_md']
            for bad in ['**Someone**', 'call log and the price list', 'fewer than 10']:
                assert bad not in published
            for wanted in ['call log tomorrow', 'price list by Wednesday', 'fewer than 15', 'No owner yet',
                           'four hundred and twenty dollars.” [0:46]', 'twenty one hundred.” [0:46]', 'three hundred a month']:
                assert wanted in published, wanted
            assert not state.meetings.has_draft(mid)
            assert published.count('- [ ] **Dana Whitlock**:') == 2
            page.close()
        browser.close()


if __name__ == '__main__':
    main(Path(sys.argv[1]))
