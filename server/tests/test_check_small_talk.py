import pytest

from .test_check_signals import run


@pytest.mark.parametrize('chat', ['He is 8 years old.', 'It is 21 degrees out.'])
@pytest.mark.parametrize('fact', ['Order 90 mugs.', 'The deposit is $500, weather permitting.',
                                  "I'll bring the 40 chairs, rain or shine."])
def test_only_the_chat_sentence_is_read_only(chat, fact):
    items = run([f'{chat} {fact}'])[1]['left_out']
    assert [item['quote'] for item in items] == [fact, chat]
    assert not items[0].get('no_add')
    assert items[1]['no_add']


def test_nearby_price_does_not_promote_chat_above_digest():
    items = run(['The tent costs $300.', 'It is 21 degrees out.', 'Check the parking lot.'],
                digest='- [0:12] Parking')[1]['left_out']
    assert [item['kind'] for item in items] == ['number', 'digest', 'number']
    assert not items[0].get('no_add')
    assert items[-1]['detail'] == '21' and items[-1]['no_add']


def test_social_topic_alone_does_not_block_a_quantity():
    item, = run(['The game needs 20 players.'])[1]['left_out']
    assert item['detail'] == '20' and not item.get('no_add')
