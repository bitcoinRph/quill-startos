"""The shipped database and the boundary between live capture and private notes."""
import ast
import sqlite3
import shutil
import subprocess

from quill_server.db import Database, MIGRATIONS
from quill_server.features.shares import SCHEMA
from .conftest import requires_vad, state_of, wait_status
from .llm_fake import FakeLlm, LLM
from .test_recorder_delivery import ack, frame, register, socket
from .test_note_jobs import settle


def test_shipped_database(tmp_path):
    # Also works in a source tarball. In a full checkout compare the actual release SQL.
    script = MIGRATIONS[0]
    tag = 'startos-v0.2.2-0'
    if shutil.which('git') and not subprocess.run(['git', 'rev-parse', '--verify', '--quiet', tag], capture_output=True).returncode:
        src = subprocess.check_output(['git', 'show', tag + ':server/quill_server/db.py'])
        script, = next(ast.literal_eval(n.value) for n in ast.parse(src).body
                       if isinstance(n, ast.AnnAssign) and n.value and ast.unparse(n.target) == 'MIGRATIONS')
        assert script == MIGRATIONS[0]
        print('Using release SQL:', tag)
    path = tmp_path / 'quill.db'
    conn = sqlite3.connect(path)
    conn.executescript(script + 'PRAGMA user_version=1;')
    conn.executescript(SCHEMA + """
    INSERT INTO meetings(id,title,session_dir,created_at,updated_at,user_notes_md,ai_notes_md,ai_notes_source)
        VALUES ('m','Résumé','dir','then','now','私のメモ','## Published','llm');
    INSERT INTO tracks(meeting_id,id,kind,speaker) VALUES ('m','t','mic','Ana');
    INSERT INTO segments(meeting_id,track_id,seq,speaker,start_ms,end_ms,text) VALUES ('m','t',1,'Ana',0,800,'café');
    INSERT INTO shares(id,meeting_id,token_sha256,created_at) VALUES ('s','m','sample','now');
    """)
    conn.row_factory = sqlite3.Row
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 1
    rows = {t: [dict(r) for r in conn.execute('SELECT * FROM ' + t)] for t in ('meetings','tracks','segments','shares')}
    conn.close()
    for launch in range(2):
        db = Database(path)
        assert db.scalar('PRAGMA user_version') == 3 and db.scalar('PRAGMA integrity_check') == 'ok'
        assert not db.query('PRAGMA foreign_key_check')
        for table, records in rows.items():
            assert db.query('SELECT ' + ','.join(records[0]) + ' FROM ' + table) == records
        assert db.scalar("SELECT text FROM segments_fts WHERE segments_fts MATCH 'cafe'") == 'café'
        db.close()
        if launch:
            assert path.read_bytes() == first
        else:
            first = path.read_bytes()


@requires_vad
def test_default_continuation_and_grace(make_client):
    fake = FakeLlm('Planning')
    c = make_client(auto_notes=True, notes_client=fake.client(), **LLM)
    s = state_of(c)
    title = ''
    for i in range(2):
        row = c.post('/api/v1/meetings', json={'source':'browser', 'title':'', 'fallback_title':title}).json()
        mid = row['id']
        assert row['title'].startswith('Meeting ') and (not i or row['title'] == title)
        title = row['title'] + ' (continued)'
        with socket(c, mid) as ws:
            register(ws, 'mic')
            ws.send_bytes(frame('mic', 0, 0, 1))
            ack(ws, 'mic', 1600)
        s.meetings.replace_segments(mid, [dict(track_id='mic', speaker='me', start_ms=0, end_ms=100, text='hi ' * 55)])
        c.portal.call(s.notes.auto_generate, mid)
        assert s.meetings.require(mid)['status'] == 'live' and s.notes.job_status(mid)['state'] == 'none'
        assert len(fake.requests) == 2 * i
        c.post(f'/api/v1/meetings/{mid}/stop')
        assert wait_status(c, mid, 'ready')['status'] == 'ready'
        settle(c)
        draft = s.meetings.note_draft(mid)
        assert draft and draft['title'] == 'Planning'
