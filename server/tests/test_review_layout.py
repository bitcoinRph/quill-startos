import pytest
from playwright.sync_api import expect
from .test_rendered_review import screen, btn  # noqa: F401


@pytest.mark.parametrize('status', ['incomplete', 'recovered'])
def test_bottom_clearance_and_review(screen, status):
    rows = [dict(speaker='Kim', start_ms=0, end_ms=5000, text='Order twelve chairs.'),
            dict(speaker='Joe', start_ms=6000, end_ms=8000, text='Maybe sixteen chairs?')]
    page, mid, state, *_ = screen(audio=True, rows=rows, text='- First point [0:00]\n' * 8 + '- Cost $90 [0:06]')
    state.db.execute('UPDATE meetings SET capture_status=? WHERE id=?', (status, mid))
    page.reload()
    expect(page.locator('.draft-review')).to_contain_text(status.capitalize() + ' recording')
    def clear():
        rect = page.evaluate('''() => {
            const box = sel => document.querySelector(sel).getBoundingClientRect()
            return [box('.mpage').bottom, box('.bottomnav').top, box('.bottomnav .bn-rec .ic').top]
        }''')
        assert rect[0] <= min(rect[1:]), rect
    clear()
    btn(page, 'Next to check').click()
    clear()
    row = page.locator('.needs-check')
    expect(row).to_contain_text('Check this line')
    expect(row).not_to_contain_text('Line 9')
    btn(row, 'It’s right, keep it').click()
    page.locator('.review-missing').click()
    card = page.get_by_role('article')
    for word in ('0:00', 'twelve', '0:06', 'sixteen'):
        expect(card).to_contain_text(word)
    expect(btn(card, 'Add')).to_have_count(1)
    btn(card, 'Add').click()
    expect(page.locator('.review-lines')).to_contain_text('sixteen')
    expect(page.locator('.review-lines')).not_to_contain_text('twelve')
    page.locator('.mpanel:visible').first.evaluate('e => e.scrollTop = e.scrollHeight')
    clear()
    expect(btn(page, 'Discard draft')).to_be_in_viewport(ratio=1)


def test_persistent_capture_notice_cannot_cover_navigation_or_review(screen):
    page, *_ = screen(audio=True)
    page.evaluate('''() => __quillRecorder.emit('incident', {
        title: 'Call ended', message: 'The first meeting closed. Check the end of the recording.'
    })''')
    btn(page, 'Dismiss').wait_for()
    btn(page, 'Next to check').click()
    notice = page.locator('#toasts').bounding_box()
    meeting = page.locator('.mpage').bounding_box()
    assert notice['y'] + notice['height'] <= page.locator('.bottomnav').bounding_box()['y']
    assert meeting['y'] + meeting['height'] <= notice['y']
    btn(page, 'Dismiss').click()
    assert page.locator('.mpage').bounding_box()['height'] > meeting['height']
