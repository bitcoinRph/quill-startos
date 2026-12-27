"""Distant lines belong to the document, including during keyboard review and print."""
from playwright.sync_api import expect

from .test_rendered_review import btn, saved, screen  # noqa: F401


def test_module_requests_keep_ui_headers_and_respect_file_boundaries(tmp_path, make_client):
    web = tmp_path / 'web'
    (web / 'js').mkdir(parents=True)
    (web / 'index.html').write_text('Home')
    (web / 'js' / 'view.js').write_text('export {}')
    outside = tmp_path / 'private.js'
    outside.write_text('not part of the UI')
    (web / 'js' / 'outside.js').symlink_to(outside)
    c = make_client(web_dir=web)
    home = c.get('/')
    script = c.get('/js/view.js')
    assert script.text == 'export {}' and 'javascript' in script.headers['content-type']
    for name in ('x-quill-ui', 'content-security-policy', 'x-content-type-options'):
        assert script.headers[name] == home.headers[name]
    assert c.get('/js/view.js', headers={'If-None-Match': script.headers['etag']}).status_code == 304
    assert c.get('/js/outside.js').status_code == 404


def test_long_review_keeps_distant_lines_searchable_and_in_order(screen):
    lines = [f'- Item {chr(65 + i % 26)} goes to the store [0:00]' for i in range(300)]
    lines.extend(['# Last section', '- Check the distant invoice for $99 [0:00]'])
    page, *_ = screen(1280, rows=[dict(speaker='Jo', start_ms=0, end_ms=1000, text='The invoice is $50.')],
                      text='\n'.join(lines))
    panel = page.locator('.draft-review')
    expect(panel.get_by_role('listitem')).to_have_count(301)
    tree = page.context.new_cdp_session(page).send('Accessibility.getFullAXTree')['nodes']
    assert any(node.get('role', {}).get('value') == 'button' and
               'distant invoice' in node.get('name', {}).get('value', '') for node in tree)
    assert page.evaluate("window.find('distant invoice')")
    btn(page, 'Next to check').click()
    row = panel.locator('[data-line="302"]')
    expect(row.locator('.review-claim')).to_be_focused()
    expect(row.locator('.review-claim')).to_be_in_viewport()
    page.keyboard.press('Tab')
    expect(btn(row, 'Show source at 0:00')).to_be_focused()
    page.keyboard.press('Tab')
    expect(btn(row, 'Edit')).to_be_focused()
    page.keyboard.press('Enter')
    field = page.get_by_label('Edit line 302')
    field.fill('Check the distant invoice for $50')
    field.press('Enter')
    saved(page)
    expect(row.locator('.review-claim')).to_be_focused()
    expect(row.locator('.review-claim')).to_be_in_viewport()
    page.emulate_media(media='print')
    assert panel.evaluate('el => el.closest(".mpanel").scrollHeight <= el.closest(".mpanel").clientHeight + 1')
    assert panel.locator('.review-line').evaluate_all(
        'els => els.every(e => getComputedStyle(e).contentVisibility === "visible" && e.offsetHeight > 0)')
