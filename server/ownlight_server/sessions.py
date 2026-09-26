"""Durable monitor sessions. These records never admit physical work."""
import json
import secrets
import time


class SessionStore:
    def init_sessions(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, name TEXT NOT NULL, started REAL NOT NULL, ended REAL)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_session ON sessions((1)) WHERE ended IS NULL")
        db.execute("CREATE INDEX IF NOT EXISTS requests_session ON requests(json_extract(value,'$.sessionId'), json_extract(value,'$.startedAt'))")
        db.execute("CREATE INDEX IF NOT EXISTS requests_updated ON requests(updated)")
        if not db.execute('SELECT 1 FROM sessions LIMIT 1').fetchone():
            started = db.execute("SELECT min(json_extract(value,'$.startedAt')) FROM requests").fetchone()[0]
            ident = secrets.token_hex(12)
            db.execute('INSERT INTO sessions VALUES(?,?,?,NULL)',
                       (ident, 'Imported history' if started is not None else 'Session 1', started or time.time()))
            db.execute("UPDATE requests SET value=json_set(value,'$.sessionId',?)", (ident,))

    def recover_requests(self):
        with self.connect() as db:
            now = time.time()
            db.execute("""UPDATE requests SET value=json_set(value,'$.status','cancelled',
                '$.completedAt',?,'$.updatedAt',?,'$.error','The agent restarted.'), updated=?
                WHERE json_extract(value,'$.status') NOT IN ('completed','failed','cancelled','rejected')""",
                (now, now, now))

    def current_session(self):
        with self.connect() as db:
            return db.execute('SELECT id FROM sessions WHERE ended IS NULL').fetchone()[0]

    def new_session(self):
        now, ident = time.time(), secrets.token_hex(12)
        with self.connect() as db:
            db.execute('UPDATE sessions SET ended=? WHERE ended IS NULL', (now,))
            count = db.execute('SELECT count(*) FROM sessions').fetchone()[0]
            db.execute('INSERT INTO sessions VALUES(?,?,?,NULL)', (ident, f'Session {count + 1}', now))
        return {'id': ident}

    def clear_sessions(self):
        with self.connect() as db:
            db.execute('DELETE FROM request_details')
            db.execute('DELETE FROM requests')
            db.execute('DELETE FROM sessions')
            db.execute('INSERT INTO sessions VALUES(?,?,?,NULL)', (secrets.token_hex(12), 'Session 1', time.time()))

    def sessions(self):
        with self.connect() as db:
            db.row_factory = __import__('sqlite3').Row
            rows = db.execute("""
                SELECT s.id, s.name, s.started AS startedAt, s.ended AS endedAt,
                    count(r.id) AS requestCount,
                    coalesce(sum(coalesce(json_extract(r.value,'$.totalCompletionTokens'),json_extract(r.value,'$.completionTokens'))),0) AS outputTokens,
                    coalesce(sum(coalesce(json_extract(r.value,'$.totalPromptTokens'),json_extract(r.value,'$.promptTokens'))),0) AS inputTokens,
                    coalesce(sum(CASE WHEN r.id IS NOT NULL AND (json_extract(r.value,'$.completionTokens') IS NULL OR json_extract(r.value,'$.unmeasuredRounds') > 0 OR (json_extract(r.value,'$.round') > 1 AND json_extract(r.value,'$.totalCompletionTokens') IS NULL)) THEN 1 ELSE 0 END),0) AS missingOutputCounts,
                    coalesce(sum(json_extract(r.value,'$.status') IN ('failed','rejected')),0) AS errors,
                    coalesce(sum(json_extract(r.value,'$.completedAt') IS NULL AND r.id IS NOT NULL),0) AS activeRequests,
                    avg((json_extract(r.value,'$.completedAt') - json_extract(r.value,'$.startedAt')) * 1000) AS averageDurationMs,
                    avg(json_extract(r.value,'$.ttftMs')) AS averageTtftMs,
                    avg(json_extract(r.value,'$.queuedMs')) AS averageQueuedMs,
                    sum(coalesce(json_extract(r.value,'$.decodeRateSum'),CASE WHEN coalesce(json_extract(r.value,'$.decodeTpsEstimated'),0)=0 THEN json_extract(r.value,'$.decodeTps') END)) * 1.0 /
                        nullif(sum(coalesce(json_extract(r.value,'$.decodeRateCount'),CASE WHEN coalesce(json_extract(r.value,'$.decodeTpsEstimated'),0)=0 AND json_extract(r.value,'$.decodeTps') IS NOT NULL THEN 1 ELSE 0 END)),0) AS averageDecodeTps,
                    sum(coalesce(json_extract(r.value,'$.promptRateSum'),json_extract(r.value,'$.promptTps'))) * 1.0 /
                        nullif(sum(coalesce(json_extract(r.value,'$.promptRateCount'),CASE WHEN json_extract(r.value,'$.promptTps') IS NOT NULL THEN 1 ELSE 0 END)),0) AS averagePromptTps
                FROM sessions s LEFT JOIN requests r ON json_extract(r.value,'$.sessionId')=s.id
                GROUP BY s.id ORDER BY s.started DESC
            """).fetchall()
        return {'sessions': [dict(row) for row in rows], 'serverTime': time.time()}

    def request_page(self, session=None, since=0, before=None):
        where, args = ['updated>?'], [since]
        if session:
            where.append("json_extract(value,'$.sessionId')=?")
            args.append(session)
        if before:
            where.append("(json_extract(value,'$.startedAt'),id)<(?,?)")
            args.extend(before)
        # Incremental pages must not drop updates when more than 500 rows changed.
        limit = '' if since else ' LIMIT 501'
        with self.connect() as db:
            rows = db.execute("SELECT value FROM requests WHERE " + ' AND '.join(where) +
                              " ORDER BY json_extract(value,'$.startedAt') DESC,id DESC" + limit, args).fetchall()
        values = [json.loads(row[0]) for row in rows]
        more = not since and len(values) > 500
        values = values[:500] if more else values
        last = values[-1] if more else None
        return {'requests': [{k: v for k, v in row.items() if k != 'sealed'} for row in values],
                'nextBefore': f"{last['startedAt']}:{last['id']}" if last else None}
