"""Server settings, the audit trail and measured load times, in one SQLite file.

The file keeps the name and tables of the guard that Model Deck grew out of, so
an existing state directory can be reused as it is; tables this server does not
use are left untouched.
"""
import logging
import sqlite3
import statistics
import time
from contextlib import contextmanager, closing
from pathlib import Path

log = logging.getLogger("model-deck")


class Conflict(Exception):
    status = 409


class Unreadable(Conflict):
    """A request body this server cannot read, which sending again cannot fix."""
    status = 400


# What to do about each way SQLite can fail on the file itself, by its error name's prefix. Any other error is a
# mistake in the server's own SQL and propagates as it is.
REMEDIES = {
    ("SQLITE_CORRUPT", "SQLITE_NOTADB"): "Restore a backup or move the damaged file aside, then restart.",
    ("SQLITE_BUSY", "SQLITE_LOCKED"): "Another process holds it: check that only one Model Deck server uses this state folder, then retry.",
    ("SQLITE_FULL",): "Free up space on its disk, then retry.",
    ("SQLITE_CANTOPEN", "SQLITE_READONLY", "SQLITE_PERM", "SQLITE_AUTH"):
        "Make it and its folder readable and writable by the server's user, then restart.",
    ("SQLITE_IOERR", "SQLITE_NOLFS", "SQLITE_PROTOCOL"): "Check the disk it is on, then retry.",
}


class StateError(Exception):
    """A state database that SQLite cannot open, read or write."""
    def __init__(self, path, reason, remedy):
        super().__init__(f"The state database {path} cannot be used: {reason}. {remedy}")


@contextmanager
def state_errors(path):
    """SQLite's errors on the file at path as a StateError that names it and what to do."""
    try:
        yield
    except sqlite3.Error as exc:
        name = getattr(exc, "sqlite_errorname", "")  # Set only on an error SQLite itself raised.
        remedy = next((remedy for names, remedy in REMEDIES.items() if name.startswith(names)), None)
        if remedy is None: raise
        raise StateError(path, exc, remedy) from exc


def warn_if_empty(path):
    """SQLite takes an empty file for a new database. A state file that was truncated would then start over silently."""
    if Path(path).is_file() and Path(path).stat().st_size == 0:
        log.warning("The state database %s is empty, so it starts fresh. If it held settings or history, stop the server and restore a backup.", path)


LOAD_TIMES_SECONDS = 60  # The catalog asks for every model's typical load each refresh; only a recorded load changes it.


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.load_times = {}  # model -> (monotonic time read, typical seconds or None)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        warn_if_empty(path)
        with state_errors(self.path), closing(self.connect()) as c:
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
            CREATE TABLE IF NOT EXISTS model_added (
              model TEXT PRIMARY KEY, at INTEGER, source TEXT);
            """)
            # Whether the model had answered when its time was taken. Rows by a server before 2.3.13 say nothing.
            if 'answered' not in [r['name'] for r in c.execute('PRAGMA table_info(load_times)')]:
                c.execute('ALTER TABLE load_times ADD COLUMN answered INTEGER')
            c.execute('PRAGMA optimize')

    def connect(self):
        c = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    @contextmanager
    def tx(self):
        with state_errors(self.path):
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
        with state_errors(self.path), closing(self.connect()) as c:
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

    def record_load(self, model, seconds, now=None, answered=True):
        now = int(time.time()) if now is None else now
        self.execute('INSERT INTO load_times(model,seconds,at,answered) VALUES(?,?,?,?)', (model, max(1, int(seconds)), now, int(answered)))
        self.load_times.pop(model, None)

    def typical_load_seconds(self, model, believable=0):
        """Median of the last five loads that ended with the model's answer. Until there is one, the longest of the last
        five others that took at least believable seconds: those were timed until the runtime's check passed, which can be
        long before the weights are read. None when nothing was measured."""
        kept = self.load_times.get(model)
        if kept and time.monotonic() - kept[0] < LOAD_TIMES_SECONDS:
            return kept[1]
        rows = self.query('SELECT seconds FROM load_times WHERE model=? AND answered=1 ORDER BY id DESC LIMIT 5', (model,))
        if rows: typical = int(round(statistics.median(r['seconds'] for r in rows)))
        else: typical = max((r['seconds'] for r in self.query('SELECT seconds FROM load_times WHERE model=? ORDER BY id DESC LIMIT 5', (model,))
                             if r['seconds'] >= believable), default=None)
        self.load_times[model] = (time.monotonic(), typical)
        return typical

    def load_history(self, days=21):
        """model -> (first load, last load, loads in the last `days` days), read at most once a minute."""
        kept = getattr(self, '_history', None)
        if kept and time.monotonic() - kept[0] < LOAD_TIMES_SECONDS:
            return kept[1]
        since = int(time.time()) - days * 86400
        rows = self.query('SELECT model, MIN(at) AS first, MAX(at) AS last, SUM(at>=?) AS recent FROM load_times GROUP BY model', (since,))
        history = {r['model']: (r['first'], r['last'], r['recent'] or 0) for r in rows}
        self._history = (time.monotonic(), history)
        return history

    def added(self, model, backfill):
        """(unix seconds or None, source or None): when this model was first known. Stamped once, when it is first listed.
        backfill() gives (at, source) from what was already recorded, or (None, None)."""
        known = getattr(self, '_added', None)
        if known is None:
            known = self._added = {r['model']: (r['at'], r['source']) for r in self.query('SELECT model, at, source FROM model_added')}
        if model not in known:
            at, source = backfill()
            if at is None and self.setting('model_added.seeded') == '1':
                at, source = int(time.time()), 'seen'
            self.execute('INSERT OR IGNORE INTO model_added(model,at,source) VALUES(?,?,?)', (model, at, source))
            known[model] = (at, source)
        return known[model]

    def added_seeded(self, settle=120):
        """Two minutes after the first listing, a model never seen before counts as new."""
        if getattr(self, '_seeded', False): return
        first = getattr(self, '_listed_since', None)
        if first is None: self._listed_since = first = time.monotonic()
        if time.monotonic() - first < settle: return
        self._seeded = True
        if self.setting('model_added.seeded') != '1': self.set_setting('model_added.seeded', '1')
