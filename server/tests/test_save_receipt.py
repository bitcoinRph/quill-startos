from playwright.sync_api import expect

from .test_rendered_review import btn, saved, screen  # noqa: F401


def test_lost_receipt_online_twice_does_not_lock_or_save_twice(screen):
    page, mid, state, _, _ = screen(1280)
    versions = []

    def interrupt(route):
        if route.request.method == 'PATCH':
            response = route.fetch()
            if response.ok:
                versions.append(response.json()['version'])
                return route.abort()
            return route.fulfill(response=response)
        route.continue_()

    page.route('**/notes/draft', interrupt)
    btn(page, 'Edit as text').click()
    editor = page.get_by_role('textbox', name='AI draft')
    editor.fill('Only once [0:06]')
    btn(page, 'Retry draft save').wait_for()
    page.evaluate("for (let i=0; i<2; i++) window.dispatchEvent(new Event('online'))")
    saved(page)
    expect(editor).to_be_editable()
    page.wait_for_timeout(1000)
    assert versions == [state.meetings.note_draft(mid)['version']]
    page.unroute('**/notes/draft')
    editor.fill('Next correction [0:06]')
    saved(page)
    assert state.meetings.note_draft(mid)['markdown'] == 'Next correction [0:06]'
