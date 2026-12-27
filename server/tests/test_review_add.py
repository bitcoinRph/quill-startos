from playwright.sync_api import expect

from .test_rendered_review import screen, btn, saved  # noqa: F401
from .test_review_evidence import run


def test_speaker_and_canonical_time_on_add(screen):
    rows = [dict(start_ms=94000, end_ms=97500, speaker='Basil', text='We need 43 spools. The thread is $78.'),
            dict(start_ms=98000, end_ms=99000, speaker='Clio', text='No, just $68.')]
    page, mid, state, *_ = screen(rows=rows, text='- Thread $68 [0:01:38]')
    page.locator('.draft-review button').filter(has_text='said').first.click()
    card = page.get_by_role('article').filter(has_text='spools')
    expect(card).not_to_contain_text('$78')
    btn(card, 'Add').click()
    saved(page)
    assert '- Basil: "We need 43 spools." [0:01:34]' in state.meetings.note_draft(mid)['markdown']
    expect(card).to_have_count(0)


def test_two_units_same_value_same_sentence():
    result = run(['We need seven people for seven weeks.'], 'Seven weeks [0:00]')[1]
    assert any('people' in item['quote'] for item in result['left_out'])


def test_keep_current_amount_beside_denial_without_copying_the_slip():
    items = run(['The fabric costs $880, not $870.'], '')[1]['left_out']
    assert [x['detail'] for x in items] == ['$880']
    assert items[0].get('no_add')
