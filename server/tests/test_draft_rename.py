"""A speaker decision can change the review without changing the draft text."""
import pytest
from playwright.sync_api import expect

from .conftest import sign_in, state_of
from .test_rendered_review import btn, saved, screen  # noqa: F401


ROWS = [dict(start_ms=0, end_ms=2000, speaker='Speaker 1', text='I will send the lease.'),
        dict(start_ms=3000, end_ms=5000, speaker='Speaker 2', text='I will call the bank.'),
        dict(start_ms=6000, end_ms=8000, speaker='Jo', text='The deposit is $500.')]
TEXT = ('## Tasks\n- [ ] **Speaker 1**: Send the lease [0:00]\n- [ ] **Speaker 2**: Call the bank [0:03]'
        '\n- The deposit is $600 [0:06]\n- Read the terms [0:06]')


def edit(page, line=5):
    btn(page.locator(f'[data-line="{line}"]'), 'Edit').click()
    return page.get_by_label(f'Edit line {line}')


@pytest.mark.parametrize('when', ['before typing', 'while typing', 'panel pending', 'panel saved', 'twice'])
def test_name_change_keeps_open_line(screen, when):
    page, mid, state, *_ = screen(1280, rows=ROWS, text=TEXT)
    m = state.meetings
    cost = page.locator('[data-line="4"]')
    btn(cost, 'It’s right, keep it').click()
    saved(page)
    before = m.note_draft(mid)
    if when.startswith('panel'):
        page.get_by_role('tab', name='Speakers').click()
    if when == 'before typing':
        m.rename_speakers(mid, {'Speaker 1': 'Ana'})
    box = edit(page)
    box.fill('Read the new terms')
    box.press('ArrowLeft')
    if when.startswith('panel'):
        if when == 'panel saved':
            saved(page)
        page.get_by_label('Name for Speaker 1').fill('Ana')
        box.focus()  # Blur commits the name; resume typing before the reply.
        expect(page.get_by_label('Name for Ana')).to_be_visible()
    elif when != 'before typing':
        m.rename_speakers(mid, {'Speaker 1': 'Ana'})
        if when == 'twice':
            m.rename_speakers(mid, {'Speaker 2': 'Ben'})
    saved(page)
    expect(page.locator('[data-line="2"]')).to_contain_text('Ana said')
    if when == 'twice':
        expect(page.locator('[data-line="3"]')).to_contain_text('Ben said')
    expect(btn(cost, 'Check again')).to_be_visible()
    expect(box).to_be_focused()
    expect(box).to_have_value('Read the new terms')
    assert box.evaluate('el => el.selectionStart') == len('Read the new term')
    box.press('End')
    box.press_sequentially(' carefully')
    saved(page)
    current = m.note_draft(mid)
    assert current['markdown'] == TEXT.replace('the terms', 'the new terms carefully')
    assert current['checked'] == before['checked'] != []


@pytest.mark.parametrize('when', ['idle', 'pending', 'saving', 'saved'])
def test_publish_waits_for_new_owner_flag(screen, when):
    page, mid, state, *_ = screen(1280, rows=ROWS, text=TEXT)
    m = state.meetings
    save = page.get_by_role('button', name='Save reviewed notes')
    held = []
    if when == 'saving':
        page.route('**/notes/draft', lambda r: held.append(r), times=1)
        with page.expect_request(lambda r: r.method == 'PATCH' and r.url.endswith('/notes/draft')):
            box = edit(page, 2)
            box.fill('Speaker 1: Send it')
    m.rename_speakers(mid, {'Speaker 1': 'Ana'})
    if when != 'idle':
        if when != 'saving':
            box = edit(page, 2)
        box.fill('Speaker 1: Send the signed lease')
        if when == 'saved':
            saved(page)
    save.click()
    if when == 'saving':
        held[0].continue_()
    expect(page.get_by_text('A speaker name changed', exact=False)).to_be_visible()
    expect(page.locator('[data-line="2"] .review-reason')).to_contain_text('Ana said')
    expected = TEXT if when == 'idle' else TEXT.replace('the lease', 'the signed lease')
    saved(page)
    assert m.require(mid)['ai_notes_md'] == ''
    assert m.note_draft(mid)['markdown'] == expected
    save.click()
    expect(page.locator('.draft-review')).to_have_count(0)
    assert m.require(mid)['ai_notes_md'] == expected


def test_rename_during_autosave_keeps_typing_and_caret(screen):
    page, mid, state, *_ = screen(1280, rows=ROWS, text=TEXT)
    box = edit(page)
    held = []
    page.route('**/notes/draft', lambda r: held.append(r), times=1)
    with page.expect_request(lambda r: r.method == 'PATCH' and r.url.endswith('/notes/draft')):
        box.fill('Read the terms today')
    state.meetings.rename_speakers(mid, {'Speaker 1': 'Ana'})
    box.press('Home')
    box.press_sequentially('Please ')
    held[0].continue_()
    saved(page)
    expect(box).to_be_focused()
    assert box.evaluate('el => el.selectionStart') == len('Please ')
    expect(page.locator('[data-line="2"]')).to_contain_text('Ana said')
    assert 'Please Read the terms today' in state.meetings.note_draft(mid)['markdown']


def test_unchanged_flag_keeps_check_when_following_turn_gets_a_name(client):
    m = state_of(client).meetings
    mid = m.create('Lease', 'import')['id']
    m.replace_segments(mid, [*ROWS, dict(ROWS[0], start_ms=9000, end_ms=10000, text='Thanks.')])
    draft = m.save_notes(mid, TEXT, 'agent')
    assert draft is not None
    checked = m.edit_draft(mid, draft['version'], TEXT, checked=[draft['review_keys']['4']])
    m.rename_speakers(mid, {'Speaker 1': 'Ana'})
    saved = m.edit_draft(mid, checked['version'], TEXT + ' today')
    assert saved['checked'] == [saved['review_keys']['4']]
    assert '2' in saved['review_keys']


@pytest.mark.parametrize('change', ['text', 'title', 'replacement', 'words', 'times'])
def test_name_change_does_not_mask_a_real_conflict(client, change):
    sign_in(client)
    m = state_of(client).meetings
    mid = m.create('Lease', 'import')['id']
    m.replace_segments(mid, ROWS)
    draft = m.save_notes(mid, TEXT, 'agent')
    assert draft is not None
    if change == 'replacement':
        m.store_draft(m.notes_snapshot(mid, draft['version']), TEXT)
    elif change in ('text', 'title'):
        m.edit_draft(mid, draft['version'], TEXT + ' correction' if change == 'text' else TEXT,
                     title='Revised' if change == 'title' else '')
    else:
        delta = {'text': 'Never send it.'} if change == 'words' else {'end_ms': 2100}
        m.replace_segments(mid, [{**ROWS[0], **delta}, *ROWS[1:]])
    m.rename_speakers(mid, {'Speaker 1': 'Ana'})
    current = m.note_draft(mid)
    path = f'/api/v1/meetings/{mid}/notes/draft'
    body = dict(version=draft['version'], markdown='Local edit')
    assert client.patch(path, json=body).status_code == 409
    assert client.post(path + '/publish', json=body).status_code == 409
    assert m.note_draft(mid) == current and not m.require(mid)['ai_notes_md']
