import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from quill_server.db import Database, MIGRATIONS


def test_starts_take_the_write_lock_before_checking_either_schema(tmp_path, monkeypatch):
    path = tmp_path / 'upgrade.db'
    original = sqlite3.connect
    old = original(path)
    old.executescript('PRAGMA journal_mode=WAL;\n' + MIGRATIONS[0] + '\nPRAGMA user_version=1;')
    old.close()
    start = Barrier(2)
    checks = []

    class Traced(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == 'PRAGMA user_version' or sql.startswith('SELECT 1 FROM schema_features'):
                checks.append(self.in_transaction)
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: original(*a, factory=Traced, **kw))

    def upgrade(_):
        start.wait(timeout=5)
        db = Database(path)
        try:
            return db.apply('probe', "CREATE TABLE probe(x); INSERT INTO probe VALUES ('a;b');")
        finally:
            db.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(upgrade, range(2)))
    assert checks == [True] * 4
    assert sorted(results) == [False, True]
    with original(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == len(MIGRATIONS)
        assert conn.execute('SELECT * FROM probe').fetchall() == [('a;b',)]
