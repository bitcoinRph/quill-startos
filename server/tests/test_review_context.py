"""Private transcript pointers, independent of the decision checks."""
from io import BytesIO
from zipfile import ZipFile

import pytest

from quill_server.features.notecheck import check
from .conftest import seed_meeting, sign_in, state_of
from .test_note_review import Effects


def review(note, *words, stamps=None):
    rows = [dict(speaker=f'S{i}', text=t, start_ms=stamps[i] if stamps else 4000*i) for i, t in enumerate(words)]
    return check(note, rows, '2027-06-01', [], '')


@pytest.mark.parametrize('claim,other,repeat,unrelated', [
    ('Sailing 14:30', 'At three pm.', 'Half past two pm.', 'Three hours.'),
    ('Sorting at six', 'Eight?', '6:00.', 'Eight bins.'),
    ('Visit Tuesday', 'Friday.', 'Tuesday.', '18 guests.'),
    ('Trip June 12', 'June thirteenth.', '2027-06-12.', 'At noon.'),
    ('Pass £62', 'Fifty pounds.', 'Sixty two pounds.', '50 tickets.'),
    ('Print 24 maps', 'Eighteen.', 'Two dozen maps.', '$18.'),
    ('Reserve 1 hour', 'Two hours.', 'Sixty minutes.', '30 chairs.'),
    ('Pack 12 or 15 pens', '16 pens.', 'Fifteen pens.', '15%.'),
    ('Rent $120 and 3 desks', 'Four desks.', 'Three desks.', 'Six minutes.'),
    ('Book 7 rooms for 7 hours', 'Six hours.', '420 minutes.', '$25.'),
    ('Book 7 hours for 7 teams', 'Six teams.', 'Seven teams.', 'Tuesday.'),
])
def test_only_a_distinct_reading(claim, other, repeat, unrelated):
    note = claim + ' [0:00]'
    result = review(note, claim, other, 'Let me look.')
    assert result['following']['1']['source'] == 0
    assert not result['warnings']
    assert not review(note, claim, repeat, unrelated).get('following')
    assert not review(note, claim, unrelated, repeat, other).get('following')


@pytest.mark.parametrize('claim,reply', [
    ('Tile £48', 'Thirty five?'),
    ('Mural €1,400', 'How about 1250?'),
    ('Badge $9', '1?'),
    ('Reserve 6 seats', 'One seat.'),
])
def test_bare_counterprice_or_counted_one(claim, reply):
    note = claim + ' [0:00]'
    for turns in ((reply,), ('Let me check.', reply)):
        result = review(note, claim, *turns)
        assert result.get('following') == {'1': {'source': 0, 'spans': [[0, len(t)] for t in turns]}}
        assert not result['warnings']


def test_bare_price_keeps_existing_mark_and_omission():
    result = review('Tile £48 [0:00]', 'Tile £48', 'Thirty five works.')
    assert [w['kind'] for w in result['warnings']] == ['value_rejected']
    assert [item['detail'] for item in result['left_out']] == ['35']
    assert result['following']['1']['source'] == 0


@pytest.mark.parametrize('claim,reply', [
    ('Tile £48', 'Forty eight.'),
    ('Mural €1,400', '1400.'),
    ('Rent 4 vans for $350', '350.'),
    ('Rent 4 vans for $350', 'Four.'),
    ('Tile £48', 'At ten.'),
    ('Tile £48', 'June 23.'),
    ('Tile £48', 'Forty minutes.'),
    ('Tile £48', '20 percent.'),
    ('Tile £48', 'One seat.'),
    ('Reserve 6 seats', 'Nine dollars.'),
    ('Tile £48', 'I like the blue one.'),
    ('Reserve 6 seats', 'That one.'),
])
def test_no_bare_counterprice_or_count(claim, reply):
    assert not review(claim + ' [0:00]', claim, reply).get('following')


def test_each_citation_uses_transcript_order_and_only_two_rows_even_across_silence():
    claim = 'Visit Tuesday'
    result = review(f'{claim}\n{claim} [0:00, 0:12] [0:12]\nWalk [0:12]\n{claim} [1:10]',
                    'Boarding.', 'Welcome.', 'Weather.', 'Luggage.', claim, 'Checking.', 'Friday.', 'Later.',
                    stamps=[0, 2000, 4000, 12000, 12000, 51000, 69000, 71000])
    assert result['following'] == {'2': {'source': 4, 'spans': [[0, 9], [0, 7]]}}


def test_private_pointers_recomputed_on_edit_not_sent_to_key_share_export_or_events(make_client):
    effects = Effects()
    c = make_client(webhook_client=effects.client)
    state = state_of(c)
    mid = seed_meeting(c, [('A', 0, 500, 'Hire 18 carts.'), ('B', 700, 1400, 'Take 23 carts.')])
    path = f'/api/v1/meetings/{mid}'
    url = path + '/notes/draft'
    share = c.post(path + '/shares', json={}).json()['token']
    c.portal.call(state.hooks.drain)
    effects.watch(state)
    sub = c.portal.call(state.bus.subscribe, mid)
    note = 'Hire 18 carts [0:00]'
    receipt = c.put(path + '/notes', json={'markdown': note})
    assert receipt.is_success and 'following' not in receipt.text
    assert c.get(url).json()['draft'] is None
    sign_in(c)
    draft = c.get(url).json()['draft']
    assert draft['following'] == {'1': {'source': 0, 'spans': [[0, 14]]}}
    assert not draft['review_keys'] and not draft['checked']
    assert sub.queue.empty()
    effects.silent()
    for text, expected in [('## Travel\n' + note, ['2']), ('Hire 23 carts [0:00]', []), (note, ['1'])]:
        draft = c.patch(url, json=dict(markdown=text, version=draft['version'])).json()
        assert draft['markdown'] == text and list(draft.get('following', {})) == expected
        assert c.get(url).json()['draft'] == draft
    for publish in (False, True):
        if publish:
            assert c.post(url + '/publish', json=dict(markdown=note, version=draft['version'])).is_success
            c.portal.call(state.hooks.drain)
            assert effects.events and not sub.queue.empty()
        for view in (path + '?include=notes', '/api/v1/public/shares/' + share):
            resp = c.get(view)
            assert resp.is_success and 'following' not in resp.text
        with ZipFile(BytesIO(c.get('/api/v1/export').content)) as archive:
            assert all(b'following' not in archive.read(name) for name in archive.namelist())
        while not sub.queue.empty():
            assert 'following' not in str(sub.queue.get_nowait())
        assert 'following' not in str((effects.events, effects.sent))
