"""Parallel personal admission, queueing, live measurements and runtime counters."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import test_deck as fixture
from support import s, MODEL, SINGLE, Conflict, sse
from model_deck_server.state import DeckStore, Trace
from model_deck_server.insights import runtime_metrics
from model_deck_server import tuning as deck_tuning


class Held(httpx.AsyncByteStream):
    """An upstream reply that sends its first part, then waits for the test before finishing."""
    def __init__(self, gate, parts): self.gate = gate; self.parts = parts
    async def __aiter__(self):
        yield self.parts[0]
        await self.gate.wait()
        for part in self.parts[1:]: yield part
    async def aclose(self): pass


LLAMA_METRICS = """# HELP llamacpp:prompt_tokens_seconds Average prompt throughput in tokens/s.
llamacpp:prompt_tokens_seconds 812.5
llamacpp:predicted_tokens_seconds 38.25
llamacpp:kv_cache_usage_ratio 0.125
llamacpp:kv_cache_tokens 4096
llamacpp:requests_processing 2
llamacpp:requests_deferred 1
llamacpp:n_busy_slots_per_decode 1.5
llamacpp:prompt_tokens_total 20000
llamacpp:tokens_predicted_total 3000
"""


class ParallelAdmissionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown
    source_fixture = fixture.DeckGuardTests.source_fixture

    def runtime(self, ready, parts):
        """Replace the fixture upstream with one that knows a second, ready llama.cpp model and holds replies open."""
        self.gate = asyncio.Event(); self.payloads = []; self.ready = list(ready); self.parts = parts
        def upstream(req):
            path = req.url.path
            if path == '/v1/models': return httpx.Response(200, json={'data': [{'id': m, 'name': m} for m in (MODEL, SINGLE)]})
            if path == '/running': return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in self.ready]})
            if path == '/api/ps': return httpx.Response(200, json={'models': []})
            if path == '/v1/chat/completions':
                self.payloads.append(json.loads(req.content))
                return httpx.Response(200, stream=Held(self.gate, list(self.parts)), headers={'content-type': 'text/event-stream'})
            if path.endswith('/metrics'): return httpx.Response(200, text=LLAMA_METRICS)
            if path.endswith('/props'): return httpx.Response(200, json={'total_slots': 4})
            raise AssertionError((req.method, path))
        return httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def wait_until(self, predicate):
        for _ in range(300):
            if predicate(): return
            await asyncio.sleep(.01)
        self.fail('condition not reached')

    def counts(self):
        return (sum(1 for v in s.RT.requests.values() if not v.get('queued')), sum(1 for v in s.RT.requests.values() if v.get('queued')))

    async def test_ready_model_takes_every_personal_request_beyond_its_parallel_setting(self):
        await s.RT.http.aclose(); s.RT.http = self.runtime([SINGLE], sse({'choices': [{'index': 0, 'delta': {'content': 'Hi'}, 'finish_reason': 'stop'}]}, {'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 1}}, b'data: [DONE]\n\n'))
        profile = {'id': SINGLE, 'name': SINGLE, 'concurrency': 2, 'nodes': 1, 'memoryGiB': 4, 'context': 8192}
        with patch.object(s, 'require_model', AsyncMock(return_value=profile)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
                async def call():
                    return await lan.post('/v1/chat/completions', json={'model': SINGLE, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
                calls = [asyncio.create_task(call()) for _ in range(3)]
                await self.wait_until(lambda: self.counts() == (3, 0))
                status = await s.status()
                self.assertEqual((status['activeRequests'], status['queuedRequests']), (3, 0))
                state = await self.deck.state()
                self.assertEqual((state['activeRequests'], state['queuedRequests'], state['locked']), (3, 0, False))
                self.assertEqual([(l['id'], l['activeRequests'], l['held']) for l in state['lanes']], [('head', 3, False)])
                # The runtime holds its own overflow, so a chat is admitted at once as well.
                fourth, _ = await s.enter_request(SINGLE, wait=False)
                self.assertEqual(self.counts(), (4, 0))
                await s.finish_request(fourth, True)
                with self.assertRaises(Conflict): await self.deck.begin_control('unload')
                self.gate.set()
                replies = await asyncio.gather(*calls)
        self.assertEqual([r.status_code for r in replies], [200] * 3)
        self.assertEqual(len(self.payloads), 3); self.assertFalse(s.RT.requests)
        rows = [row for row in self.deck.db.all('requests') if row['model'] == SINGLE]
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual((row['status'], row['queuedMs'], row['contextTotal']), ('completed', None, s.PROFILES[SINGLE]['context']))

    async def test_cold_load_waits_for_an_idle_machine_and_other_lanes_stay_exclusive(self):
        await s.RT.http.aclose(); s.RT.http = self.runtime([SINGLE], sse({'choices': [{'index': 0, 'delta': {'content': 'Hi'}}]}, b'data: [DONE]\n\n'))
        profile = {'id': SINGLE, 'name': SINGLE, 'concurrency': 2, 'nodes': 1, 'memoryGiB': 4, 'context': 8192}
        with patch.object(s, 'require_model', AsyncMock(return_value=profile)), patch.object(s, 'clear_other_domain', AsyncMock()):
            ident, _ = await s.enter_request(SINGLE)
            with self.assertRaises(Conflict) as cold: await s.enter_request(MODEL, wait=False)
            self.assertIn(f'{SINGLE} is answering a request on the DGX Spark pair', str(cold.exception))
            waiter = asyncio.create_task(s.enter_request(MODEL))
            await self.wait_until(lambda: self.counts() == (1, 1))
            await s.finish_request(ident, True)
            cold_ident, _ = await asyncio.wait_for(waiter, 3)
            self.assertTrue(s.RT.requests[cold_ident]['cold'])
            await s.finish_request(cold_ident, True)
        self.assertFalse(s.RT.requests)
        row = self.deck.db.get('requests', cold_ident)
        self.assertEqual(row['status'], 'completed'); self.assertGreater(row['queuedMs'], 0)

    async def test_a_lan_trace_records_when_the_gateway_received_the_request(self):
        token = {'choices': [{'index': 0, 'delta': {'content': 'Hi'}}]}
        await s.RT.http.aclose(); s.RT.http = self.runtime([SINGLE], sse(token, b'data: [DONE]\n\n')); self.gate.set()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            sent = time.time()
            reply = await lan.post('/v1/chat/completions', json={'model': SINGLE, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
            self.assertEqual(reply.status_code, 200)
        row = self.deck.db.all('requests')[0]
        self.assertLessEqual(sent, row['receivedAt']); self.assertLessEqual(row['receivedAt'], row['startedAt'])

    async def test_lan_stream_gets_live_fields_and_keeps_its_wire_format(self):
        role = {'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': None}, 'finish_reason': None}]}
        progress = [{**role, 'prompt_progress': {'total': 10, 'processed': 2, 'cache': 0, 'time_ms': 20}},
                    {'choices': [], 'prompt_progress': {'total': 10, 'processed': 5, 'cache': 0, 'time_ms': 50}},
                    {**role, 'prompt_progress': {'total': 10, 'processed': 10, 'cache': 0, 'time_ms': 100}}]
        token = {'choices': [{'index': 0, 'delta': {'content': 'Hi'}}], 'timings': {'prompt_n': 10, 'cache_n': 0, 'predicted_n': 11, 'predicted_ms': 250.0, 'predicted_per_second': 44.0, 'prompt_per_second': 200.0}}
        usage = {'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': 1}}
        await s.RT.http.aclose(); s.RT.http = self.runtime([SINGLE, MODEL], sse(*progress, role, token, usage, b'data: [DONE]\n\n')); self.gate.set()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            reply = await lan.post('/v1/chat/completions', json={'model': SINGLE, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
            self.assertEqual(reply.status_code, 200)
            self.assertNotIn('prompt_progress', reply.text); self.assertIn('"content":"Hi"', reply.text); self.assertTrue(reply.text.endswith('data: [DONE]\n\n'))
            # llama.cpp's own opening role chunk survives; every progress chunk is gone.
            self.assertEqual(reply.text.count('"role":"assistant"'), 1); self.assertEqual(reply.text.count('data: '), 4)
            self.assertTrue(self.payloads[-1]['return_progress']); self.assertTrue(self.payloads[-1]['timings_per_token'])
            row = self.deck.db.all('requests')[0]
            self.assertEqual((reply.headers['x-model-deck-request'], reply.headers['x-ownlight-request']), (row['id'], row['id']))
            self.assertEqual(row['promptProgress']['processed'], 10); self.assertEqual(row['completionTokens'], 1)
            self.assertEqual(row['decodeTps'], 40.0); self.assertFalse(row['decodeTpsEstimated']); self.assertEqual(row['contextUsed'], 11); self.assertEqual(row['contextTotal'], s.PROFILES[SINGLE]['context'])
            # A client that asks for progress itself keeps every event.
            reply = await lan.post('/v1/chat/completions', json={'model': SINGLE, 'stream': True, 'return_progress': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
            self.assertIn('prompt_progress', reply.text)
            # vLLM profiles are asked for continuous usage as well, and a runtime's progress events are removed the same way.
            reply = await lan.post('/v1/chat/completions', json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
            self.assertEqual(self.payloads[-1]['stream_options'], {'include_usage': True, 'continuous_usage_stats': True}); self.assertTrue(self.payloads[-1]['return_progress'])
            self.assertNotIn('prompt_progress', reply.text); self.assertIn('"content":"Hi"', reply.text)
            reply = await lan.post('/v1/chat/completions', json={'model': SINGLE, 'stream': False, 'messages': [{'role': 'user', 'content': 'hi'}]})
            self.assertNotIn('return_progress', self.payloads[-1])

    async def test_agent_streams_keep_each_real_cursor_and_final_engine_timings(self):
        # A custom runtime uses vLLM's launch profile, with its own wire.
        def part(n):
            return {'choices': [{'delta': {'role': 'assistant', 'content': None}}],
                    'prompt_progress': {'total': 4096, 'processed': n, 'cache': 1024, 'time_ms': n // 2}}
        timings = dict(prompt_n=3072, cache_n=1024, prompt_ms=750., predicted_n=12, predicted_ms=110.)
        reply = {'choices': [{'index': 0, 'delta': {'content': 'Hi'}, 'finish_reason': 'stop'}],
                 'timings': {**timings, 'extra': 'private'}}
        usage = {'choices': [], 'usage': {'prompt_tokens': 4096, 'completion_tokens': 12,
                                         'prompt_tokens_details': {'cached_tokens': 1024}}}
        await s.RT.http.aclose()
        s.RT.http = self.runtime([MODEL], sse(part(1024), part(2560), part(2048), part(2560),
                                             part(4096), reply, usage, b'data: [DONE]\n\n'))
        self.gate.set()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            for path, kind in [('messages', 'ping'), ('responses', 'response.in_progress')]:
                body = dict(model=MODEL, stream=True)
                if path == 'messages':
                    body.update(max_tokens=128, messages=[{'role': 'user', 'content': 'hi'}])
                else:
                    body.update(input=[{'type': 'message', 'role': 'user',
                                        'content': [{'type': 'input_text', 'text': 'hi'}]}])
                result = await lan.post('/v1/' + path, json=body)
                self.assertEqual(result.status_code, 200, result.text)
                upstream = self.payloads[-1]
                self.assertTrue(upstream['return_progress'])
                self.assertTrue(upstream['stream_options']['include_usage'])
                self.assertNotIn('timings_per_token', upstream)
                events = [json.loads(line[5:]) for line in result.text.splitlines() if line.startswith('data:')]
                cursors = [e for e in events if 'prompt_progress' in e]
                self.assertEqual([e['type'] for e in cursors], [kind]*3)
                self.assertEqual([e['prompt_progress']['processed'] for e in cursors], [1024, 2560, 4096])
                self.assertTrue(all(e['prompt_progress']['cache'] == 1024 for e in cursors))
                self.assertNotIn('private', result.text)
                final = events[-2] if path == 'messages' else events[-1]['response']
                self.assertEqual(final['timings'], timings)
                if path == 'responses':
                    self.assertEqual(events[-1]['timings'], timings)
                self.assertEqual(final['usage']['output_tokens'], 12)
                self.assertNotIn('prompt_progress', final)
            self.assertFalse(self.deck.live_fields(MODEL, {'stream': False})[1])

    async def test_omlx_replies_carry_the_same_timings_on_the_translated_routes_only(self):
        usage = {'prompt_tokens': 3540, 'completion_tokens': 23, 'total_tokens': 3563, 'prompt_tokens_details': {'cached_tokens': 0},
                 'time_to_first_token': 1.68, 'prompt_eval_duration': 1.68, 'generation_duration': 0.2,
                 'prompt_tokens_per_second': 2102.44, 'generation_tokens_per_second': 112.93}
        await s.RT.http.aclose()
        s.RT.http = self.runtime([MODEL], sse({'choices': [{'index': 0, 'delta': {'content': 'done'}, 'finish_reason': 'stop'}]},
                                             {'choices': [], 'usage': usage}, b'data: [DONE]\n\n'))
        self.gate.set()
        say = [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'hi'}]}]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            finals = {}
            for path, body in (('messages', {'max_tokens': 128, 'messages': [{'role': 'user', 'content': 'hi'}]}), ('responses', {'input': say}),
                               ('chat/completions', {'messages': [{'role': 'user', 'content': 'hi'}], 'stream_options': {'include_usage': True}})):
                reply = await lan.post('/v1/' + path, json={'model': MODEL, 'stream': True, **body})
                self.assertEqual(reply.status_code, 200, reply.text)
                finals[path] = [json.loads(line[5:]) for line in reply.text.splitlines() if line.startswith('data: {')]
        timings = {'cache_n': 0, 'prompt_n': 3540, 'prompt_ms': 1683.758, 'prompt_per_second': 2102.44, 'predicted_n': 23, 'predicted_ms': 203.666, 'predicted_per_second': 112.93}
        self.assertEqual([e['timings'] for e in finals['messages'] if e['type'] == 'message_delta'], [timings])
        self.assertEqual((finals['responses'][-1]['timings'], finals['responses'][-1]['response']['timings']), (timings, timings))
        self.assertEqual([e['usage'] for e in finals['chat/completions'] if e.get('usage')], [usage])
        self.assertNotIn('timings', json.dumps(finals['chat/completions']))

    async def test_profiles_carry_parallel_requests_into_launch_flags(self):
        source, _ = self.source_fixture()
        row = self.deck.profile_spec({'model': source, 'context': 8192})
        cmd = self.deck.config_entry(row)['models'][row['id']]['cmd']
        self.assertEqual(row['parallel'], 4); self.assertIn('-np 4', cmd); self.assertIn('-kvu', cmd); self.assertIn('--metrics', cmd)
        row = self.deck.profile_spec({'model': source, 'context': 8192, 'parallel': 1})
        cmd = self.deck.config_entry(row)['models'][row['id']]['cmd']
        self.assertIn('-np 1', cmd); self.assertNotIn('-kvu', cmd)
        for value in (0, 17, '4', True):
            with self.assertRaises(Conflict): self.deck.profile_spec({'model': source, 'context': 8192, 'parallel': value})
        ident = 'e' * 24; folder = self.root / 'models' / ident; folder.mkdir(parents=True)
        self.deck.vllm_image = 'sha256:' + 'a' * 64
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'safetensors', 'total': 1500000000, 'files': [], 'destinations': ['head']})
        row = self.deck.profile_spec({'artifactId': ident, 'name': 'Diagnostic', 'engine': 'vllm', 'context': 2048, 'memoryFraction': .1, 'parallel': 3})
        self.assertIn('--max-num-seqs 3', self.deck.config_entry(row)['models'][row['id']]['cmd'])
        self.deck.db.put('profiles', row['id'], row)
        self.assertEqual(self.deck.profiles()[row['id']]['concurrency'], 3)
        self.assertTrue(self.deck.capabilities(row['id'])['parallelEditable'])
        edited = self.deck.profile_spec({'model': row['id'], 'parallel': 2})
        self.assertEqual((edited['id'], edited['parallel'], edited['profile']['context']), (row['id'], 2, 2048))

    async def test_maximum_settings_answer_at_once_and_collect_the_review(self):
        ident = 'e' * 24; folder = self.root / 'models' / ident; folder.mkdir(parents=True)
        (folder / 'config.json').write_text(json.dumps({
            'dtype': 'bfloat16',
            'text_config': {'num_hidden_layers': 32, 'num_attention_heads': 32, 'num_key_value_heads': 8,
                            'head_dim': 128, 'hidden_size': 4096, 'max_position_embeddings': 131072,
                            'model_type': 'llama'}}))
        self.deck.vllm_image = 'sha256:' + 'a' * 64
        self.deck.streaming_loader_seen = False  # The image probe never runs in tests.
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'safetensors',
                                              'total': 40 * 1024 ** 3, 'files': [], 'destinations': ['head']})
        answer = b'{"settings": {"parallel": 2}, "note": "Two long windows beat four short ones."}'
        started, release = asyncio.Event(), asyncio.Event()
        class Process:
            returncode = 0
            async def communicate(self):
                started.set()
                await release.wait()
                return answer, b''
        async def spawn(*args, **kwargs): return Process()
        fleet = AsyncMock(return_value={'machines': [{'online': True, 'memoryTotalGiB': 121,
                                                      'memoryAvailableGiB': 110}]})
        review = {'claudeBinary': 'claude', 'model': 'claude-review-model'}
        with patch.object(deck_tuning.asyncio, 'create_subprocess_exec', spawn), patch.object(s, 'status', fleet), \
                patch.dict(s.SETTINGS, {'tuningReview': review}):
            first = await self.deck.tune_profile({'artifactId': ident})
            # The arithmetic answers before Claude does; the proxy has its own deadline.
            self.assertTrue(first['reviewing']); self.assertFalse(first['reviewed'])
            self.assertEqual(first['settings'], first['computed'])
            self.assertEqual(first['engine'], 'vllm'); self.assertEqual(first['machines'], 1)
            self.assertEqual(first['facts']['attentionLayers'], 32)
            self.assertEqual(first['settings']['loadFormat'], 'auto')
            await asyncio.wait_for(started.wait(), 5)
            release.set()
            await asyncio.wait_for(self.deck.tuning_reviews[ident]['task'], 5)
            second = await self.deck.tune_profile({'artifactId': ident})
        self.assertFalse(second['reviewing']); self.assertTrue(second['reviewed'])
        self.assertEqual(second['settings']['parallel'], 2)
        self.assertEqual(second['settings']['context'], second['computed']['context'])
        self.assertEqual(second['note'], 'Two long windows beat four short ones.')
        row = self.deck.profile_spec({'artifactId': ident, 'name': 'Tuned', 'engine': 'vllm',
                                      **{k: v for k, v in second['settings'].items()}})
        cmd = self.deck.config_entry(row)['models'][row['id']]['cmd']
        self.assertNotIn('--load-format', cmd)
        self.assertIn('--max-num-seqs 2', cmd)
        # An image without the streamer never yields a profile that names it.
        with self.assertRaises(Conflict):
            self.deck.profile_spec({'artifactId': ident, 'name': 'Streamed', 'engine': 'vllm',
                                    'context': 8192, 'loadFormat': 'runai_streamer'})
        self.deck.streaming_loader_seen = True
        streamed = self.deck.profile_spec({'artifactId': ident, 'name': 'Streamed', 'engine': 'vllm',
                                           'context': 8192, 'loadFormat': 'runai_streamer'})
        self.assertIn('--load-format runai_streamer',
                      self.deck.config_entry(streamed)['models'][streamed['id']]['cmd'])

    async def test_without_a_configured_review_the_arithmetic_is_final(self):
        ident = 'e' * 24; folder = self.root / 'models' / ident; folder.mkdir(parents=True)
        (folder / 'config.json').write_text(json.dumps({'num_hidden_layers': 32, 'num_attention_heads': 32, 'num_key_value_heads': 8,
                                                        'head_dim': 128, 'max_position_embeddings': 131072, 'model_type': 'llama'}))
        self.deck.streaming_loader_seen = False
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'safetensors',
                                              'total': 40 * 1024 ** 3, 'files': [], 'destinations': ['head']})
        fleet = AsyncMock(return_value={'machines': [{'online': True, 'memoryTotalGiB': 121, 'memoryAvailableGiB': 110}]})
        spawn = AsyncMock()
        with patch.object(deck_tuning.asyncio, 'create_subprocess_exec', spawn), patch.object(s, 'status', fleet):
            result = await self.deck.tune_profile({'artifactId': ident})
        spawn.assert_not_awaited()
        self.assertFalse(result['reviewing']); self.assertFalse(result['reviewed'])
        self.assertEqual(result['settings'], result['computed']); self.assertIsNone(result['note'])

    async def test_a_learned_cache_scale_survives_a_reload_of_the_same_profile(self):
        ident = 'e' * 24; (self.root / 'models' / ident).mkdir(parents=True)
        (self.root / 'models' / ident / 'm.gguf').write_bytes(b'x')
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'gguf',
                                              'total': 1000, 'files': [{'name': 'm.gguf', 'size': 1}],
                                              'destinations': ['head']})
        row = self.deck.profile_spec({'artifactId': ident, 'name': 'Scaled', 'engine': 'llama.cpp',
                                      'context': 4096})
        self.deck.db.put('profiles', row['id'], row)
        scale = self.deck.stored_cache_scale(row['id'])
        self.assertIsNone(scale.tokens_per_unit)
        scale.learn(120000, 0.25)
        self.deck.save_cache_scale(row['id'], scale)
        self.assertEqual(self.deck.stored_cache_scale(row['id']).tokens_per_unit, 480000)
        # A profile whose launch command changed allocates a different cache.
        changed = self.deck.profile_spec({'model': row['id'], 'context': 8192})
        self.deck.db.put('profiles', row['id'], changed)
        self.assertIsNone(self.deck.stored_cache_scale(row['id']).tokens_per_unit)

    async def test_a_checkpoint_without_metadata_refuses_to_guess(self):
        ident = 'f' * 24; (self.root / 'models' / ident).mkdir(parents=True)
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'safetensors',
                                              'total': 1000, 'files': [], 'destinations': ['head']})
        fleet = AsyncMock(return_value={'machines': [{'online': True, 'memoryTotalGiB': 121,
                                                      'memoryAvailableGiB': 110}]})
        with patch.object(s, 'status', fleet):
            with self.assertRaises(Conflict):
                await self.deck.tune_profile({'artifactId': ident})
            with self.assertRaises(Conflict):
                await self.deck.tune_profile({'artifactId': 'a' * 24})

    async def test_runtime_counters_are_read_only_for_ready_managed_models(self):
        ident = 'e' * 24; folder = self.root / 'models' / ident; folder.mkdir(parents=True)
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'gguf', 'total': 1000, 'files': [{'name': 'm.gguf', 'size': 1000}], 'destinations': ['head']})
        self.deck.db.put('profiles', 'deck-' + 'f' * 16, {'id': 'deck-' + 'f' * 16, 'engine': 'llama.cpp', 'artifactId': ident, 'profile': {'context': 4096}, 'parallel': 4})
        await s.RT.http.aclose(); s.RT.http = self.runtime(['deck-' + 'f' * 16, MODEL], [])
        await self.deck.poll_runtime_metrics()
        counters = (await self.deck.state())['runtime']
        self.assertEqual(len(counters), 1)
        self.assertEqual((counters[0]['requestsProcessing'], counters[0]['requestsDeferred'], counters[0]['slotsTotal']), (2, 1, 4))
        self.assertEqual((counters[0]['kvCacheUsage'], counters[0]['decodeTps'], counters[0]['promptTps']), (0.125, 38.25, 812.5))
        self.ready.clear()
        await self.deck.poll_runtime_metrics()
        self.assertEqual((await self.deck.state())['runtime'], [])

    async def test_a_running_llama_reply_shows_its_own_speed_where_the_counters_stand_at_zero(self):
        model = 'deck-' + 'f' * 16
        silent = LLAMA_METRICS.replace('812.5', '0').replace('38.25', '0')
        self.deck.runtime_metrics = {m: runtime_metrics(m, e, silent) for m, e in ((model, 'llama.cpp'), (MODEL, 'llama.cpp'))}
        async def speeds(): return {r['model']: (r['promptTps'], r['decodeTps']) for r in (await self.deck.state())['runtime']}
        self.assertEqual(await speeds(), {model: (None, None), MODEL: (None, None)})
        for ident in 'ab':
            self.deck.traces[ident] = Trace(self.deck.db, ident * 24, model, 'api', seal=s.seal)
            self.deck.traces[ident].begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
        # As a live GLM 5.4 streams: the reading of a prompt first, then each token with its timings.
        self.deck.traces['a'].event({'choices': [{'index': 0, 'delta': {'role': 'assistant'}}], 'prompt_progress': {'total': 9000, 'processed': 4000, 'cache': 0, 'time_ms': 10000}})
        self.assertEqual((await speeds())[model], (400.0, None))
        self.deck.traces['a'].event({'choices': [{'index': 0, 'delta': {'content': 'Hi'}}], 'timings': {'cache_n': 0, 'prompt_n': 9000, 'prompt_ms': 20000, 'prompt_per_second': 450.0, 'predicted_n': 12, 'predicted_ms': 1000, 'predicted_per_second': 12.0}})
        self.deck.traces['b'].event({'choices': [{'index': 0, 'delta': {'content': 'Ho'}}], 'timings': {'cache_n': 0, 'prompt_n': 9000, 'prompt_ms': 20000, 'prompt_per_second': 450.0, 'predicted_n': 9, 'predicted_ms': 1000, 'predicted_per_second': 9.0}})
        self.assertEqual(await speeds(), {model: (None, 11.0 + 8.0), MODEL: (None, None)})  # A trace times the tokens after the first.
        for trace in self.deck.traces.values(): trace.finish('completed')
        self.assertEqual(await speeds(), {model: (None, None), MODEL: (None, None)})


class LiveTraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DeckStore(Path(self.tmp.name) / 'deck.sqlite')
    def tearDown(self): self.tmp.cleanup()

    def test_queued_trace_measures_wait_and_first_token_from_admission(self):
        trace = Trace(self.db, 'a' * 24, 'small', 'personal', seal=s.seal, queued=True, context=4096, meta={'source': 'ownlight', 'chatId': 'c' * 24})
        self.assertEqual((trace.data['status'], trace.data['source'], trace.data['chatId'], trace.data['contextTotal']), ('queued', 'ownlight', 'c' * 24, 4096))
        time.sleep(.02)
        trace.admit(False)
        self.assertEqual(trace.data['status'], 'processing'); self.assertGreater(trace.data['queuedMs'], 10)
        trace.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
        trace.event({'choices': [{'index': 0, 'delta': {'content': 'x'}}]})
        self.assertLess(trace.data['ttftMs'], trace.data['queuedMs'] + 50)

    def test_chunk_estimate_is_labelled_until_a_token_count_arrives(self):
        trace = Trace(self.db, 'b' * 24, 'small', 'personal', seal=s.seal)
        trace.begin('/v1/chat/completions', {'stream': True}, 'vllm')
        trace.event({'choices': [{'index': 0, 'delta': {'content': 'a'}}]}); time.sleep(.13)
        trace.event({'choices': [{'index': 0, 'delta': {'content': 'b'}}]}); time.sleep(.13)
        trace.event({'choices': [{'index': 0, 'delta': {'content': 'c'}}]})
        self.assertTrue(trace.data['decodeTpsEstimated']); self.assertGreater(trace.data['decodeTps'], 0)
        trace.event({'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 3}})
        self.assertFalse(trace.data['decodeTpsEstimated']); self.assertEqual(trace.data['contextUsed'], 10)

    def test_runtime_metrics_shape_llama_and_vllm_counters(self):
        llama = runtime_metrics('m', 'llama.cpp', LLAMA_METRICS, None, 4)
        self.assertEqual((llama['slotsTotal'], llama['kvCacheTokens'], llama['predictedTokensTotal'], llama['busySlots']), (4, 4096, 3000, 1.5))
        first = runtime_metrics('v', 'vllm', 'vllm:num_requests_running 1\nvllm:num_requests_waiting 0\nvllm:kv_cache_usage_perc 0.4\nvllm:prompt_tokens_total 100\nvllm:generation_tokens_total 50\n')
        self.assertIsNone(first['decodeTps']); self.assertEqual(first['kvCacheUsage'], 0.4)
        first['at'] -= 2
        second = runtime_metrics('v', 'vllm', 'vllm:num_requests_running 1\nvllm:prompt_tokens_total 300\nvllm:generation_tokens_total 130\n', first)
        self.assertAlmostEqual(second['decodeTps'], 40, delta=1); self.assertAlmostEqual(second['promptTps'], 100, delta=2)
        # A two-Spark SGLang recipe is registered as vLLM and counts under its own names.
        sglang = runtime_metrics('s', 'vllm', 'sglang:num_running_reqs{model_name="m"} 2.0\nsglang:num_queue_reqs{model_name="m"} 1.0\nsglang:token_usage{model_name="m"} 0.25\nsglang:prompt_tokens_total{model_name="m"} 900.0\nsglang:generation_tokens_total{model_name="m"} 70.0\n')
        self.assertEqual([sglang[k] for k in ('requestsProcessing', 'requestsDeferred', 'kvCacheUsage', 'promptTokensTotal', 'predictedTokensTotal')], [2, 1, .25, 900, 70])

    async def test_request_feed_returns_only_rows_written_after_since(self):
        first = Trace(self.deck.db, 'a' * 24, 'small', 'personal', seal=s.seal); first.finish('completed')
        page = (await self.client.get('/bridge/model-deck/requests')).json()
        self.assertEqual([r['id'] for r in page['requests']], ['a' * 24]); self.assertGreater(page['serverTime'], 0)
        second = Trace(self.deck.db, 'b' * 24, 'small', 'personal', seal=s.seal); second.finish('completed')
        page = (await self.client.get('/bridge/model-deck/requests', params={'since': page['serverTime']})).json()
        self.assertEqual([r['id'] for r in page['requests']], ['b' * 24])
        self.assertEqual((await self.client.get('/bridge/model-deck/requests', params={'since': 'x'})).status_code, 409)

    async def test_renamed_and_legacy_bridges_share_the_owner_boundary(self):
        for prefix in ('/bridge/model-deck', '/bridge/ownlight'):
            self.assertEqual((await self.client.get(prefix + '/state')).status_code, 200)
            self.assertEqual((await self.client.get(prefix + '/state', headers={'authorization': ''})).status_code, 401)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
                self.assertEqual((await lan.get(prefix + '/state')).status_code, 404)
