from quill_server import live
from .conftest import state_of, wait_for
from .test_live import new_meeting


def test_no_socket_times_out_before_or_after_a_restart(make_client, monkeypatch):
    monkeypatch.setattr(live, 'BROWSER_GRACE_S', 0.25)
    c = make_client()
    first = new_meeting(c, source='browser')
    other = new_meeting(c, source='api')
    assert wait_for(lambda: state_of(c).meetings.require(first)['status'] == 'failed', 2)
    second = new_meeting(c, source='browser')
    state_of(c).db.execute("UPDATE meetings SET created_at='2000-01-01T00:00:00Z' WHERE id=?", (second,))
    c.__exit__(None, None, None)
    new = state_of(make_client())
    assert new.meetings.require(second)['status'] == 'failed'
    assert new.meetings.require(other)['status'] == 'scheduled'
    assert new.hub.live_count == 0
