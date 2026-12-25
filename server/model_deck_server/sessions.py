"""Durable monitor sessions. These records never admit physical work."""
import json
import secrets
import sqlite3
import time

# Each session's totals in one pass over the request history. Joining sessions to requests on the session id read the
# whole history once per session (the planner scans requests for every row of the left join), 120 MB per call by
# 2026-10-13.
# Averages are tokens over time across replies. Rows written before replies carried their decode and prefill token
# sums count their last round: its tokens after the first over its rate, and its uncached prompt over its prompt rate.
DECODE_MEASURED = "coalesce(json_extract(value,'$.decodeTpsEstimated'),0)=0 AND json_extract(value,'$.decodeTps')>0 AND json_extract(value,'$.completionTokens')>1"
DECODE_TOKENS = "(json_extract(value,'$.completionTokens')-1)"
PREFILL_TOKENS = "(json_extract(value,'$.promptTokens')-coalesce(json_extract(value,'$.cacheTokens'),0))"
PREFILL_MEASURED = f"json_extract(value,'$.promptTps')>0 AND {PREFILL_TOKENS}>0"
LEGACY = dict(legacy_decode_tokens=f"CASE WHEN {DECODE_MEASURED} THEN {DECODE_TOKENS} END",
              legacy_decode_ms=f"CASE WHEN {DECODE_MEASURED} THEN {DECODE_TOKENS}*1000.0/json_extract(value,'$.decodeTps') END",
              legacy_prefill_tokens=f"CASE WHEN {PREFILL_MEASURED} THEN {PREFILL_TOKENS} END",
              legacy_prefill_ms=f"CASE WHEN {PREFILL_MEASURED} THEN {PREFILL_TOKENS}*1000.0/json_extract(value,'$.promptTps') END")
SESSIONS = """
    SELECT s.id, s.name, s.started AS startedAt, s.ended AS endedAt,
        coalesce(r.requestCount,0) AS requestCount, coalesce(r.outputTokens,0) AS outputTokens,
        coalesce(r.inputTokens,0) AS inputTokens, coalesce(r.missingOutputCounts,0) AS missingOutputCounts,
        coalesce(r.errors,0) AS errors, coalesce(r.activeRequests,0) AS activeRequests,
        r.averageDurationMs, r.averageTtftMs, r.averageQueuedMs, r.averageDecodeTps, r.averagePromptTps
    FROM sessions s LEFT JOIN (
        SELECT json_extract(value,'$.sessionId') AS sessionId,
            count(id) AS requestCount,
            sum(coalesce(json_extract(value,'$.totalCompletionTokens'),json_extract(value,'$.completionTokens'))) AS outputTokens,
            sum(coalesce(json_extract(value,'$.totalPromptTokens'),json_extract(value,'$.promptTokens'))) AS inputTokens,
            sum(CASE WHEN id IS NOT NULL AND (json_extract(value,'$.completionTokens') IS NULL OR json_extract(value,'$.unmeasuredRounds') > 0 OR (json_extract(value,'$.round') > 1 AND json_extract(value,'$.totalCompletionTokens') IS NULL)) THEN 1 ELSE 0 END) AS missingOutputCounts,
            sum(json_extract(value,'$.status') IN ('failed','rejected')) AS errors,
            sum(json_extract(value,'$.completedAt') IS NULL AND id IS NOT NULL) AS activeRequests,
            avg((json_extract(value,'$.completedAt') - json_extract(value,'$.startedAt')) * 1000) AS averageDurationMs,
            avg(json_extract(value,'$.ttftMs')) AS averageTtftMs,
            avg(json_extract(value,'$.queuedMs')) AS averageQueuedMs,
            sum(coalesce(json_extract(value,'$.decodeTokenSum'),{legacy_decode_tokens})) * 1000.0 /
                nullif(sum(coalesce(json_extract(value,'$.decodeMsSum'),{legacy_decode_ms})),0) AS averageDecodeTps,
            sum(coalesce(json_extract(value,'$.prefillTokenSum'),{legacy_prefill_tokens})) * 1000.0 /
                nullif(sum(coalesce(json_extract(value,'$.prefillMsSum'),{legacy_prefill_ms})),0) AS averagePromptTps
        FROM requests GROUP BY 1
    ) r ON r.sessionId=s.id
    ORDER BY s.started DESC
""".format(**LEGACY)


UNFINISHED = "json_extract(value,'$.status') NOT IN ('completed','failed','cancelled','rejected')"


class SessionStore:
    def init_sessions(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, name TEXT NOT NULL, started REAL NOT NULL, ended REAL)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_session ON sessions((1)) WHERE ended IS NULL")
        db.execute("CREATE INDEX IF NOT EXISTS requests_session ON requests(json_extract(value,'$.sessionId'), json_extract(value,'$.startedAt'))")
        db.execute("CREATE INDEX IF NOT EXISTS requests_updated ON requests(updated)")
        # The history is kept for ever. Its newest page and the requests a restart cut off are found without reading it.
        db.execute("CREATE INDEX IF NOT EXISTS requests_started ON requests(json_extract(value,'$.startedAt'), id)")
        db.execute(f"CREATE INDEX IF NOT EXISTS requests_unfinished ON requests(id) WHERE {UNFINISHED}")
        if not db.execute('SELECT 1 FROM sessions LIMIT 1').fetchone():
            started = db.execute("SELECT min(json_extract(value,'$.startedAt')) FROM requests").fetchone()[0]
            ident = secrets.token_hex(12)
            db.execute('INSERT INTO sessions VALUES(?,?,?,NULL)',
                       (ident, 'Imported history' if started is not None else 'Session 1', started or time.time()))
            db.execute("UPDATE requests SET value=json_set(value,'$.sessionId',?)", (ident,))

    def recover_requests(self):
        with self.connect() as db:
            now = time.time()
            db.execute(f"""UPDATE requests SET value=json_set(value,'$.status','cancelled',
                '$.completedAt',?,'$.updatedAt',?,'$.error','The agent restarted.'), updated=?
                WHERE {UNFINISHED}""", (now, now, now))

    def current_session(self):
        def read():
            with self.connect() as db:
                return db.execute('SELECT id FROM sessions WHERE ended IS NULL').fetchone()[0]
        return self.memo('current-session', ('sessions',), read)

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
        """Every session with its request totals. The totals change only when a request or a session is written, so
        a Developer page polling every two seconds reads them from memory while nothing runs."""
        def read():
            with self.connect() as db:
                db.row_factory = sqlite3.Row
                return tuple(dict(row) for row in db.execute(SESSIONS))
        rows = self.memo('sessions', ('requests', 'sessions'), read)
        return {'sessions': [dict(row) for row in rows], 'serverTime': time.time()}

    def request_page(self, session=None, since=0, before=None):
        where, args = (['updated>?'], [since]) if since else (['1'], [])
        if session:
            where.append("json_extract(value,'$.sessionId')=?")
            args.append(session)
        if before:
            # The first condition alone is one SQLite can look up in the index.
            where += ["json_extract(value,'$.startedAt')<=?", "(json_extract(value,'$.startedAt'),id)<(?,?)"]
            args += [before[0], *before]
        # Incremental pages must not drop updates when more than 500 rows changed.
        limit = '' if since else ' LIMIT 501'
        with self.connect() as db:
            # Sorted by their start, the changes would otherwise be looked for along the whole history.
            rows = db.execute("SELECT value FROM requests " + ('INDEXED BY requests_updated ' if since else '') + 'WHERE ' + ' AND '.join(where) +
                              " ORDER BY json_extract(value,'$.startedAt') DESC,id DESC" + limit, args).fetchall()
        values = [json.loads(row[0]) for row in rows]
        more = not since and len(values) > 500
        values = values[:500] if more else values
        last = values[-1] if more else None
        return {'requests': [{k: v for k, v in row.items() if k != 'sealed'} for row in values],
                'nextBefore': f"{last['startedAt']}:{last['id']}" if last else None}
