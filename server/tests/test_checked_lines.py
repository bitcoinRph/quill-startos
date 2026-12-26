"""An acknowledgement belongs only to the exact private line and its evidence."""
from .conftest import seed_meeting, sign_in, state_of, use_key


def test_checked_line_follows_unchanged_words_only(make_client):
    client = make_client()
    mid = seed_meeting(client, [('Kay', 0, 5000, 'Parts are $90.'), ('Em', 6000, 9000, 'Yes.')])
    state = state_of(client)
    path = f'/api/v1/meetings/{mid}/notes/draft'
    text = 'Cost $99 [0:00]'
    d = state.meetings.save_notes(mid, text, 'agent')
    assert d is not None
    key = d['review_keys']['1']
    body = dict(version=d['version'], markdown=text, checked=[key, 'unknown'])
    assert client.patch(path, json=body).status_code == 401
    sign_in(client)
    saved = client.patch(path, json=body).json()
    assert saved['checked'] == [key] and client.get(path).json()['draft'] == saved
    assert client.patch(path, json=body).status_code == 409
    assert client.get(path).headers['cache-control'] == 'no-store'
    use_key(client)
    assert key not in client.get(path).text and client.get(path).json()['draft'] is None
    sign_in(client)
    moved = client.patch(path, json=dict(version=saved['version'], markdown='## Parts\n' + text)).json()
    assert moved['checked'] == [key] and moved['review_keys'] == {'2': key}
    changed = client.patch(path, json=dict(version=moved['version'], markdown=text + '!')).json()
    assert changed['warnings'] and not changed['checked']
    checked = client.patch(path, json=dict(version=changed['version'], markdown=changed['markdown'],
                                           checked=[changed['review_keys']['1']])).json()
    assert checked['checked']
    state.db.execute("UPDATE segments SET speaker='Jules' WHERE meeting_id=? AND start_ms=0", (mid,))
    assert not client.get(path).json()['draft']['checked']
    replaced = state.meetings.store_draft(state.meetings.notes_snapshot(mid, checked['version']), text)
    assert not replaced['checked']
    assert client.post(path + '/publish', json=dict(version=replaced['version'], markdown=text)).is_success
    assert client.get(path).json()['draft'] is None
    assert state.meetings.require(mid)['ai_notes_md'] == text
