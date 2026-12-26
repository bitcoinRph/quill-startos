import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from .test_call_walk import DEVICES
from .conftest import TEST_WAV
from .test_rendered_review import screen, btn  # noqa: F401


def shot(page, name):
    if root := os.environ.get('QUILL_PHONE_SHOTS'):
        page.screenshot(path=Path(root) / f"{page.viewport_size['width']}-{name}.png", animations='disabled')


@pytest.mark.parametrize('zoom', [1, 2])
def test_phone_space(screen, zoom):
    # Page zoom halves the CSS layout viewport on both axes.
    text = '## Orders\n- Pack tiles [0:06]\n- Check crates [0:09]\n' + '- Wrap the glass [0:11]\n'*24
    page, *_ = screen(audio=True, text=text+'- Buy 63 rolls [0:09]')
    page.set_viewport_size(dict(width=390//zoom, height=664//zoom))
    page.reload()
    panel = page.locator('.mpanel:visible').first
    page.locator('.review-lines').wait_for()
    page.evaluate('document.fonts.ready')
    sizes = []
    for state in ['first', 'middle']:
        if state == 'middle':
            panel.evaluate('el => el.scrollTop = (el.scrollHeight-el.clientHeight)/2')
        shot(page, state)
        dims = panel.evaluate('''p => {
          const box = el => el.getBoundingClientRect()
          const nav = p.querySelector('.review-nav')
          const top = Math.max(0,box(p).top, getComputedStyle(nav).position==='sticky' ? box(nav).bottom : 0)
          const bottom = Math.min(innerHeight, box(p).bottom)
          const rows = [...p.querySelectorAll('li.review-line')].map(box)
          return {fixed:innerHeight-bottom+top, top, bottom, height:innerHeight,
            full:rows.filter(r=>r.top>=top && r.bottom<=bottom).length, overflow: p.scrollWidth-p.clientWidth}
        }''')
        sizes.append(dims)
        print(state, dims)
    btn(page, 'Next to check').click()
    shot(page, 'check')
    for size in sizes:
        assert size['fixed'] <= .35*size['height'] and size['full'] >= 2 and size['overflow'] <= 1
    expect(btn(page, 'Next to check')).to_be_in_viewport(ratio=1)
    expect(page.locator('.needs-check .review-claim')).to_be_in_viewport(ratio=1)


def test_empty_and_summary(screen):
    page, *_ = screen(text='## Summary\nWe reviewed the tax.\nIt includes tax.',
                      rows=[dict(speaker='Al', text='It includes tax.', start_ms=0, end_ms=500)])
    summary = page.locator('.review-summary')
    expect(summary).to_contain_text('read the notes')
    assert '0 of' not in summary.inner_text() and summary.inner_text().count('no time links') == 1
    expect(page.locator('.review-missing')).to_be_hidden()


def test_singular_and_route_notice(screen):
    page, _, state, *_ = screen(text='- Tax $920 [0:06]')
    other = state.meetings.create('Ceramic class', 'import')['id']
    expect(page.locator('.review-summary')).to_contain_text('1 line needs')
    page.locator('.draft-review .primary').click()
    page.get_by_text('Reviewed notes published').wait_for()
    page.evaluate("id => location.hash='#/meeting/'+id", other)
    expect(page.get_by_label('Meeting title')).to_have_value('Ceramic class')
    assert not page.get_by_text('Reviewed notes published').count()


def test_start_failure_and_shared_clock(screen):
    page, *_ = screen()
    page.route('**/clip.wav', lambda r: r.fulfill(path=TEST_WAV, content_type='audio/wav'))
    page.add_init_script(DEVICES+';window.noShare=true')
    page.evaluate("location.hash='#/'")
    page.reload()
    page.get_by_text('Record a call', exact=True).click()
    page.get_by_text('No sound was shared.').wait_for()
    shot(page, 'no-share')
    assert 'Starting' not in page.locator('body').inner_text()
    page.evaluate('window.noShare=false')
    btn(page, 'Try again').click()
    page.locator('.rec-bar').get_by_text('Recording', exact=True).wait_for()
    mismatch = page.evaluate('''async () => {
      const text = s => document.querySelector(s).textContent
      const end = performance.now()+2300
      while (performance.now()<end) {
        await new Promise(requestAnimationFrame)
        const a=text('.topbar .rec-time'), b=text('.rec-bar .timer')
        if (!a.endsWith(b)) return [a,b]
      }
    }''')
    shot(page, 'timers')
    page.get_by_text('Stop recording', exact=True).click()
    assert not mismatch
