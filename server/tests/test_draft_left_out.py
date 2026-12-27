import json

from playwright.sync_api import expect

from .conftest import seed_meeting, sign_in, state_of, use_key
from .test_rendered_review import btn, saved, screen  # noqa: F401


ITEMS = ('cups mugs plates bowls spoons forks knives trays napkins coasters pitchers glasses bottles '
         'jars lids baskets boxes bags labels cards pens pencils markers folders binders notebooks '
         'staplers clips rulers erasers lamps stools chairs tables cushions curtains rugs').split()


def order(count):
    return f'Order {count} {ITEMS[count - 100]}.'


def long_draft(screen):
    rows = [dict(speaker='Jo', text=order(100+i), start_ms=i*5000, end_ms=i*5000+1000)
            for i in range(37)]
    text = '## Details\n' + '- Review the order [0:00]\n'*10 + '## Shipping\n' + '- Pack the glass [0:05]\n'*50
    page, mid, state, *_ = screen(text=text, rows=rows)
    return page, mid, state


def test_offset_pages_follow_checker_rank_even_inside_one_turn(client, monkeypatch):
    sign_in(client)
    turns = [('Jo', 0, 1000, 'Order 300 units.')]
    turns += [('Jo', i*5000, i*5000+1000, f'The car is ${100+i} and the bike is ${200+i}.')
              for i in range(1, 15)]
    mid = seed_meeting(client, turns)
    service = state_of(client).meetings
    draft = service.save_notes(mid, '- Review the bill [0:00]', 'agent')
    assert draft is not None
    path = f'/api/v1/meetings/{mid}/notes/draft/left-out'

    def page(offset):
        return client.post(path, json={'version': draft['version'], 'offset': offset})

    items = draft['left_out'].copy()
    total = len(items) + draft['left_out_more']
    assert total == 29
    # A page of this version is a slice, not a new check of different inputs.
    def unexpected_check(*args, **kwargs):
        raise AssertionError('already checked')

    monkeypatch.setattr('quill_server.features.notecheck.preview', unexpected_check)
    for offset in (12, 24, 29):
        result = page(offset)
        assert result.status_code == 200
        items.extend(result.json()['items'])
    assert [i['detail'] for i in items] == [f'${n+i}' for i in range(1, 15) for n in (100, 200)] + ['300']
    assert page(11).json()['items'] == items[11:23]
    assert page(-1).status_code == 422
    assert service.note_draft(mid) == draft


def test_older_first_page_is_completed_without_changing_the_review(client):
    mid = seed_meeting(client, [('Jo', i*5000, i*5000+1000, f'Order {100+i} units.') for i in range(26)])
    service = state_of(client).meetings
    draft = service.save_notes(mid, '- Review the order [0:00]', 'agent')
    assert draft is not None
    old = {k: draft[k] for k in ('review_keys', 'left_out', 'left_out_more')}
    service.db.execute('UPDATE note_drafts SET omissions_json=? WHERE meeting_id=?', (json.dumps(old), mid))
    before = service.note_draft(mid)
    assert [i['detail'] for i in service.more_omissions(mid, draft['version'], 24)] == ['124', '125']
    assert service.note_draft(mid) == before


def test_inventory_series_is_not_a_disputed_pair(client):
    service = state_of(client).meetings

    def quotes(counts):
        mid = seed_meeting(client, [('Jo', i*5000, i*5000+1000, f'Order {n} shirts.') for i, n in enumerate(counts)])
        draft = service.save_notes(mid, '- Review the order [0:00]', 'agent')
        assert draft is not None
        return draft['left_out']

    assert quotes([63, 72])[0]['no_add']
    assert not any(item.get('no_add') for item in quotes([63, 72, 81, 90]))


def test_show_more_sends_only_version_and_count(screen):
    p, mid, state = long_draft(screen)
    p.locator('.review-missing').click()
    with p.expect_request('**/notes/draft/left-out') as req:
        btn(p, 'Show more').click()
    assert req.value.post_data_json == {'version': state.meetings.note_draft(mid)['version'], 'offset': 12}


def test_more_after_add_uses_the_rechecked_order(screen):
    p, *_ = long_draft(screen)
    p.locator('.review-missing').click()
    cards = p.get_by_role('article')
    btn(p, 'Show more').click()
    btn(cards.nth(14), 'Add').click()
    saved(p)
    expect(cards).to_have_count(24)
    btn(p, 'Show more').click()
    expect(cards).to_have_count(36)
    assert [card.locator('mark').inner_text() for card in cards.all()] == [str(i) for i in range(100, 137) if i != 114]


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
    assert all(order(100+i) in card for i, card in enumerate(cards.all_text_contents()))
    btn(cards.last, 'Add').click()
    saved(p)
    assert order(136) in state.meetings.note_draft(mid)['markdown']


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
        expect(cards.nth(14)).to_contain_text(order(following))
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
    expect(cards.last).to_contain_text(order(112))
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
