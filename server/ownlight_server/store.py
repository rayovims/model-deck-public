"""Server settings, the audit trail and measured load times, in one SQLite file.

The file keeps the name and tables of the guard that Ownlight grew out of, so
an existing state directory can be reused as it is; tables this server does not
use are left untouched.
"""
import sqlite3
import statistics
import time
from contextlib import contextmanager, closing
from pathlib import Path


class Conflict(Exception):
    pass


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as c:
            c.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
              action TEXT NOT NULL, subject TEXT NOT NULL, detail TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS load_times (
              id INTEGER PRIMARY KEY AUTOINCREMENT, model TEXT NOT NULL,
              seconds INTEGER NOT NULL, at INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS load_times_model ON load_times(model,id);
            """)
            c.execute('PRAGMA optimize')

    def connect(self):
        c = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    @contextmanager
    def tx(self):
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def query(self, sql, args=()):
        with closing(self.connect()) as c:
            return [dict(r) for r in c.execute(sql, args)]

    def execute(self, sql, args=()):
        with self.tx() as c:
            return c.execute(sql, args).rowcount

    def audit(self, action, subject='', detail=''):
        self.execute('INSERT INTO audit(at,action,subject,detail) VALUES(?,?,?,?)',
                     (int(time.time()), action, subject, detail[:300]))

    def setting(self, key, default='0'):
        rows = self.query('SELECT value FROM settings WHERE key=?', (key,))
        return rows[0]['value'] if rows else default

    def set_setting(self, key, value):
        self.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(value)))

    def assert_operator(self):
        if self.setting('quarantine') == '1':
            raise Conflict('Cleanup needs attention. Model changes remain locked until recovery succeeds.')

    def record_load(self, model, seconds, now=None):
        now = int(time.time()) if now is None else now
        self.execute('INSERT INTO load_times(model,seconds,at) VALUES(?,?,?)', (model, max(1, int(seconds)), now))

    def typical_load_seconds(self, model):
        """Median of the last five measured loads for this model, or None when nothing was measured yet."""
        rows = self.query('SELECT seconds FROM load_times WHERE model=? ORDER BY id DESC LIMIT 5', (model,))
        if not rows: return None
        return int(round(statistics.median(r['seconds'] for r in rows)))
