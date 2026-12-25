"""What the server does between requests (board #134): owner polls answered from memory until something changes,
readings that overlapping polls share, and background displays that refresh only while someone watches."""
import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, HEAD, PARTNER, PAIR, PC
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from model_deck_server import state as state_module
from model_deck_server.comfy import Comfy
from model_deck_server.sessions import LEGACY
from model_deck_server.state import DeckStore, Trace
from model_deck_server.store import Conflict, Store
from test_parallel import LLAMA_METRICS

# The session totals as the server computed them before #134: one pass over the request history per session.
PER_SESSION = """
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
        sum(coalesce(json_extract(r.value,'$.decodeTokenSum'),{legacy_decode_tokens})) * 1000.0 /
            nullif(sum(coalesce(json_extract(r.value,'$.decodeMsSum'),{legacy_decode_ms})),0) AS averageDecodeTps,
        sum(coalesce(json_extract(r.value,'$.prefillTokenSum'),{legacy_prefill_tokens})) * 1000.0 /
            nullif(sum(coalesce(json_extract(r.value,'$.prefillMsSum'),{legacy_prefill_ms})),0) AS averagePromptTps
    FROM sessions s LEFT JOIN requests r ON json_extract(r.value,'$.sessionId')=s.id
    GROUP BY s.id ORDER BY s.started DESC
""".format(**{k: v.replace('json_extract(value', 'json_extract(r.value') for k, v in LEGACY.items()})


@contextmanager
def connections():
    """Every SQLite connection opened inside the block, by path."""
    opened, real = [], sqlite3.connect

    def connect(path, *args, **kwargs):
        opened.append(str(path))
        return real(path, *args, **kwargs)
    with patch.object(state_module.sqlite3, 'connect', connect):
        yield opened


class StoreMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'model-deck.sqlite'
        self.db = DeckStore(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_polls_between_writes_read_small_tables_from_memory(self):
        self.db.put('profiles', 'deck-a', {'id': 'deck-a', 'name': 'A'})
        self.db.put('settings', 'model:deck-a', {'parameters': {}})
        self.db.get('profiles', 'deck-a'), self.db.get('settings', 'model:deck-a')
        with connections() as opened:
            for _ in range(5):
                self.assertEqual(self.db.get('profiles', 'deck-a')['name'], 'A')
                self.assertEqual([r['id'] for r in self.db.all('profiles')], ['deck-a'])
                self.assertIsNone(self.db.get('settings', 'missing'))
        self.assertEqual(opened, [])

    def test_a_write_by_any_path_is_read_back_at_once(self):
        self.db.put('profiles', 'deck-a', {'id': 'deck-a', 'name': 'A'})
        self.assertEqual(self.db.get('profiles', 'deck-a')['name'], 'A')
        DeckStore(self.path).put('profiles', 'deck-a', {'id': 'deck-a', 'name': 'B'})  # another store on the same file
        self.assertEqual(self.db.get('profiles', 'deck-a')['name'], 'B')
        with self.db.connect() as db:  # raw SQL, as the session and recovery code writes
            db.execute("UPDATE profiles SET value=json_set(value,'$.name','C')")
        self.assertEqual(self.db.get('profiles', 'deck-a')['name'], 'C')
        self.assertEqual(self.db.all('profiles')[0]['name'], 'C')
        self.db.delete('profiles', 'deck-a')
        self.assertIsNone(self.db.get('profiles', 'deck-a'))
        self.assertEqual(self.db.all('profiles'), [])

    def test_rows_read_from_memory_are_copies(self):
        self.db.put('downloads', 'd', {'id': 'd', 'targets': {'head': {'bytes': 1}}})
        row = self.db.get('downloads', 'd')
        row['targets']['head']['bytes'] = 99
        self.db.all('downloads')[0]['targets'].clear()
        self.assertEqual(self.db.get('downloads', 'd')['targets'], {'head': {'bytes': 1}})

    def test_all_orders_limits_and_filters_as_sqlite_does(self):
        with self.db.connect() as db:
            for n, updated in enumerate([5.0, 1.0, 9.0, 3.0, 7.0, 2.0]):
                db.execute('INSERT INTO artifacts VALUES(?,?,?)', (f'a{n}', json.dumps({'id': f'a{n}'}), updated))
        for limit, since in ((500, 0), (3, 0), (2, 2.5), (10, 9.0), (1, 6.9)):
            with sqlite3.connect(self.path) as raw:
                expected = [json.loads(v) for (v,) in raw.execute('SELECT value FROM artifacts WHERE updated>? ORDER BY updated DESC LIMIT ?', (since, limit))]
            self.assertEqual(self.db.all('artifacts', limit, since), expected, (limit, since))

    def test_a_write_from_outside_this_process_is_read_within_cache_seconds(self):
        self.db.put('settings', 'usage', {'since': None})
        self.assertEqual(self.db.get('settings', 'usage'), {'since': None})
        with sqlite3.connect(self.path) as outside:
            outside.execute('UPDATE settings SET value=? WHERE id=?', (json.dumps({'since': '2026-10-11'}), 'usage'))
        self.assertEqual(self.db.get('settings', 'usage'), {'since': None})
        with patch.object(state_module, 'CACHE_SECONDS', 0):
            self.assertEqual(self.db.get('settings', 'usage'), {'since': '2026-10-11'})

    def test_request_history_and_chats_are_never_held_as_tables(self):
        self.db.put('requests', 'r' * 24, {'id': 'r' * 24, 'startedAt': 1})
        self.db.put('chats', 'c' * 24, {'id': 'c' * 24, 'sealed': 'x'})
        self.db.get('requests', 'r' * 24), self.db.get('chats', 'c' * 24), self.db.all('requests'), self.db.all('chats')
        self.assertFalse([name for name in self.db.memos if name in ('table:requests', 'table:chats', 'table:request_details')])


class SessionTotalsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'model-deck.sqlite'
        self.db = DeckStore(self.path)
        with self.db.connect() as db:
            db.execute('DELETE FROM sessions')
            for n, (ident, ended) in enumerate((('s1', 20.0), ('s2', 40.0), ('s3', None), ('empty', 50.0))):
                db.execute('INSERT INTO sessions VALUES(?,?,?,?)', (ident, f'Session {n + 1}', 10.0 * (n + 1), ended))
            rows = [
                dict(sessionId='s1', startedAt=10, completedAt=12.5, status='completed', completionTokens=100, promptTokens=900, ttftMs=300,
                     decodeTps=40.0, promptTps=900.0),
                dict(sessionId='s1', startedAt=11, completedAt=None, status='generating', completionTokens=None, promptTokens=50, round=2,
                     decodeTps=10.0, decodeTpsEstimated=True),
                dict(sessionId='s1', startedAt=12, completedAt=14, status='failed', totalCompletionTokens=7, totalPromptTokens=70, round=3,
                     unmeasuredRounds=1, decodeRateSum=60.0, decodeRateCount=2, promptRateSum=500.0, promptRateCount=1, queuedMs=40),
                dict(sessionId='s2', startedAt=21, completedAt=29, status='rejected', round=2, completionTokens=5),
                dict(sessionId='s2', startedAt=22, completedAt=23, status='completed', completionTokens=20, promptTokens=30, promptTps=55.5),
                dict(sessionId='s3', startedAt=31, completedAt=33, status='cancelled'),
                dict(sessionId='gone', startedAt=41, completedAt=42, status='completed', completionTokens=1),
                dict(startedAt=43, completedAt=44, status='completed', completionTokens=2),
            ]
            for n, row in enumerate(rows):
                db.execute('INSERT INTO requests VALUES(?,?,?)', (f'{n:024x}', json.dumps({'id': f'{n:024x}', **row}), row['startedAt']))

    def tearDown(self):
        self.tmp.cleanup()

    def reference(self):
        with sqlite3.connect(self.path) as raw:
            raw.row_factory = sqlite3.Row
            return [dict(row) for row in raw.execute(PER_SESSION)]

    def test_one_pass_totals_equal_the_per_session_join(self):
        self.assertEqual(self.db.sessions()['sessions'], self.reference())
        self.assertEqual([s['requestCount'] for s in self.db.sessions()['sessions']], [0, 1, 2, 3])

    def test_totals_are_read_again_only_after_a_request_or_session_is_written(self):
        first = self.db.sessions()['sessions']
        self.assertEqual(self.db.current_session(), 's3')
        with connections() as opened:
            self.assertEqual(self.db.sessions()['sessions'], first)
            self.db.current_session()
        self.assertEqual(opened, [])
        trace = Trace(self.db, 'f' * 24, 'model', 'personal')  # a new request in the open session
        trace.event({'usage': {'completion_tokens': 9, 'prompt_tokens': 3}})
        trace.finish('completed')
        totals = {s['id']: s for s in self.db.sessions()['sessions']}
        self.assertEqual(totals['s3']['requestCount'], 2)
        self.assertEqual(totals['s3']['outputTokens'], 9)
        self.assertEqual(self.db.sessions()['sessions'], self.reference())
        new = self.db.new_session()['id']
        self.assertEqual(self.db.current_session(), new)
        self.assertEqual(self.db.sessions()['sessions'][0]['id'], new)
        self.assertEqual(self.db.sessions()['sessions'], self.reference())

    def test_session_rows_handed_out_are_copies(self):
        self.db.sessions()['sessions'][0]['name'] = 'changed'
        self.assertEqual(self.db.sessions()['sessions'][0]['name'], 'Session 4')


class ChatListTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name))
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.deck = s.deck_runtime()

    async def asyncTearDown(self):
        await self.deck.close()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def before(self):
        """The chat list as the server built it before #134, from every chat's whole row."""
        return [self.deck.chat_summary(r) for r in self.deck.db.all('chats', 100)]

    async def test_the_list_matches_whole_rows_and_follows_every_change(self):
        chats = [self.deck.new_chat(MODEL)['id'] for _ in range(3)]
        await asyncio.sleep(0.01)
        self.deck.db.put('chats', chats[0], {**self.deck.db.get('chats', chats[0]), 'sealedTitle': s.seal('Renamed'), 'updatedAt': time.time()})
        self.assertEqual(self.deck.chats(), self.before())
        self.assertEqual(self.deck.chats()[0]['title'], 'Renamed')
        with connections() as opened:
            self.deck.chats()
        self.assertEqual(opened, [])
        self.deck.db.delete_chat(chats[1])
        self.assertNotIn(chats[1], [c['id'] for c in self.deck.chats()])
        self.assertEqual(self.deck.chats(), self.before())

    async def test_a_deleted_chat_leaves_the_list_in_memory_at_once(self):
        ident = self.deck.new_chat(MODEL)['id']
        self.deck.chats()
        sealed = self.deck.db.get('chats', ident)['sealedTitle']
        self.deck.db.delete_chat(ident)
        self.assertFalse([kept for kept in self.deck.db.memos.values() if sealed in json.dumps(kept[2], default=str)])


class SharedReadingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name), machines=[HEAD, PARTNER], groups=[PAIR])
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(404)))
        self.deck = s.deck_runtime()
        self.reads = []

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def slow_reading(self, cmd):
        self.reads.append(cmd[0])
        await asyncio.sleep(0.05)
        return {'online': True, 'powerWatts': 30.0}

    async def slow_disk(self, *args, timeout=30):
        self.reads.append(args[0])
        await asyncio.sleep(0.05)
        return json.dumps({'total': 10 ** 12, 'free': 4 * 10 ** 11})

    async def test_overlapping_polls_share_one_reading_of_the_head_pair(self):
        with patch.object(s, 'read_machine', self.slow_reading):
            readings = await asyncio.gather(*(s.telemetry() for _ in range(6)))
            self.assertEqual(sorted(self.reads), ['python3', 'ssh'])  # one per machine, not one per poll
            self.assertTrue(all(r == readings[0] for r in readings))
            await s.telemetry()
            self.assertEqual(len(self.reads), 2)  # still fresh
            s.RT.machines_at = 0
            await s.telemetry()
            self.assertEqual(len(self.reads), 4)

    async def test_a_poll_that_hangs_up_leaves_the_shared_reading_running(self):
        with patch.object(s, 'read_machine', self.slow_reading):
            first = asyncio.create_task(s.telemetry())
            await asyncio.sleep(0.01)
            second = asyncio.create_task(s.telemetry())
            await asyncio.sleep(0.01)
            first.cancel()
            self.assertEqual([m['id'] for m in await second], ['head', 'worker'])
            self.assertEqual(len(self.reads), 2)

    async def test_programs_and_periodic_writes_never_hold_the_event_loop(self):
        """While a model loads from the server's own disk, each took seconds, and no client was answered meanwhile."""
        used, started, start = [], [], subprocess.Popen

        def noted(*args, **kwargs):
            used.append(threading.get_ident())
            started.append(start(*args, **kwargs))
            return started[-1]
        with patch.object(subprocess, 'Popen', noted):
            self.assertEqual(await s.read_machine([sys.executable, '-c', 'print(\'{"online": true}\')']), {'online': True})
            self.assertEqual(await s.read_machine([sys.executable, '-c', 'print("no reading")']), {'online': False})
            self.assertEqual(await self.deck.command(sys.executable, '-c', 'print("read")'), 'read\n')
            with self.assertRaisesRegex(Conflict, '^The check failed: no such model$'):
                await self.deck.command(sys.executable, '-c', 'import sys; sys.exit("no such model")', failure='The check failed')
            with self.assertRaises(TimeoutError):
                await self.deck.command(sys.executable, '-c', 'import time; time.sleep(60)', timeout=.3)
        self.assertEqual(await asyncio.to_thread(started[-1].wait, 5), -9)  # The one that took too long is gone.
        write = lambda *_: used.append(threading.get_ident())
        with patch.object(s, 'read_machine', self.slow_reading), patch.object(self.deck.db, 'prune', write), \
                patch.object(self.deck.db, 'add_energy', write):
            await self.deck.tick()
            for at in (1000.0, 1015.0):
                s.RT.machines_at, s.RT.machines = at, [{'id': 'head', 'online': True, 'powerWatts': 50.0}]
                with patch.object(s, 'telemetry', AsyncMock(return_value=s.RT.machines)):
                    await self.deck.sample_power()
        self.assertGreaterEqual(len(used), 7)
        self.assertNotIn(threading.get_ident(), used)

    async def test_overlapping_disk_polls_share_one_reading_and_keep_it_a_minute_while_idle(self):
        with patch.object(self.deck, 'command', self.slow_disk):
            disks = await asyncio.gather(*(self.deck.disk_state() for _ in range(5)))
            self.assertEqual(self.reads, ['ssh'])  # the partner's disk, once
            self.assertTrue(all([d['id'] for d in listed] == ['head', 'worker'] for listed in disks))
            self.deck.disk_at = time.time() - 30
            await self.deck.disk_state()
            self.assertEqual(len(self.reads), 1)
            self.deck.download_tasks['fixture'] = asyncio.get_running_loop().create_future()
            try:
                await self.deck.disk_state()  # a download is writing: 10 s
            finally:
                self.deck.download_tasks.pop('fixture').cancel()
            self.assertEqual(len(self.reads), 2)

    async def test_disks_changed_during_a_reading_are_read_again(self):
        with patch.object(self.deck, 'command', self.slow_disk):
            reading = asyncio.create_task(self.deck.disk_state())
            await asyncio.sleep(0.01)
            self.deck.forget_disks()  # a deletion finished while the reading was on its way
            await reading
            self.assertEqual(self.deck.disk_at, 0)
            await self.deck.disk_state()
            self.assertEqual(len(self.reads), 2)
            self.assertGreater(self.deck.disk_at, 0)

    async def test_reservations_follow_downloads_between_readings(self):
        with patch.object(self.deck, 'command', self.slow_disk):
            self.assertEqual({d['id']: d['reserved'] for d in await self.deck.disk_state()}, {'head': 0, 'worker': 0})
            self.deck.db.put('downloads', 'a' * 24, {'id': 'a' * 24, 'status': 'downloading', 'total': 1000, 'destinations': ['head', 'worker'],
                                                     'targets': {'head': {'bytes': 200}}})
            self.assertEqual({d['id']: d['reserved'] for d in await self.deck.disk_state()}, {'head': 800, 'worker': 1000})
            self.assertEqual(len(self.reads), 1)

    async def test_typical_load_times_are_read_once_until_a_load_is_recorded(self):
        store = Store(Path(self.tmp.name) / 'loads.sqlite')
        store.record_load('m', 100)
        with patch.object(store, 'query', wraps=store.query) as query:
            for _ in range(5):
                self.assertEqual(store.typical_load_seconds('m'), 100)
            self.assertEqual(query.call_count, 1)
            store.record_load('m', 300)
            self.assertEqual(store.typical_load_seconds('m'), 200)
            self.assertEqual(query.call_count, 2)


class WatchTests(unittest.IsolatedAsyncioTestCase):
    """The scheduler's pass refreshes ComfyUI's index and the runtimes' counters only while an owner client watches."""
    MANAGED = 'deck-' + 'f' * 16

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name), machines=[HEAD, PC], groups=[], resident=True)
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'read_machine', AsyncMock(return_value={'online': True}))]
        for p in self.patches: p.start()
        self.paths, self.queue = [], []

        def answer(req):
            self.paths.append(req.url.path)
            path = req.url.path
            if path == '/running': return httpx.Response(200, json={'running': [{'model': self.MANAGED, 'state': 'ready'}]})
            if path == '/v1/models': return httpx.Response(200, json={'data': []})
            if path.endswith('/metrics'): return httpx.Response(200, text=LLAMA_METRICS)
            if path.endswith('/props'): return httpx.Response(200, json={'total_slots': 4})
            if path == '/system_stats': return httpx.Response(200, json={'system': {}, 'devices': []})
            if path == '/queue': return httpx.Response(200, json={'queue_running': self.queue, 'queue_pending': []})
            if path == '/object_info': return httpx.Response(200, json={'CheckpointLoaderSimple': {'input': {'required': {'ckpt_name': [['fixture-sdxl.safetensors']]}}}})
            return httpx.Response(404)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        self.deck = s.deck_runtime()
        self.deck.power_sampled = time.time() + 3600  # the ledger's power reading is not under test
        self.deck.db.put('profiles', self.MANAGED, {'id': self.MANAGED, 'engine': 'llama.cpp', 'profile': {'context': 4096}, 'parallel': 4})
        instance = {'id': 'fixture-comfy', 'name': 'Fixture ComfyUI', 'machine': PC['id'], 'url': 'http://fixture.invalid:8188', 'workflows': []}
        self.deck.comfy = Comfy(self.deck, [instance])
        self.deck.comfy.instances = {instance['id']: instance}

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def tick(self):
        await self.deck.tick()
        if self.deck.comfy.task:
            await self.deck.comfy.task

    async def test_nobody_watching_lists_what_runs_but_reads_no_counters_or_comfyui(self):
        self.deck.comfy.jobs_open = False
        await self.tick()
        self.assertIn('/running', self.paths)  # admission's view of the fleet stays fresh
        self.assertFalse([p for p in self.paths if p.endswith(('/metrics', '/props')) or p in ('/system_stats', '/queue', '/object_info')])
        self.assertEqual(self.deck.runtime_metrics, {})

    async def test_a_state_read_starts_both_and_they_stop_once_nobody_reads_it(self):
        self.deck.comfy.jobs_open = False
        await self.deck.state()
        await self.tick()
        self.assertTrue([p for p in self.paths if p.endswith('/metrics')])
        self.assertIn('/queue', self.paths)
        self.assertEqual(list(self.deck.runtime_metrics), [self.MANAGED])
        self.deck.watched_at -= 31
        self.paths.clear()
        self.deck.comfy.due = 0
        await self.tick()
        self.assertEqual(self.deck.runtime_metrics, {})  # dropped, never shown stale later
        self.assertNotIn('/queue', self.paths)
        self.assertFalse([p for p in self.paths if p.endswith('/metrics')])

    async def test_comfyui_work_keeps_its_index_running_while_nobody_watches(self):
        self.deck.comfy.jobs_open = False
        self.deck.comfy.last_busy.add('fixture-comfy')
        self.queue = [[0, 'prompt', {}, {}, []]]
        await self.tick()
        self.assertIn('/queue', self.paths)
        self.queue = []
        self.deck.comfy.due = 0
        await self.tick()  # the queue emptied: nothing left to reconcile
        self.assertFalse(self.deck.comfy.working())

    async def test_a_restart_reconciles_jobs_once_before_backing_off(self):
        self.assertTrue(self.deck.comfy.working())
        await self.tick()
        self.assertIn('/queue', self.paths)
        self.assertFalse(self.deck.comfy.working())

    async def test_admission_probes_never_fetch_the_node_catalog_again(self):
        comfy = self.deck.comfy
        await comfy.refuse(PC['id'])
        self.assertEqual(self.paths.count('/object_info'), 1)  # an instance never read before
        comfy.model_info['fixture-comfy'] = (0, comfy.model_info['fixture-comfy'][1])  # a minute and more ago
        for _ in range(3):
            await comfy.refuse(PC['id'])
        self.assertEqual(self.paths.count('/object_info'), 1)
        row = comfy.rows['fixture-comfy']
        self.assertEqual(row['checkpoints'], ['fixture-sdxl.safetensors'])  # the cached catalog still fills the row
        self.assertEqual([(m['family'], m['checkpoint']) for m in row['models']], [('sd', 'fixture-sdxl.safetensors')])
        await comfy.index()
        self.assertEqual(self.paths.count('/object_info'), 2)
        self.assertEqual([m['family'] for m in comfy.rows['fixture-comfy']['models']], ['sd'])


class OwnerResponseTests(unittest.TestCase):
    def test_plain_values_encode_as_fastapi_did(self):
        value = {'models': [{'id': 'm', 'context': 4096, 'ratio': 0.5, 'tags': ('a', 'b'), 'none': None, 'ok': True}], 'text': 'Spark ☃',
                 'nested': {'1': [1, 2.5, {'deep': []}]}}
        self.assertEqual(s.plain_json(value).body, JSONResponse(jsonable_encoder(value)).body)
        self.assertEqual(s.plain_json([1, 'two']).body, JSONResponse(jsonable_encoder([1, 'two'])).body)

    def test_values_json_cannot_take_go_through_fastapis_encoder(self):
        value = {'paths': {Path('/tmp/a')}, 'when': b'bytes'}
        self.assertEqual(s.plain_json(value).body, JSONResponse(jsonable_encoder(value)).body)

    def test_responses_pass_through(self):
        response = JSONResponse({'error': 'x'}, status_code=404)
        self.assertIs(s.plain_json(response), response)
        self.assertIsNone(s.plain_json(None))


if __name__ == '__main__':
    unittest.main()
