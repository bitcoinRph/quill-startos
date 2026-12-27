from playwright.sync_api import expect

from .conftest import ADMIN, requires_vad, wait_for
from .test_qa_recorder_alerts import chromium, recorder_page  # noqa: F401
from .test_recorder_browser import start


@requires_vad
def test_signout_checks_the_other_tab_and_follows_delivery(recorder_page, live_server):
    page = recorder_page
    start(page)
    other = page.context.new_page()
    other.set_default_timeout(4000)
    other.goto(live_server[0] + '/#/meetings')
    logout = other.locator('aside').get_by_text('Sign out')
    logout.click()
    dialog = other.get_by_role('dialog')
    expect(dialog).to_contain_text('Another tab is recording')
    dialog.get_by_text('Cancel').click()
    assert other.request.get(live_server[0] + '/api/v1/meetings').ok
    logout.click()
    dialog.get_by_role('button', name='Sign out').click()
    status = page.locator('.signin [role=status]')
    expect(status).to_contain_text('It is still being recorded.')
    assert 'Recording' in page.title()
    page.evaluate('window.r = __quillRecorder; r._dropSocket()')
    expect(status).to_contain_text('cannot save')
    expect(status).to_contain_text('10 minutes')
    expect(status).not_to_contain_text('still being recorded')
    assert 'Recording' in page.title()
    page.evaluate('r.sendBinary("mic", new ArrayBuffer(600 * 32000))')
    expect(status).to_contain_text('losing')
    page.locator('input[type=password]').fill(ADMIN)
    page.get_by_role('button', name='Sign in').click()
    assert wait_for(lambda: page.evaluate('r.conn === "open" && !r.queue("mic").full'), 10)
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: page.evaluate('!r.active'), 10)


def test_signout_does_not_wait_for_silent_tabs(recorder_page):
    page = recorder_page
    page.locator('aside').get_by_text('Sign out').click()
    page.locator('.signin input').wait_for(timeout=2500)
