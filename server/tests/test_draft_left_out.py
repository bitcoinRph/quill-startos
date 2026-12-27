from playwright.sync_api import expect

from .conftest import seed_meeting, sign_in, state_of, use_key
from .test_rendered_review import btn, saved, screen  # noqa: F401


def long_draft(screen):
    rows = [dict(speaker='Jo', text=f'Order {100+i} units.', start_ms=i*5000, end_ms=i*5000+1000)
            for i in range(37)]
    text = '## Details\n' + '- Review the order [0:00]\n'*10 + '## Shipping\n' + '- Pack the glass [0:05]\n'*50
    page, mid, state, *_ = screen(text=text, rows=rows)
    return page, mid, state


def test_all_counted_quotes_can_be_reached(screen):
    p, mid, state = long_draft(screen)
    missing = p.locator('.review-missing')
    expect(missing).to_contain_text('37 things')
    missing.click()
    cards = p.get_by_role('article')
    expect(cards).to_have_count(12)
    for n in [24, 36, 37]:
        btn(p, 'Show more').click(timeout=2000)
        expect(cards).to_have_count(n)
    expect(btn(p, 'Show more')).to_have_count(0)
    assert all(f'Order {i+100} units.' in card for i, card in enumerate(cards.all_text_contents()))
    btn(cards.last, 'Add').click()
    saved(p)
    assert 'Order 136 units.' in state.meetings.note_draft(mid)['markdown']


def test_add_stays_in_list_and_close_restores_the_shifted_line(screen):
    p, _, _ = long_draft(screen)
    missing = p.locator('.review-missing')
    claim = p.locator('[data-line="38"] .review-claim')
    claim.click()
    missing.click()
    btn(p.locator('.review-left'), 'Close').click()
    expect(claim).to_be_focused(timeout=1500)
    expect(claim).to_be_in_viewport(ratio=1)
    missing.click()
    left = p.locator('.review-left')
    btn(left, 'Show more').click()
    cards = left.get_by_role('article')
    expect(cards).to_have_count(24)
    for stamp, following in [('1:10', 115), ('1:15', 116)]:
        btn(cards.nth(14), 'Add').click()
        saved(p)
        expect(cards.nth(14)).to_contain_text(f'Order {following} units.')
        expect(btn(cards.nth(14), 'Add')).to_be_focused()
        expect(btn(cards.nth(14), 'Add')).to_be_in_viewport(ratio=1)
        expect(left.get_by_text(f'Added quote at {stamp}.', exact=True)).to_be_in_viewport(ratio=1)
    btn(left, 'Close').click()
    shifted = p.locator('[data-line="40"] .review-claim')
    expect(shifted).to_be_focused()
    expect(shifted).to_be_in_viewport(ratio=1)
    expect(left).to_be_hidden()


def test_page_boundary_in_one_quote_does_not_skip_the_other_amount(screen):
    rows = [dict(speaker='Jo', text=f'The cost is ${100+i}.', start_ms=i*5000, end_ms=i*5000+1000)
            for i in range(11)]
    rows.append(dict(speaker='Jo', text='The car is $500 and the bike is $300.', start_ms=60000, end_ms=61000))
    p, mid, state, *_ = screen(text='- Review the bill [0:00]', rows=rows)
    draft = state.meetings.note_draft(mid)
    missing = p.locator('.review-missing')
    expect(missing).to_contain_text('13 things')
    missing.click()
    btn(p, 'Show more').click()
    cards = p.get_by_role('article')
    expect(cards).to_have_count(13)
    expect(cards.last.locator('mark')).to_have_text('$300')
    assert state.meetings.note_draft(mid) == draft


def test_add_at_page_end_focuses_newly_visible_quote(screen):
    p, _, _ = long_draft(screen)
    p.locator('.review-missing').click()
    cards = p.get_by_role('article')
    btn(cards.last, 'Add').click()
    saved(p)
    expect(cards.last).to_contain_text('Order 112 units.')
    expect(btn(cards.last, 'Add')).to_be_focused()


def test_more_is_private_and_bound_to_the_same_draft(client):
    mid = seed_meeting(client, [('Jo', 0, 1000, 'Order 120 cups.')], 'Orders')
    service = state_of(client).meetings
    draft = service.save_notes(mid, '- Order cups [0:00]', 'agent')
    assert draft is not None
    path = f'/api/v1/meetings/{mid}/notes/draft/left-out'
    body = {'version': draft['version'], 'markdown': '## From the call'}
    use_key(client)
    assert client.post(path, json=body).status_code == 401
    sign_in(client)
    response = client.post(path, json=body)
    assert response.headers['cache-control'] == 'no-store'
    assert response.json()['items'] == draft['left_out']
    service.edit_draft(mid, draft['version'], '- Order 120 cups [0:00]')
    assert client.post(path, json=body).status_code == 409
