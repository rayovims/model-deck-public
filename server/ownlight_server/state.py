"""Ownlight administrative data and passive request measurements.

Admission lives in the server; this database only records. Request metadata
contains no message content. Payload previews are separately encrypted, and HTTP
headers are excluded.
"""
import codecs
import json
import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from .insights import Capture, api_name
from .sessions import SessionStore


class DeckStore(SessionStore):
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            for name in ("downloads", "artifacts", "requests", "request_details", "chats", "profiles", "settings", "image_jobs"):
                db.execute(f"CREATE TABLE IF NOT EXISTS {name}(id TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL)")
            self.init_sessions(db)
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db: yield db
        finally:
            db.close()

    def put(self, table, ident, value):
        assert table in ("downloads", "artifacts", "requests", "request_details", "chats", "profiles", "settings", "image_jobs")
        with self.connect() as db:
            db.execute(f"INSERT INTO {table} VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value,updated=excluded.updated",
                       (ident, json.dumps(value, ensure_ascii=False, allow_nan=False), time.time()))

    def get(self, table, ident):
        assert table in ("downloads", "artifacts", "requests", "request_details", "chats", "profiles", "settings", "image_jobs")
        with self.connect() as db:
            row = db.execute(f"SELECT value FROM {table} WHERE id=?", (ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def all(self, table, limit=500, since=0):
        assert table in ("downloads", "artifacts", "requests", "request_details", "chats", "profiles", "settings", "image_jobs")
        with self.connect() as db:
            rows = db.execute(f"SELECT value FROM {table} WHERE updated>? ORDER BY updated DESC LIMIT ?", (since, limit)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def delete(self, table, ident=None):
        assert table in ("downloads", "artifacts", "requests", "request_details", "chats", "profiles", "settings", "image_jobs")
        with self.connect() as db:
            if ident is None:
                db.execute(f"DELETE FROM {table}")
            else:
                db.execute(f"DELETE FROM {table} WHERE id=?", (ident,))

    def prune(self):
        with self.connect() as db:
            db.execute("DELETE FROM request_details WHERE updated<? OR id NOT IN (SELECT id FROM requests ORDER BY updated DESC LIMIT 500)",
                       (time.time() - 72 * 3600,))


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


class Trace:
    def __init__(self, store, ident, model, source, cold=False, seal=None, queued=False, context=None, meta=None):
        self.store = store
        t = time.time()
        self.data = dict(id=ident, model=model, source=source, status="queued" if queued else "loading" if cold else "processing",
                         startedAt=t, updatedAt=t, completedAt=None, cold=cold,
                         promptTokens=None, completionTokens=None, ttftMs=None, decodeTps=None,
                         promptTps=None, promptProgress=None, finishReason=None, error=None,
                         phaseStartedAt=t, processingStartedAt=None, generatedChunks=0,
                         responseBytes=0, round=0, detailsAvailable=False,
                         queuedAt=t if queued else None, admittedAt=None if queued else t, queuedMs=None,
                         contextTotal=context, contextUsed=None, cacheTokens=None, decodeTpsEstimated=False,
                         promptProgressSource=None)
        self.data.update(meta or {})
        self.data['sessionId'] = store.current_session()
        self.prior = dict(totalCompletionTokens=0, totalPromptTokens=0, unmeasuredRounds=0,
                          decodeRateSum=0.0, decodeRateCount=0, promptRateSum=0.0, promptRateCount=0)
        self.seal = seal
        self.capture = Capture() if seal and source == 'personal' else None
        self.first = self.last = None
        self.round_first = None
        self.first_in_round = self.last_in_round = None
        self.round_chunks = 0
        self.tail = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.saved = 0
        self.deleted = False
        self.terminal = False
        self.save(force=True)

    def save(self, force=False):
        if self.deleted:
            return
        t = time.time()
        self.data.update(self.round_totals())
        self.data["updatedAt"] = t
        if force or t - self.saved >= 0.3:
            if self.capture and self.capture.rounds:
                self.store.put('request_details', self.data['id'], {'sealed': self.seal(self.capture.public())})
            self.store.put('requests', self.data['id'], self.data)
            self.saved = t

    def round_totals(self):
        totals = dict(self.prior)
        for field, target in (('completionTokens', 'totalCompletionTokens'), ('promptTokens', 'totalPromptTokens')):
            if number(self.data.get(field)): totals[target] += self.data[field]
        if self.data.get('round') and self.data.get('completionTokens') is None:
            totals['unmeasuredRounds'] += 1
        for field, prefix in (('decodeTps', 'decode'), ('promptTps', 'prompt')):
            value = self.data.get(field)
            if number(value) and (prefix != 'decode' or not self.data.get('decodeTpsEstimated')):
                totals[prefix + 'RateSum'] += value
                totals[prefix + 'RateCount'] += 1
        return totals

    def admit(self, cold):
        """A queued request received its sequence; first-token time counts from here."""
        if self.terminal:
            return
        t = time.time()
        self.data.update(cold=cold, status="loading" if cold else "processing", phaseStartedAt=t, admittedAt=t,
                         queuedMs=(t - self.data["queuedAt"]) * 1000 if self.data.get("queuedAt") else None)
        self.save(force=True)

    def phase(self, value):
        if not self.terminal and self.round_first is None:
            if self.data['status'] != value:
                self.data.update(status=value, phaseStartedAt=time.time())
            if value == 'processing' and self.data['processingStartedAt'] is None:
                self.data['processingStartedAt'] = time.time()
            self.save()

    def measured_prefill(self, total, processed, cache, time_ms):
        """Prompt progress the server measured from the runtime's scheduler counters.

        vLLM sends no progress events, so this never reaches the capture: the
        request inspector keeps showing only what the runtime actually sent.
        """
        if self.terminal or self.round_first is not None or self.data['status'] not in ('loading', 'processing'):
            return
        self.data['promptProgress'] = {'total': total, 'processed': processed, 'cache': cache, 'time_ms': time_ms}
        self.data['promptProgressSource'] = 'counters'
        self.data['promptTokens'] = total
        self.data['cacheTokens'] = cache
        if time_ms > 0 and processed > cache:
            self.data['promptTps'] = (processed - cache) * 1000 / time_ms
        self.phase('processing')

    def prefill_size(self, total, cache):
        """The prompt's measured size, before this model's cache gauge has a scale."""
        if self.terminal or self.round_first is not None or self.data['status'] not in ('loading', 'processing'):
            return
        self.data['promptTokens'] = total
        self.data['cacheTokens'] = cache
        self.data['promptProgressSource'] = 'calibrating'
        self.phase('processing')

    def prefill_shared(self):
        """More than one request is prefilling on this model, so its counters cannot be split between them."""
        self.prefill_unavailable('shared')

    def prefill_unmeasured(self):
        """The runtime had already taken this prompt when the measurement began."""
        self.prefill_unavailable('unmeasured')

    def prefill_unavailable(self, reason):
        if self.terminal or self.round_first is not None or self.data['status'] not in ('loading', 'processing'):
            return
        if self.data['promptProgress'] is None:
            self.data['promptProgressSource'] = reason
            self.save()

    def begin(self, path, payload, engine):
        if self.terminal or self.deleted: return
        if self.capture:
            self.capture.end()
            self.capture.begin(path, payload, engine)
        self.prior = self.round_totals()
        self.first_in_round = self.last_in_round = None
        self.round_chunks = 0
        self.round_first = None
        self.tail = ''
        self.decoder.reset()
        first = self.data['round'] == 0
        loading = first and self.data['cold']
        self.data.update(endpoint=path, method='POST', api=api_name(path), engine=engine,
                         stream=bool(payload.get('stream', path in ('/api/chat', '/api/generate'))),
                         round=self.data['round'] + 1, httpStatus=None, promptProgress=None,
                         promptProgressSource=None,
                         promptTokens=None, completionTokens=None, promptTps=None, decodeTps=None,
                         cacheTokens=None, contextUsed=None, decodeTpsEstimated=False,
                         status='loading' if loading else 'processing', phaseStartedAt=time.time(),
                         processingStartedAt=None if loading else time.time(),
                         detailsAvailable=self.capture is not None)
        self.save(force=True)

    def headers(self, status):
        self.data['httpStatus'] = status
        if self.capture: self.capture.headers(status)
        self.save(force=True)

    def event(self, value):
        if not isinstance(value, dict) or self.terminal:
            return
        if self.capture and not self.deleted: self.capture.event(value)
        if value.get("error"):
            self.finish("failed", "The model rejected the request or its connection ended.")
            return
        progress = value.get("prompt_progress")
        if isinstance(progress, dict) and all(number(progress.get(k)) for k in ("total", "processed", "cache", "time_ms")):
            total, processed, cache = (progress[k] for k in ("total", "processed", "cache"))
            if total > 0 and cache <= processed <= total:
                self.data["promptProgress"] = {k: progress[k] for k in ("total", "processed", "cache", "time_ms")}
                self.data['promptProgressSource'] = 'stream'
                self.data['promptTokens'] = total
                if progress["time_ms"] > 0:
                    self.data["promptTps"] = (processed - cache) * 1000 / progress["time_ms"]
                self.phase("processing")
        choices = value.get("choices")
        delta = None
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta") or choices[0].get("message")
            if choices[0].get("text"):
                delta = {"content": choices[0]["text"]}
            reason = choices[0].get("finish_reason")
            if isinstance(reason, str) and reason in ("stop", "length", "tool_calls", "content_filter", "function_call"):
                self.data["finishReason"] = reason
        if isinstance(value.get("message"), dict):
            delta = value["message"]
        if value.get("response"):
            delta = {"content": value["response"]}
        if value.get('type') == 'content_block_delta':
            raw = value.get('delta') or {}
            delta = {'content': raw.get('text') or raw.get('partial_json'), 'thinking': raw.get('thinking')}
        if value.get('type') == 'message_start' and isinstance(value.get('message'), dict):
            usage = value['message'].get('usage') or {}
            if number(usage.get('input_tokens')): self.data['promptTokens'] = usage['input_tokens']
        if isinstance(delta, dict) and any(delta.get(k) for k in ("content", "reasoning_content", "reasoning", "thinking", "tool_calls")):
            t = time.time()
            self.first = self.first or t
            self.round_first = self.round_first or t
            self.last = t
            self.first_in_round = self.first_in_round or t
            self.last_in_round = t
            self.round_chunks += 1
            self.data["ttftMs"] = (self.first - (self.data.get("admittedAt") or self.data["startedAt"])) * 1000
            self.data['generatedChunks'] += 1
            if self.data['status'] != 'generating':
                self.data.update(status='generating', phaseStartedAt=t)
        usage = value.get("usage") or {}
        if isinstance(usage, dict):
            for source, target in (("prompt_tokens", "promptTokens"), ("completion_tokens", "completionTokens"),
                                   ('input_tokens', 'promptTokens'), ('output_tokens', 'completionTokens')):
                if number(usage.get(source)):
                    self.data[target] = usage[source]
        if number(value.get("eval_count")):
            self.data["completionTokens"] = value["eval_count"]
        if number(value.get("prompt_eval_count")):
            self.data["promptTokens"] = value["prompt_eval_count"]
        timings = value.get("timings")
        measured = False
        if isinstance(timings, dict):
            if number(timings.get("predicted_n")): self.data["completionTokens"] = timings["predicted_n"]
            if number(timings.get("cache_n")): self.data["cacheTokens"] = timings["cache_n"]
            if number(timings.get("prompt_n")) and self.data["promptProgress"] is None:
                self.data["promptTokens"] = timings["prompt_n"] + (timings["cache_n"] if number(timings.get("cache_n")) else 0)
            for source, target in (("prompt_per_second", "promptTps"), ("predicted_per_second", "decodeTps")):
                if number(timings.get(source)):
                    self.data[target] = timings[source]
            measured = number(timings.get("predicted_per_second"))
        tokens = self.data["completionTokens"]
        if measured:
            self.data["decodeTpsEstimated"] = False
        elif self.first_in_round and self.last_in_round > self.first_in_round:
            # Live rate: exact once a token count exists, otherwise from chunks and labelled as an estimate.
            if tokens and tokens > 1:
                self.data.update(decodeTps=(tokens - 1) / (self.last_in_round - self.first_in_round), decodeTpsEstimated=False)
            elif tokens is None and self.round_chunks > 1:
                self.data.update(decodeTps=(self.round_chunks - 1) / (self.last_in_round - self.first_in_round), decodeTpsEstimated=True)
        if self.data["promptTokens"] is not None:
            self.data["contextUsed"] = self.data["promptTokens"] + (tokens if tokens is not None else self.data["generatedChunks"])
        self.save()

    def feed(self, block):
        self.data['responseBytes'] += len(block)
        self.tail += self.decoder.decode(block)
        # A trace is observational and bounded even for malformed upstream streams.
        if len(self.tail) > 1024 * 1024:
            self.tail = ""
            return
        while "\n" in self.tail:
            line, self.tail = self.tail.split("\n", 1)
            self.line(line)

    def line(self, line):
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line or line == "[DONE]" or line.startswith(":"):
            return
        try:
            self.event(json.loads(line))
        except (ValueError, TypeError):
            pass

    def finish(self, status, error=None):
        if self.terminal:
            return
        if self.tail:
            tail, self.tail = self.tail, ""
            self.line(tail)
        if self.terminal:
            return
        self.terminal = True
        if self.capture: self.capture.end()
        self.data.update(status=status, completedAt=time.time(), error=error)
        self.save(force=True)
