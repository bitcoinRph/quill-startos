"""Cut only synthetic recordings in the test client's temporary directory."""
import pytest

from quill_server.storage import WAV_HEADER_BYTES
from .conftest import requires_vad, state_of, wait_status
from .test_live import new_meeting
from .test_recorder_delivery import ack, frame, register, socket


def cut_tail(make_client, source='browser', earlier=False, kept=800):
    c = make_client()
    mid = new_meeting(c, source=source)
    with socket(c, mid) as ws:
        register(ws, 'mic')
        ws.send_bytes(frame('mic', 0, 30000, 1))
        ack(ws, 'mic', 1600)
        if earlier:
            ws.send_bytes(frame('mic', 1600, 40000, 2))
            ack(ws, 'mic', 3200)
    meetings = state_of(c).meetings
    folder = meetings.session_path(meetings.require(mid))
    c.__exit__(None, None, None)
    with (folder / 'mic.wav').open('r+b') as f:
        f.truncate(WAV_HEADER_BYTES + 2 * kept)
    return make_client(), mid


@requires_vad
@pytest.mark.parametrize('finish', ['replay', 'stop', 'expire', 'late', 'partial'])
@pytest.mark.parametrize('kept', [0, 800])
def test_browser_tail_after_two_restarts(make_client, finish, kept):
    c, mid = cut_tail(make_client, kept=kept)
    for restart in range(2):
        if restart:
            c.__exit__(None, None, None)
            c = make_client()
        row = c.get(f'/api/v1/meetings/{mid}').json()
        assert row['capture_status'] == 'recovered' and not row.get('capture_gap')
        assert state_of(c).hub.sessions[mid].stored == {'mic': kept}
        assert not state_of(c).meetings.require(mid)['capture_gap']

    if finish == 'expire':
        async def expire():
            await state_of(c).hub.sessions[mid].stop(expired=True)
        c.portal.call(expire)
    else:
        with socket(c, mid) as ws:
            register(ws, 'mic')
            if finish != 'stop':
                first = 1600 if finish == 'late' else kept
                data = frame('mic', first, 30000 + first // 16, 1)
                ws.send_bytes(data[:-800*2] if finish == 'partial' else data)
                ack(ws, 'mic', first + (800 if finish == 'partial' else 1600))
            ws.send_json({'type': 'stop'})
    expected = 'ready' if kept or finish not in ('stop', 'expire') else 'failed'
    row = wait_status(c, mid, expected, timeout=5)
    assert row['status'] == expected
    assert not state_of(c).meetings.require(mid)['replay_tails']
    if finish == 'replay' or finish == 'partial' and kept == 800:
        assert row['capture_status'] == 'recovered' and not row.get('capture_gap')
    else:
        assert row['capture_status'] == 'incomplete'
        at = 30000 + (800 if finish == 'partial' else kept) // 16
        assert row['capture_gaps'] == [{'track': 'mic', 'at_ms': at}]


@requires_vad
@pytest.mark.parametrize('source,earlier', [('api', False), ('browser', True)])
def test_irrecoverable_loss_is_immediate(make_client, source, earlier):
    c, mid = cut_tail(make_client, source, earlier)
    row = c.get(f'/api/v1/meetings/{mid}').json()
    assert row['capture_status'] == 'incomplete'
    assert row['capture_gaps'] == [{'track': 'mic', 'at_ms': 30050}]


@requires_vad
def test_partial_replay_on_disk_before_next_database_checkpoint(make_client):
    c, mid = cut_tail(make_client)
    meetings = state_of(c).meetings
    folder = meetings.session_path(meetings.require(mid))
    c.__exit__(None, None, None)
    # More PCM survived than the last track row knows about.
    with (folder / 'mic.wav').open('ab') as f:
        f.write(bytes(400 * 2))
    c = make_client()
    c.portal.call(state_of(c).hub.stop, mid)
    row = wait_status(c, mid, 'ready', timeout=5)
    assert row['capture_gaps'] == [{'track': 'mic', 'at_ms': 30075}]
