import asyncio
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
import support
from support import MODEL, s, sse
from test_parallel import Held
from model_deck_server.state import DeckStore, Trace
from model_deck_server.check_progress import check, cursors, midway
from model_deck_server.prefill import SGLANG_LOADS, CacheScale, PrefillProgress, StreamMeasurements, counters, sglang_totals


class TranslatedMeasurements(unittest.TestCase):
    def test_unknown_cache_changed_prompt_and_late_updates_do_not_move_the_cursor(self):
        meter = StreamMeasurements()
        def observe(**fields):
            p = dict(total=8192, processed=4096, cache=2048)
            return meter.observe({'prompt_progress': {**p, **fields}})
        for value in (None, True, -1, 4097, 1.5, '1'):
            self.assertIsNone(observe(cache=value))
        self.assertEqual(observe(other='ignored'), dict(total=8192, processed=4096, cache=2048))
        for changed in [dict(cache=0), dict(total=9000), dict(processed=9000), dict(processed=3000)]:
            self.assertIsNone(observe(**changed))
        self.assertIsNone(meter.observe({'choices': [{'delta': {'reasoning_content': 'next'}}]}))
        self.assertIsNone(observe(processed=8192))
        self.assertIsNotNone(StreamMeasurements().observe({'prompt_progress': dict(total=8, cache=0, processed=3)}))


class CheckProgressTests(unittest.TestCase):
    def test_only_a_reading_partway_through_the_prompt_passes(self):
        def stream(*processed):
            return [b'event: ping\n', *(b'data: ' + json.dumps({'type': 'ping', 'prompt_progress': {
                'total': 8000, 'cache': 1000, 'processed': n}}).encode() + b'\n' for n in processed)]
        self.assertTrue(midway(cursors(stream(1000, 4000, 8000))[0]))
        self.assertFalse(midway(cursors(stream(1000, 8000))[0]))
        self.assertEqual(cursors([b'data: {"type":"error","error":{"message":"The model stopped."}}\n']), ([], 'The model stopped.'))

    def test_readings_the_server_took_beside_the_reply_count_with_its_key(self):
        ident, finished = 'c' * 24, threading.Event()
        readings = iter([None, dict(total=8000, processed=0, cache=0), dict(total=8000, processed=4096, cache=0)])

        class Deck(BaseHTTPRequestHandler):
            def log_message(self, *_): pass

            def do_POST(self):  # The gateway answers with the request's id at once; this runtime streams no progress.
                self.rfile.read(int(self.headers['content-length']))
                self.send_response(200)
                self.send_header('X-Model-Deck-Request', ident)
                self.end_headers()
                finished.wait(5)
                self.wfile.write(b'data: {"type":"message_stop"}\n\n')

            def do_GET(self):
                if self.headers['authorization'] != 'Bearer key' or not self.path.endswith('/requests/' + ident):
                    return self.send_error(401)
                progress = next(readings, None)
                if progress and progress['processed']:
                    threading.Timer(.1, finished.set).start()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'promptProgress': progress}).encode())

        deck = ThreadingHTTPServer(('127.0.0.1', 0), Deck)
        threading.Thread(target=deck.serve_forever, daemon=True).start()
        self.addCleanup(deck.server_close)
        self.addCleanup(deck.shutdown)
        origin = f'http://127.0.0.1:{deck.server_port}'
        passed, detail = check(origin, 'm', origin, 'key')
        self.assertTrue(passed, detail)
        self.assertIn('2 readings taken by the server', detail)
        # Without the key only the reply can be read, and it holds none.
        self.assertEqual(check(origin, 'm', origin, '')[0], False)


def dgpp(*prompts):
    """dgpp's /metrics while it reads these prompts, each (total, processed, cached, milliseconds)."""
    return json.dumps({'object': 'metrics', 'prefill': {'requests': [
        dict(id=f'chatcmpl-{n}', slot=n, prompt_tokens=total, processed_tokens=processed, cached_tokens=cached,
             computed_tokens=processed - cached, remaining_tokens=total - processed, elapsed_ms=ms)
        for n, (total, processed, cached, ms) in enumerate(prompts)], 'prompt_tokens': sum(p[0] for p in prompts)}})


def sglang(cache, compute):
    """SGLang's /metrics; a mode that has counted nothing yet is left out, as its client library leaves it out."""
    modes = [('prefill_cache', cache), ('prefill_compute', compute), ('decode', 900)]
    return '\n'.join(['# TYPE sglang:realtime_tokens_total counter',
                      *(f'sglang:realtime_tokens_total{{engine_type="unified",mode="{mode}",model_name="m",tp_rank="0"}} {float(n)}'
                        for mode, n in modes if n), 'sglang:num_running_reqs{model_name="m"} 1.0', ''])


def loads(left):
    return json.dumps({'dp_rank_count': 1, 'loads': [{'dp_rank': 0, 'num_running_reqs': 1, 'num_waiting_uncached_tokens': left}]})


def metrics(queries, hits, usage, running=1, waiting=0):
    return '\n'.join([
        '# HELP vllm:prefix_cache_queries_total Prefix cache queries.',
        f'vllm:prefix_cache_queries_total{{engine="0",model_name="m"}} {queries}',
        f'vllm:prefix_cache_hits_total{{engine="0",model_name="m"}} {hits}',
        f'vllm:kv_cache_usage_perc{{engine="0",model_name="m"}} {usage}',
        f'vllm:num_requests_running{{engine="0",model_name="m"}} {running}',
        f'vllm:num_requests_waiting{{engine="0",model_name="m"}} {waiting}',
        '',
    ])


class CountersTests(unittest.TestCase):
    def test_missing_counter_reads_as_unsupported(self):
        self.assertIsNotNone(counters(metrics(0, 0, 0.0)))
        text = metrics(0, 0, 0.0).replace('vllm:kv_cache_usage_perc', 'vllm:other_perc')
        self.assertIsNone(counters(text))


class CacheScaleTests(unittest.TestCase):
    def test_a_finished_prefill_sets_the_scale_and_nothing_else_does(self):
        scale = CacheScale()
        self.assertIsNone(scale.tokens(0.1))
        for tokens, usage in ((0, 0.2), (1000, 0), (-5, 0.2)):
            scale.learn(tokens, usage)
            self.assertIsNone(scale.tokens(0.1))
        scale.learn(120000, 0.2)
        self.assertEqual(scale.tokens(0.1), 60000)
        self.assertEqual(scale.tokens(0.0), 0)
        self.assertEqual(scale.tokens(-0.1), 0)


class PrefillProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DeckStore(Path(self.tmp.name) / 'deck.sqlite')
        self.trace = Trace(self.db, 'b' * 24, 'deck-a', 'personal', seal=s.seal)
        self.trace.begin('/v1/chat/completions', {'stream': True}, 'vllm')

    def tearDown(self):
        self.tmp.cleanup()

    def run_samples(self, readings, alone=True, scale=None):
        if scale is None:
            scale = CacheScale()
            scale.learn(100000, 1.0)  # 100,000 prompt tokens per unit of the gauge.
        progress = PrefillProgress(self.trace, None, lambda: alone, lambda: alone, scale, interval=0)
        for text in readings:
            if not progress.sample(counters(text)):
                return progress, False
        return progress, True

    def test_chunked_prefill_reports_measured_percentage(self):
        progress, alive = self.run_samples([
            metrics(1000, 400, 0.30, running=0),
            metrics(1000 + 32768, 400 + 8192, 0.30),
            metrics(1000 + 32768, 400 + 8192, 0.30 + 0.04096),
            metrics(1000 + 32768, 400 + 8192, 0.30 + 0.12288),
        ])
        self.assertEqual(progress.total, 32768)
        self.assertEqual(progress.cache, 8192)
        self.assertEqual(self.trace.data['promptProgress'],
                         {'total': 32768, 'processed': 8192 + 12288, 'cache': 8192,
                          'time_ms': self.trace.data['promptProgress']['time_ms']})
        self.assertEqual(self.trace.data['promptProgressSource'], 'counters')
        self.assertEqual(self.trace.data['promptTokens'], 32768)
        self.assertTrue(alive)

    def test_an_uncalibrated_model_reports_the_size_without_a_percentage(self):
        progress, alive = self.run_samples([
            metrics(0, 0, 0.1, running=0),
            metrics(40000, 1000, 0.2),
        ], scale=CacheScale())
        self.assertTrue(alive)
        self.assertIsNone(self.trace.data['promptProgress'])
        self.assertEqual(self.trace.data['promptTokens'], 40000)
        self.assertEqual(self.trace.data['cacheTokens'], 1000)
        self.assertEqual(self.trace.data['promptProgressSource'], 'calibrating')

    def test_the_first_reading_after_the_prompt_calibrates_the_model(self):
        scale = CacheScale()
        progress = PrefillProgress(self.trace, None, lambda: True, lambda: True, scale, interval=0)
        for text in (metrics(0, 0, 0.1, running=0), metrics(40000, 0, 0.2)):
            self.assertTrue(progress.sample(counters(text)))
        self.assertIsNone(scale.tokens_per_unit)
        self.trace.event({'choices': [{'delta': {'content': 'hi'}}]})  # First token: prompt done.
        self.assertFalse(progress.sample(counters(metrics(40000, 0, 0.5))))
        self.assertEqual(scale.tokens_per_unit, 40000 / 0.4)
        self.assertEqual(scale.tokens(0.2), 20000)

    def test_a_request_that_never_produced_a_token_teaches_nothing(self):
        scale = CacheScale()
        progress = PrefillProgress(self.trace, None, lambda: True, lambda: True, scale, interval=0)
        for text in (metrics(0, 0, 0.1, running=0), metrics(40000, 0, 0.2)):
            progress.sample(counters(text))
        self.trace.finish('cancelled')
        self.assertIsNone(scale.tokens_per_unit)

    def test_a_cache_that_shrinks_is_never_read_as_negative_progress(self):
        self.run_samples([
            metrics(0, 0, 0.5, running=0),
            metrics(4096, 0, 0.4),
        ])
        self.assertEqual(self.trace.data['promptProgress']['processed'], 0)

    def test_completed_prefill_stops_the_measurement(self):
        _, alive = self.run_samples([
            metrics(0, 0, 0.0, running=0),
            metrics(4096, 0, 0.0),
            metrics(4096, 0, 0.9),
        ])
        self.assertFalse(alive)
        self.assertEqual(self.trace.data['promptProgress']['processed'], 4096)

    def test_another_admitted_request_is_never_attributed_to_this_one(self):
        progress, alive = self.run_samples([metrics(0, 0, 0.0, running=1)], alone=False)
        self.assertFalse(alive)
        self.assertIsNone(self.trace.data['promptProgress'])
        self.assertEqual(self.trace.data['promptProgressSource'], 'shared')

    def test_this_request_already_scheduled_reports_no_percentage(self):
        # The scheduler can admit the prompt before the first counter reading;
        # its length is then behind the baseline, so nothing is claimed.
        progress, alive = self.run_samples([metrics(4096, 1024, 0.0, running=1)])
        self.assertFalse(alive)
        self.assertIsNone(progress.total)
        self.assertIsNone(self.trace.data['promptProgress'])
        self.assertEqual(self.trace.data['promptProgressSource'], 'unmeasured')

    def test_a_second_admission_ends_the_measurement(self):
        progress, alive = self.run_samples([
            metrics(0, 0, 0.0, running=0),
            metrics(4096, 0, 0.01),
            metrics(9000, 0, 0.02, running=1, waiting=1),
        ])
        self.assertFalse(alive)
        self.assertEqual(progress.total, 4096)
        self.assertEqual(self.trace.data['promptProgress']['processed'], 1000)
        self.assertEqual(self.trace.data['promptProgressSource'], 'counters')

    def test_a_runtime_without_counters_leaves_progress_unknown(self):
        readings = [None]
        progress = PrefillProgress(self.trace, lambda path: asyncio.sleep(0, readings.pop(0)),
                                   lambda: True, lambda: True, CacheScale(), interval=0)
        asyncio.run(progress.run())
        self.assertIsNone(self.trace.data['promptProgress'])

    def measure(self, readings, only_prompt=lambda: True):
        """Runs the whole measurement over readings of (metrics, loads). A callable happens instead of a reading."""
        readings = iter(readings)

        async def read(path):
            if path == SGLANG_LOADS:
                return self.left
            for reading in readings:
                if callable(reading):
                    reading()
                    continue
                text, self.left = reading if isinstance(reading, tuple) else (reading, None)
                return text
        self.trace.data['admittedAt'] = time.time() - 60
        # Neither runtime needs the model to itself: replies being written beside this prompt change nothing.
        asyncio.run(PrefillProgress(self.trace, read, lambda: False, only_prompt, CacheScale(), interval=0).run())
        return self.trace.data['promptProgress'], self.trace.data['promptProgressSource']

    def reply(self):
        self.trace.event({'choices': [{'delta': {'content': 'hi'}}]})

    def test_dgpp_reports_its_own_exact_counts(self):
        progress, source = self.measure([dgpp(), dgpp((100000, 40000, 32768, 20.5)), dgpp((100000, 57344, 32768, 12000.0))])
        self.assertEqual(progress, dict(total=100000, processed=57344, cache=32768, time_ms=12000.0))
        self.assertEqual(source, 'runtime')
        self.assertEqual((self.trace.data['promptTokens'], self.trace.data['cacheTokens']), (100000, 32768))
        self.assertAlmostEqual(self.trace.data['promptTps'], (57344 - 32768) / 12)

    def test_dgpp_never_shows_another_requests_prompt(self):
        ours, other = (100000, 4096, 0, 900.0), (7000, 2048, 0, 500.0)
        self.assertEqual(self.measure([dgpp(other, ours)]), (None, 'shared'))
        # Listed alone, but another of our requests is still waiting for its turn: it could be either's.
        self.assertEqual(self.measure([dgpp(other)], only_prompt=lambda: False), (None, 'shared'))
        # A cancelled prompt is listed until its chunk ends. It began before this request did.
        self.assertEqual(self.measure([dgpp((90000, 30000, 0, 75000.0))]), (None, 'shared'))
        # Its counts are absolute, so once the other prompt is done this one is measured.
        progress, source = self.measure([dgpp(other, ours), dgpp((100000, 8192, 0, 2000.0))])
        self.assertEqual((progress['processed'], source), (8192, 'runtime'))

    def test_dgpp_is_not_read_again_once_the_reply_starts(self):
        progress, _ = self.measure([dgpp((9000, 4096, 0, 900.0)), self.reply, dgpp((9000, 8192, 0, 1800.0)),
                                    lambda: self.fail('read after the first token')])
        self.assertEqual(progress['processed'], 4096)

    def test_sglang_adds_up_what_it_has_read_and_what_is_left(self):
        self.assertEqual(sglang_totals(sglang(0, 5000)), (0, 5000))
        self.assertIsNone(sglang_totals(metrics(0, 0, 0.0)))
        progress, source = self.measure([
            (sglang(700, 50000), loads(0)),
            (sglang(700, 50000), loads(93904)),  # Admitted, nothing read yet.
            (sglang(6844, 58192), loads(85712)),
            (sglang(6844, 58192), loads(85712)),
            (sglang(6844, 66384), loads(77520)),
        ])
        self.assertEqual({**progress, 'time_ms': 0}, dict(total=100048, processed=22528, cache=6144, time_ms=0))
        self.assertEqual(source, 'runtime')

    def test_a_chunk_that_finishes_between_sglangs_two_answers_is_not_shown(self):
        start = (sglang(0, 0), loads(0))
        torn = (sglang(0, 8192), loads(24576))  # 8,192 of 40,960 were read, then 16,384, then the rest was asked for.
        self.assertEqual(self.measure([start, torn]), (None, None))
        progress, _ = self.measure([start, torn, (sglang(0, 16384), loads(24576)), (sglang(0, 24576), loads(16384))])
        self.assertEqual((progress['total'], progress['processed']), (40960, 24576))

    def test_sglang_never_counts_another_requests_prompt(self):
        reading = [(sglang(0, 8192), loads(32768)), (sglang(0, 16384), loads(24576))]
        self.assertEqual(self.measure([(sglang(0, 0), loads(0)), *reading], only_prompt=lambda: False), (None, 'shared'))
        # A prompt was already being read when this request was sent, so the totals hold part of it.
        self.assertEqual(self.measure([(sglang(0, 4096), loads(12000)), *reading]), (None, 'unmeasured'))

    def test_a_prompt_sglang_reads_in_one_chunk_shows_no_percentage(self):
        self.assertEqual(self.measure([(sglang(0, 0), loads(0)), (sglang(0, 6000), loads(0)), (sglang(0, 6000), loads(0))]), (None, None))

    def test_a_runtime_that_streams_progress_is_not_read_beside_it(self):
        self.trace.event({'prompt_progress': {'total': 8000, 'processed': 2000, 'cache': 0, 'time_ms': 80}})
        self.assertEqual(self.measure([lambda: self.fail('read beside its stream')])[1], 'stream')

    def test_a_runtime_that_streams_progress_replaces_the_estimate(self):
        self.trace.measured_prefill(9000, 5000, 0, 100)
        reading = {'total': 8000, 'processed': 2000, 'cache': 0, 'time_ms': 80}
        self.trace.event({'prompt_progress': reading})
        self.trace.measured_prefill(9000, 6000, 0, 120)
        self.trace.prefill_size(9000, 0)
        self.trace.prefill_shared()
        self.assertEqual((self.trace.data['promptProgress'], self.trace.data['promptProgressSource']), (reading, 'stream'))
        self.assertEqual(self.trace.data['promptTokens'], 8000)

    def test_generation_never_overwrites_a_finished_prompt(self):
        self.run_samples([metrics(0, 0, 0.0, running=0), metrics(4096, 0, 0.01)])
        self.trace.event({'choices': [{'delta': {'content': 'hi'}}]})
        self.assertEqual(self.trace.data['status'], 'generating')
        self.trace.measured_prefill(4096, 4096, 0, 10)
        self.assertEqual(self.trace.data['promptProgress']['processed'], 1000)


class WatchTests(unittest.IsolatedAsyncioTestCase):
    """What the server asks a runtime while one of its requests is reading its prompt."""
    ROLE = {'choices': [{'index': 0, 'delta': {'role': 'assistant'}}]}
    TOKEN = {'choices': [{'index': 0, 'delta': {'content': 'Hi'}}]}

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name).resolve(), resident=True)
        self.runtime = patch.object(s, 'RT', s.Runtime())
        self.runtime.start()
        self.state, self.asked, self.gate, self.sent = 'ready', [], asyncio.Event(), []
        self.figures = dgpp((50000, 20480, 4096, 0.0))

        async def upstream(req):
            path = req.url.path
            if path == '/running':
                return httpx.Response(200, json={'running': [{'model': MODEL, 'state': self.state}] if self.state else []})
            if path == '/v1/models': return httpx.Response(200, json={'data': [{'id': MODEL, 'name': MODEL}]})
            if path == '/api/ps': return httpx.Response(200, json={'models': []})
            if path == '/v1/chat/completions':
                if 'hold the headers' in req.content.decode(): await self.gate.wait()
                first = self.TOKEN if 'already answering' in req.content.decode() else self.ROLE
                return httpx.Response(200, stream=Held(self.gate, sse(first, self.TOKEN, b'data: [DONE]\n\n')),
                                      headers={'content-type': 'text/event-stream'})
            self.asked.append(path)
            return httpx.Response(200, text=self.figures)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.deck = s.deck_runtime()
        self.lan = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292')

    async def asyncTearDown(self):
        self.gate.set()
        await asyncio.gather(*self.sent)
        await self.lan.aclose()
        await self.deck.close()
        await s.RT.http.aclose()
        self.runtime.stop()
        self.tmp.cleanup()

    async def send(self, text, until):
        """The trace of a request sent through the gateway, once until(trace) holds."""
        before = set(self.deck.traces)
        self.sent.append(asyncio.create_task(self.lan.post('/v1/chat/completions', json={
            'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': text}]})))
        for _ in range(300):
            trace = next((t for ident, t in self.deck.traces.items() if ident not in before), None)
            if trace and until(trace.data): return trace.data
            await asyncio.sleep(.01)
        self.fail(f'never happened: {trace and trace.data}')

    async def test_a_catalog_model_is_measured_beside_a_reply_that_reports_nothing(self):
        self.assertIsNone(self.deck.db.get('profiles', MODEL))
        row = await self.send('Read this.', lambda t: t['promptProgress'])
        self.assertEqual((row['promptProgress']['processed'], row['promptProgress']['cache'], row['promptProgressSource']), (20480, 4096, 'runtime'))
        self.assertEqual(row['status'], 'processing')

    async def test_the_first_prompt_after_a_load_is_measured_before_the_runtime_answers(self):
        self.state = None
        async def load(*_): self.state = 'ready'
        with patch.object(self.deck, 'ensure_resident', AsyncMock(side_effect=load)):
            row = await self.send('SGLang and dgpp hold the headers until the first word.', lambda t: t['promptProgress'])
        self.assertEqual((row['cold'], row['status'], row['promptProgressSource']), (True, 'processing', 'runtime'))

    async def test_replies_being_written_do_not_hide_a_prompt_and_a_second_prompt_does(self):
        await self.send('One already answering.', lambda t: t['status'] == 'generating')
        await self.send('Read this.', lambda t: t['promptProgressSource'] == 'runtime')
        row = await self.send('Read this too.', lambda t: t['promptProgressSource'])
        self.assertEqual((row['promptProgress'], row['promptProgressSource']), (None, 'shared'))

    async def shown(self, path, text, *figures, headers=None):
        """What a LAN client gets of a prompt whose runtime gives these figures beside the stream, up to its first token."""
        content = {'/v1/responses': {'input': text}}.get(path, {'messages': [{'role': 'user', 'content': text}], 'max_tokens': 64})
        self.gate.clear()
        with patch.object(s, 'COUNT_SECONDS', .02):
            before = set(self.deck.traces)
            reply = asyncio.create_task(self.lan.post(path, json={'model': MODEL, 'stream': True, **content}, headers=headers))
            self.sent.append(reply)
            for self.figures in figures:
                self.asked.clear()
                for _ in range(300):
                    if len(self.asked) > 1: break  # The first may have been answered with the figures before.
                    await asyncio.sleep(.01)
                await asyncio.sleep(.1)
            trace, = (t.data for ident, t in self.deck.traces.items() if ident not in before)
            self.gate.set()
            text = (await reply).text
        return trace, [json.loads(line[6:]) for line in text.splitlines() if line.startswith('data: {')], text

    async def test_a_client_that_takes_progress_gets_the_counts_a_runtime_keeps_beside_the_stream(self):
        figures = [dgpp((50000, n, 4096, n / 8192)) for n in (20480, 36864)]  # A prompt older than the request would not be its own.
        counted = [{'total': 50000, 'cache': 4096, 'processed': n, 'time_ms': n / 8192} for n in (20480, 36864)]
        for path, text, headers in (('/v1/messages', 'Read this.', None), ('/v1/messages', 'Read this and hold the headers.', None), ('/v1/responses', 'Read this.', None),
                                    ('/v1/chat/completions', 'Read this.', {'X-Ownlight-Progress': '1'}),
                                    ('/v1/chat/completions', 'Read this and hold the headers.', {'X-Model-Deck-Progress': '1'})):
            with self.subTest(path=path, text=text):
                _, events, _ = await self.shown(path, text, *figures, headers=headers)
                kinds = [('count' if 'prompt_progress' in e else 'text' if 'Hi' in json.dumps(e) else 'other') for e in events]
                self.assertEqual([e['prompt_progress'] for e in events if 'prompt_progress' in e], counted)
                self.assertLess(max(i for i, kind in enumerate(kinds) if kind == 'count'), kinds.index('text'))
        _, events, text = await self.shown('/v1/chat/completions', 'Read this.', *figures)
        self.assertEqual((events, 'prompt_progress' in text), ([self.ROLE, self.TOKEN], False))  # Who did not ask gets the runtime's own stream.

    async def test_an_estimate_is_kept_from_the_stream(self):
        self.deck.cache_scales[MODEL] = scale = CacheScale()
        scale.learn(100000, 1.0)
        self.figures = metrics(0, 0, 0.0, running=0)
        trace, events, _ = await self.shown('/v1/messages', 'Read this.', self.figures, metrics(50000, 0, .2))
        self.assertEqual((trace['promptProgress']['processed'], trace['promptProgressSource']), (20000, 'counters'))
        self.assertFalse([e for e in events if 'prompt_progress' in e])

    async def test_a_count_waits_for_the_end_of_an_event_and_never_follows_a_token(self):
        await self.send('Read this.', lambda t: t['promptProgress'])
        (ident, trace), = self.deck.traces.items()
        quiet = s.Quiet(self.deck, ident, True)
        self.assertEqual(quiet.pace(), 1)
        quiet.passed(b'data: {"choices":[{"delta":{"role":"assis')
        self.assertIsNone(quiet.frame(1, b': processing'))
        quiet.passed(b'tant"}}]}\n\n')
        self.assertIn(b'"processed": 20480', quiet.frame(1, b': processing'))
        self.assertEqual([quiet.frame(1, b': processing') for _ in range(10)], [None] * 9 + [b': processing'])  # Nothing new: a keep-alive as ever.
        trace.measured_prefill(50000, 36864, 4096, 9000.0, source='runtime')
        trace.event(self.TOKEN)
        self.assertIsNone(quiet.frame(1, b': processing'))

    async def test_a_model_that_is_not_ready_is_never_asked(self):
        for self.state in ('starting', 'stopping', 'stopped'):  # llama-swap would start it to answer.
            self.assertIsNone(await self.deck.read_counters(MODEL, '/metrics'))
        self.assertEqual(self.asked, [])
        self.state = 'ready'
        self.assertEqual(await self.deck.read_counters(MODEL, '/metrics'), self.figures)
        self.assertEqual(self.asked, [f'/upstream/{MODEL}/metrics'])


if __name__ == '__main__':
    unittest.main()
