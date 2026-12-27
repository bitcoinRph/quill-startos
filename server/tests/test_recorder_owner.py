from .conftest import requires_vad
from .test_live import new_meeting
from .test_recorder_delivery import PROTOCOL, ack, frame, register, socket


@requires_vad
def test_one_device_can_replace_its_stuck_socket_but_not_another_device(make_client):
    c = make_client()
    mid = new_meeting(c, source='browser')

    def connect(tag):
        return c.websocket_connect(f'/api/v1/meetings/{mid}/live', subprotocols=[PROTOCOL, 'quill.recorder.' + tag*32])

    with connect('a') as a:
        register(a, 'mic')
        a.send_bytes(frame('mic', 0, 0, 1))
        ack(a, 'mic', 1600)
        with connect('b') as b:
            denial = b.receive_json()
            assert denial.get('code') == 'recorder_busy'
            assert 'another device' in denial['message']
        a.send_bytes(frame('mic', 1600, 100, 2))
        ack(a, 'mic', 3200)
        with connect('a') as replacement:
            register(replacement, 'mic')
            a.send_json({'type': 'stop'})
            replacement.send_bytes(frame('mic', 3200, 200, 3))
            ack(replacement, 'mic', 4800)
    c.__exit__(None, None, None)
    c = make_client()
    with connect('b') as b:
        assert b.receive_json().get('code') == 'recorder_busy'
    with connect('a') as a:
        register(a, 'mic')
        a.send_bytes(frame('mic', 4800, 300, 4))
        ack(a, 'mic', 6400)


def test_two_untagged_sockets_do_not_displace_each_other(client):
    mid = new_meeting(client, source='browser')
    with socket(client, mid) as a:
        register(a, 'mic')
        with socket(client, mid) as b:
            assert b.receive_json().get('code') == 'recorder_busy'
