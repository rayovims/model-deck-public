import asyncio
import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import support
from support import s, Conflict, MODEL, SINGLE, API_KEY, Chunks, sse


class ProgressTests(unittest.TestCase):
    def test_log_fraction_reads_percentages_and_counts_only_when_unambiguous(self):
        self.assertEqual(s.log_fraction('Loading safetensors checkpoint shards:  50% Completed | 5/10', MODEL), 0.5)
        self.assertEqual(s.log_fraction('load_tensors: loaded 384/512 tensors', MODEL), 0.75)
        self.assertEqual(s.log_fraction(f'[{MODEL}] loading tensors 3/4', MODEL), 0.75)
        self.assertIsNone(s.log_fraction('[qwen3-coder-next] loading tensors 3/4', MODEL))
        self.assertIsNone(s.log_fraction('[deepseek-v4-flash] loading tensors 3/4', MODEL))
        self.assertIsNone(s.log_fraction('2026/09/08 12:00:01 load: starting', MODEL))
        self.assertIsNone(s.log_fraction('slot 1/1 ready, n_ctx = 8192', MODEL))
        self.assertIsNone(s.log_fraction('progress 250%', MODEL))
        self.assertEqual(s.log_fraction('Loading: 10% ... 90%', MODEL), 0.9)


class PayloadTests(unittest.TestCase):
    def test_sampling_options_pass_through_only_with_sane_types(self):
        base = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]}
        out = s.validate_payload(base | {'stop': 'END', 'presence_penalty': 0.5, 'frequency_penalty': -0.2, 'repetition_penalty': 1.1, 'top_k': 40, 'min_p': 0.05,
                                         'logit_bias': {'50256': -100}, 'timings_per_token': True, 'n': 3, 'stream': False, 'stream_options': {'include_usage': False}, 'seed': 7})
        self.assertEqual(out['stop'], ['END'])
        self.assertEqual((out['presence_penalty'], out['frequency_penalty'], out['repetition_penalty'], out['top_k'], out['min_p']), (0.5, -0.2, 1.1, 40, 0.05))
        self.assertEqual((out['logit_bias'], out['timings_per_token'], out['seed']), ({'50256': -100}, True, 7))
        self.assertNotIn('n', out); self.assertTrue(out['stream']); self.assertEqual(out['stream_options'], {'include_usage': True})
        self.assertEqual(s.validate_payload(base | {'stop': ['a', 'b']})['stop'], ['a', 'b'])
        plain = s.validate_payload(base | {'top_k': None, 'logit_bias': None, 'timings_per_token': None, 'stop': []})
        self.assertFalse({'top_k', 'stop', 'logit_bias', 'timings_per_token'} & set(plain))
        for bad in ({'stop': ['x'] * 9}, {'stop': [1]}, {'stop': ''}, {'stop': {'a': 1}}, {'presence_penalty': '1'}, {'top_k': True}, {'min_p': float('nan')},
                    {'repetition_penalty': float('inf')}, {'logit_bias': [1]}, {'logit_bias': {'1': 'a'}}, {'timings_per_token': 1}):
            with self.assertRaises(Conflict, msg=bad): s.validate_payload(base | bad)

    def test_structured_fields_are_validated_before_the_backend_compiles_them(self):
        base = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]}
        tool = {'type': 'function', 'function': {'name': 'get_weather', 'description': 'd', 'parameters': {'type': 'object', 'properties': {'city': {'type': 'string'}}}}}
        out = s.validate_payload(base | {'tools': [tool], 'tool_choice': 'auto', 'temperature': 0.7, 'top_p': 0.9, 'seed': 42, 'reasoning_effort': 'high',
                                         'response_format': {'type': 'json_schema', 'json_schema': {'name': 'r', 'schema': {'type': 'object'}, 'strict': True, 'extra': 1}}})
        self.assertEqual(out['tools'], [tool]); self.assertEqual(out['tool_choice'], 'auto')
        self.assertEqual(out['response_format'], {'type': 'json_schema', 'json_schema': {'name': 'r', 'schema': {'type': 'object'}, 'strict': True}})
        self.assertEqual((out['temperature'], out['top_p'], out['seed'], out['reasoning_effort']), (0.7, 0.9, 42, 'high'))
        named = {'type': 'function', 'function': {'name': 'get_weather', 'extra': 'x'}}
        self.assertEqual(s.validate_payload(base | {'tool_choice': named})['tool_choice'], {'type': 'function', 'function': {'name': 'get_weather'}})
        self.assertEqual(s.validate_payload(base | {'response_format': {'type': 'json_object', 'schema': {'type': 'object'}}})['response_format'], {'type': 'json_object', 'schema': {'type': 'object'}})
        self.assertNotIn('tools', s.validate_payload(base | {'tools': []}))
        calls = [{'id': 'call_1', 'type': 'function', 'function': {'name': 'f', 'arguments': '{}'}}]
        both = s.validate_payload(base | {'messages': [{'role': 'assistant', 'content': None, 'tool_calls': calls}, {'role': 'tool', 'content': 'ok', 'tool_call_id': 'call_1'}]})
        self.assertEqual(both['messages'][0]['tool_calls'], calls)
        deep = {'type': 'object'}
        for _ in range(40): deep = {'type': 'object', 'properties': {'a': deep}}
        huge = [{'type': 'function', 'function': {'name': f'f{i}', 'parameters': {'x': 'y' * 2000}}} for i in range(40)]
        for bad in ({'tools': 'x'}, {'tools': [{'type': 'code'}]}, {'tools': [{'type': 'function', 'function': {'name': 'bad name'}}]},
                    {'tools': [{'type': 'function', 'function': {'name': 'f', 'parameters': []}}]}, {'tools': huge},
                    {'tools': [{'type': 'function', 'function': {'name': 'f', 'parameters': deep}}]}, {'tool_choice': 'always'}, {'tool_choice': {'type': 'function'}},
                    {'response_format': 'json'}, {'response_format': {'type': 'xml'}}, {'response_format': {'type': 'json_schema'}},
                    {'response_format': {'type': 'json_schema', 'json_schema': {'schema': deep}}}, {'response_format': {'type': 'json_object', 'schema': []}},
                    {'temperature': 'hot'}, {'temperature': -1}, {'temperature': float('nan')}, {'top_p': 2}, {'seed': 'x'}, {'seed': True}, {'seed': 10**400},
                    {'reasoning_effort': 'x' * 30}, {'reasoning_effort': 1}, {'logit_bias': {'': 1}},
                    {'messages': [{'role': 'assistant', 'content': None, 'tool_calls': 'x'}]},
                    {'messages': [{'role': 'assistant', 'content': None, 'tool_calls': [{'function': {'name': 'f', 'arguments': {}}}]}]},
                    {'messages': [{'role': 'tool', 'content': 'ok', 'tool_call_id': 'x' * 201}]}, {'messages': [{'role': 'user', 'content': 'hi', 'name': 5}]}):
            with self.assertRaises(Conflict, msg=bad): s.validate_payload(base | bad)

    def test_huge_integers_and_out_of_range_values_are_409_not_503(self):
        base = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]}
        for bad in ({'presence_penalty': 10**400}, {'presence_penalty': 5}, {'top_k': 1.5}, {'top_k': -1}, {'min_p': 2}, {'repetition_penalty': -1}, {'logit_bias': {'1': 1000}}):
            with self.assertRaises(Conflict): s.validate_payload(base | bad)
        out = s.validate_payload(base | {'presence_penalty': 1.5, 'top_k': 40, 'min_p': 0.05, 'logit_bias': {'1': -5}})
        self.assertEqual((out['presence_penalty'], out['top_k'], out['min_p'], out['logit_bias']), (1.5, 40, 0.05, {'1': -5}))


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(self.tmp.name)
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.calls = []
        self.chunks = None
        self.events = b'data: {"type":"logData","data":"{\\"source\\":\\"upstream\\",\\"data\\":\\"Loading checkpoint shards: 40% Completed | 2/5\\"}"}\n\ndata: {"type":"modelStatus","data":"x"}\n\ndata: not-json\n\n'
        def upstream(req):
            self.calls.append(str(req.url))
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'unloaded'}}, {'id': SINGLE, 'status': {'value': 'unloaded'}}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            if req.url.path == '/api/events': return httpx.Response(200, content=self.events, headers={'content-type': 'text/event-stream'})
            if req.url.path == '/v1/chat/completions' and self.chunks is not None: return httpx.Response(200, stream=Chunks(self.chunks), headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, json={'ok': True})
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.transport = httpx.ASGITransport(app=s.app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url='http://test:9410', headers={'Authorization': 'Bearer ' + API_KEY})

    async def asyncTearDown(self):
        await s.deck_runtime().close()
        await self.client.aclose(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def test_api_auth_and_listener_cannot_be_forged(self):
        self.assertEqual((await self.client.get('/bridge/ownlight/requests', headers={'Authorization': 'bad'})).status_code, 401)
        self.assertEqual((await self.client.get('/bridge/ownlight/requests')).status_code, 200)
        self.assertEqual((await self.client.get('/v1/models')).status_code, 404)
        self.assertEqual((await self.client.get('/bridge/status')).status_code, 404)
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as lan:
            r = await lan.get('/bridge/ownlight/state', headers={'Authorization': 'Bearer ' + API_KEY, 'X-Forwarded-Port': '9410'})
            self.assertEqual(r.status_code, 404)
            self.assertEqual((await lan.get('/v1/models')).status_code, 200)

    async def test_an_empty_key_never_authenticates(self):
        with patch.object(s, 'API_KEY', ''):
            self.assertEqual((await self.client.get('/bridge/ownlight/requests', headers={'Authorization': 'Bearer '})).status_code, 401)

    async def test_quarantine_locks_both_gateways_until_recovery_resumes(self):
        await s.quarantine('fixture')
        for port in (9292, 11434):
            async with httpx.AsyncClient(transport=self.transport, base_url=f'http://test:{port}') as c:
                for path in ('/v1/chat/completions', '/api/generate', '/api/models/unload'):
                    r = await c.post(path, json={'model': MODEL}); self.assertEqual(r.status_code, 409, (port, path, r.text))
                self.assertEqual((await c.get('/v1/models')).status_code, 200)
        with self.assertRaises(Conflict): await s.enter_request(MODEL)
        state = (await self.client.get('/bridge/ownlight/state')).json()
        self.assertTrue(state['locked']); self.assertTrue(state['maintenance'])
        s.RT.requests['busy'] = {'model': MODEL, 'machine': 'head'}
        r = await self.client.post('/bridge/ownlight/recovery/resume', json={})
        self.assertEqual(r.status_code, 409); self.assertIn('Recovery waits', r.json()['error']['message'])
        s.RT.requests.clear()
        with patch.object(s, 'unload', AsyncMock(return_value=False)):
            r = await self.client.post('/bridge/ownlight/recovery/resume', json={})
        self.assertEqual(r.status_code, 409); self.assertEqual(s.DB.setting('quarantine'), '1')
        s.DB.set_setting('deck.control-pending', 'x')
        with patch.object(s, 'unload', AsyncMock(return_value=True)) as unload:
            r = await self.client.post('/bridge/ownlight/recovery/resume', json={})
        self.assertEqual(r.status_code, 200, r.text); self.assertEqual(r.json(), {'quarantined': False})
        unload.assert_awaited_once()
        self.assertEqual((s.DB.setting('quarantine'), s.DB.setting('maintenance'), s.DB.setting('deck.control-pending', '')), ('0', '0', ''))
        state = (await self.client.get('/bridge/ownlight/state')).json()
        self.assertFalse(state['locked']); self.assertFalse(state['maintenance'])
        self.assertIn('recovery.resumed', [r['action'] for r in s.DB.query('SELECT action FROM audit')])
        s.DB.set_setting('maintenance', '1')
        with patch.object(s, 'unload', AsyncMock()) as unload:
            self.assertEqual((await self.client.post('/bridge/ownlight/recovery/resume', json={})).json(), {'quarantined': False})
        unload.assert_not_awaited()
        self.assertEqual(s.DB.setting('maintenance'), '0')

    async def test_unload_waits_for_memory_to_settle_and_audits_when_it_does_not(self):
        with patch.object(s, 'available_gib', return_value=10.0), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0), patch.object(s, 'largest_process', return_value='36692 30574512 llama-server'):
            await s.unload()
        row = s.DB.query("SELECT detail FROM audit WHERE action='cleanup.memory-slow' ORDER BY id DESC LIMIT 1")
        self.assertTrue(row and 'llama-server' in row[0]['detail'])
        with patch.object(s, 'available_gib', return_value=200.0):
            self.assertTrue(await s.settle_memory())

    async def test_settle_memory_kills_orphaned_backends_before_giving_up(self):
        readings = iter([10.0, 150.0])
        killed = []
        with patch.object(s, 'available_gib', lambda: next(readings, 150.0)), patch.object(s, 'orphaned_backends', return_value=[36692]), \
                patch.object(s.os, 'kill', lambda pid, sig: killed.append((pid, sig))), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0):
            self.assertTrue(await s.settle_memory())
        self.assertEqual(killed, [(36692, s.signal.SIGKILL)])
        self.assertEqual(s.DB.query("SELECT COUNT(*) n FROM audit WHERE action='cleanup.orphan-killed'")[0]['n'], 1)

    async def test_boot_cleanup_waits_for_the_model_services_before_quarantining(self):
        s.DB.set_setting('booted', '1')
        attempts = []
        async def flaky():
            attempts.append(1)
            if len(attempts) < 3: raise RuntimeError('connection refused')
        with patch.object(s, 'unload', flaky), patch.object(s, 'BOOT_UNLOAD_DELAY', 0.001):
            async with s.lifespan(s.app): pass
        self.assertEqual(len(attempts), 3)
        self.assertEqual(s.DB.setting('quarantine'), '0')
        async def broken(): raise RuntimeError('still down')
        with patch.object(s, 'unload', broken), patch.object(s, 'BOOT_UNLOAD_DELAY', 0.001), patch.object(s, 'BOOT_UNLOAD_ATTEMPTS', 2):
            async with s.lifespan(s.app): pass
        self.assertEqual(s.DB.setting('quarantine'), '1')
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))

    async def test_startup_refuses_a_short_api_key_or_a_missing_data_key(self):
        with patch.object(s, 'API_KEY', 'short'), self.assertRaisesRegex(RuntimeError, 'OWNLIGHT_API_KEY'):
            async with s.lifespan(s.app): pass
        with patch.object(s, 'DATA_KEY', ''), self.assertRaisesRegex(RuntimeError, 'OWNLIGHT_DATA_KEY'):
            async with s.lifespan(s.app): pass

    async def test_unhandled_errors_log_a_traceback_without_the_request_body(self):
        with patch.object(s.deck_runtime(), 'route', side_effect=RuntimeError('fixture failure')):
            with self.assertLogs('ownlight', level='ERROR') as logs:
                r = await self.client.post('/bridge/ownlight/chats?tenant=QUERY-MARKER', json={'model': 'PAYLOAD-MARKER'}, headers={'X-Secret': 'HEADER-MARKER'})
        self.assertEqual(r.status_code, 503); self.assertEqual(r.json()['error']['code'], 'fleet_unavailable')
        text = '\n'.join(logs.output)
        self.assertIn('Traceback', text); self.assertIn('fixture failure', text); self.assertIn('POST /bridge/ownlight/chats', text)
        for marker in ('PAYLOAD-MARKER', 'HEADER-MARKER', 'QUERY-MARKER', API_KEY): self.assertNotIn(marker, text)

    async def test_scheduler_errors_are_logged_and_audited_then_retried(self):
        with patch.object(s, 'sweep', AsyncMock(side_effect=RuntimeError('fixture failure'))):
            with self.assertLogs('ownlight', level='ERROR') as logs:
                task = asyncio.create_task(s.tick()); await asyncio.sleep(0.05); task.cancel()
                with contextlib.suppress(BaseException): await task
        self.assertIn('fixture failure', '\n'.join(logs.output))
        self.assertEqual(s.DB.query("SELECT action FROM audit WHERE action='scheduler.error'"), [{'action': 'scheduler.error'}])

    async def test_sweep_cancels_requests_past_their_deadline(self):
        task = asyncio.create_task(asyncio.Event().wait())
        s.RT.requests['late'] = {'model': MODEL, 'machine': 'head', 'task': task, 'deadline': s.now() - 1}
        s.RT.requests['current'] = {'model': MODEL, 'machine': 'head', 'task': None, 'deadline': s.now() + 60}
        with patch.object(s.deck_runtime(), 'tick', AsyncMock()):
            await s.sweep()
        with contextlib.suppress(asyncio.CancelledError): await task
        self.assertTrue(task.cancelled()); self.assertTrue(s.RT.requests['late']['cancelRequested'])
        self.assertNotIn('cancelRequested', s.RT.requests['current'])

    async def test_ollama_model_introspection_is_read_only(self):
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            self.assertEqual((await c.post('/api/show', json={'name': 'x'})).status_code, 200)
        self.assertTrue(any(call.endswith('/api/show') for call in self.calls))
        self.assertTrue(self.calls[-1].startswith(s.OLLAMA))
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as c:
            self.assertEqual((await c.post('/api/show', json={'name': 'x'})).status_code, 200)
        self.assertEqual(self.calls[-1], s.LLAMA + '/api/show')

    async def test_without_ollama_its_listener_port_is_just_the_gateway(self):
        support.configure(self.tmp.name, head={'ollamaUrl': None})
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            self.assertEqual((await c.post('/api/show', json={'name': 'x'})).status_code, 200)
        self.assertEqual(self.calls, [s.LLAMA + '/api/show'])
        await s.clear_other_domain('llama')
        self.assertFalse(any('/api/ps' in call for call in self.calls))

    async def test_typical_load_seconds_prefers_measurements_then_profiles_then_a_default(self):
        self.assertEqual(s.typical_load_seconds(MODEL), 324)
        self.assertEqual(s.typical_load_seconds('unknown-model'), s.DEFAULT_LOAD_SECONDS)
        for seconds in (200, 210, 220): s.DB.record_load(MODEL, seconds)
        self.assertEqual(s.typical_load_seconds(MODEL), 210)
        models = (await self.client.get('/bridge/ownlight/state')).json()['models']
        self.assertEqual({m['id']: m['typicalLoadSeconds'] for m in models}, {MODEL: 210, SINGLE: 126})

    async def test_load_progress_combines_memory_time_and_logs_without_going_backwards(self):
        readings = iter([200.0, 200.0, 200.0, 150.0, 120.0, 200.0])
        with patch.object(s, 'available_gib', lambda: next(readings, 200.0)), patch.object(s, 'watch_load_logs', AsyncMock()):
            self.assertIsNone(s.load_progress())
            load = s.begin_load(MODEL)
            self.assertEqual(load['typical'], 324)
            self.assertEqual(s.load_progress()['fraction'], 0.0)
            load['began'] -= 162
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source'], p['elapsedSeconds']), (0.5, 'time', 162))
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source']), (0.5, 'time'))
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source']), (0.762, 'memory'))
            load['log'] = 1.0
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source']), (0.99, 'log'))
            load['log'] = 0.0; load['began'] -= 100000
            self.assertEqual(s.load_progress()['fraction'], 0.99)
            self.assertEqual((p['model'], p['typicalSeconds']), (MODEL, 324))
            self.assertNotIn('leaseId', p)
            self.assertTrue(s.begin_load(MODEL) is load)
            self.assertGreaterEqual(s.end_load(MODEL), 100000)
        self.assertIsNone(s.load_progress()); self.assertIsNone(s.RT.load)
        self.assertEqual(len(s.DB.query('SELECT id FROM load_times')), 1)
        self.assertIsNone(s.end_load(MODEL))

    async def test_llama_swap_log_hints_are_optional_and_never_fail_a_load(self):
        load = s.begin_load(MODEL)
        for _ in range(20): await asyncio.sleep(0.005)
        self.assertEqual(load['log'], 0.4)
        self.assertEqual(s.load_progress()['source'], 'log')
        s.end_load(MODEL, record=False)
        self.assertIsNone(s.RT.events_task)
        self.events = b'\x00garbage'
        with patch.object(s.RT.http, 'send', AsyncMock(side_effect=httpx.ConnectError('down'))):
            load = s.begin_load(MODEL)
            for _ in range(10): await asyncio.sleep(0.005)
        self.assertIsNone(load['log']); self.assertIsNotNone(s.load_progress())
        s.end_load(MODEL, record=False)

    async def test_streams_pass_through_unchanged_and_cold_loads_are_measured(self):
        lines = sse({'choices': [{'index': 0, 'delta': {'content': 'Hi'}}]}, {'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 1}}, b'data: [DONE]\n\n')
        raw = b''.join(lines); self.chunks = [raw[:50], raw[50:]]
        ident, deadline = await s.enter_request(MODEL)
        self.assertTrue(s.RT.requests[ident]['cold'])
        out = b''.join([chunk async for chunk in s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline)])
        self.assertEqual(out, raw)
        self.assertEqual(len(s.DB.query('SELECT id FROM load_times')), 1)
        with patch.object(s, 'running', AsyncMock(return_value=[MODEL])): ident, deadline = await s.enter_request(MODEL)
        out = b''.join([chunk async for chunk in s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline, as_sse=False)])
        self.assertEqual(out, raw)
        self.assertEqual(len(s.DB.query('SELECT id FROM load_times')), 1)
        self.assertFalse(s.RT.requests)

    async def test_requests_get_the_configured_time_limit(self):
        with patch.object(s, 'REQUEST_SECONDS', 90), patch.object(s, 'running', AsyncMock(return_value=[MODEL])):
            ident, deadline = await s.enter_request(MODEL)
        self.assertLessEqual(abs(deadline - (s.now() + 90)), 1)
        await s.finish_request(ident)

    async def test_alerts_are_posted_once_per_kind_with_title_and_priority_and_never_raise(self):
        posts = []
        def sink(req):
            posts.append((str(req.url), req.headers.get('Title'), req.headers.get('Priority'), req.headers.get('Authorization'), req.content))
            return httpx.Response(200, json={'id': 'x'})
        client = httpx.AsyncClient(transport=httpx.MockTransport(sink))
        with patch.dict(s.SETTINGS, {'alertUrl': 'https://ntfy.example/ownlight-test'}), patch.object(s, 'ALERT_TOKEN', 'tk_secret'), patch.object(s.RT, 'http', client):
            await s.quarantine('fixture-1')
            await s.quarantine('fixture-2')
            self.assertIsNotNone(s.alert('boot.recovery-failed', 'The model services did not answer.'))
            with patch.object(s, 'available_gib', return_value=10.0), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0), patch.object(s, 'largest_process', return_value='1 2 llama-server'):
                self.assertFalse(await s.settle_memory())
            await asyncio.sleep(0.05)
            self.assertEqual(len(posts), 3)
            self.assertEqual(posts[0][:4], ('https://ntfy.example/ownlight-test', 'Ownlight', 'high', 'Bearer tk_secret'))
            self.assertTrue(posts[0][4].startswith(b'quarantine: Cleanup failed (fixture-1)'))
            self.assertEqual(posts[1][2], None); self.assertTrue(posts[1][4].startswith(b'boot.recovery-failed: '))
            self.assertTrue(posts[2][4].startswith(b'cleanup.memory-slow: '))
            s.RT.alerted.clear()
            with patch.object(s, 'orphaned_backends', return_value=[4242]), patch.object(s.os, 'kill', lambda pid, sig: None):
                s.kill_orphaned_backends()
            await asyncio.sleep(0.05)
            self.assertTrue(posts[-1][4].startswith(b'cleanup.orphan-killed: '))
            s.RT.alerted.clear()
            with patch.object(client, 'post', AsyncMock(side_effect=httpx.ConnectError('down'))):
                with self.assertLogs('ownlight', level='WARNING') as logs:
                    task = s.alert('quarantine', 'again', 'high'); await task
            self.assertIn('could not be delivered', '\n'.join(logs.output)); self.assertNotIn('ntfy.example', '\n'.join(logs.output))
        await client.aclose()
        self.assertIsNone(s.alert('quarantine', 'silent', 'high'))
        self.assertEqual(len(posts), 4)

    async def test_start_and_stop_send_low_priority_alerts(self):
        posts = []; real = httpx.AsyncClient
        def sink(req):
            if str(req.url) == 'https://ntfy.example/t': posts.append((req.headers.get('Priority'), req.content))
            return httpx.Response(200, json={})
        with patch.dict(s.SETTINGS, {'alertUrl': 'https://ntfy.example/t'}), patch.object(s, 'unload', AsyncMock(return_value=True)), \
                patch.object(s.httpx, 'AsyncClient', lambda **kw: real(transport=httpx.MockTransport(sink))):
            async with s.lifespan(s.app): await asyncio.sleep(0.02)
        self.assertEqual([p[0] for p in posts], ['low', 'low'])
        self.assertTrue(posts[0][1].startswith(b'server.start: ') and posts[1][1].startswith(b'server.stop: '))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_defaults_fill_the_server_and_the_head_runtime(self):
        loaded = support.configure(self.tmp.name)
        settings, head = loaded.settings, loaded.fleet.head
        self.assertEqual((settings['api'], settings['gateway']), ({'host': '127.0.0.1', 'port': 9410}, {'host': '0.0.0.0', 'port': 9292}))
        self.assertEqual(settings['limits']['loadTimeoutSeconds'], 1200)
        self.assertIsNone(settings['tuningReview']); self.assertIsNone(settings['orchestratorUrl'])
        self.assertEqual(head['swapUrl'], 'http://127.0.0.1:9293')
        self.assertEqual(head['llamaSwap']['unit'], 'llama-swap.service')
        self.assertEqual(head['memory']['budgetGiB'], 112)
        self.assertTrue(head['llamaServer'].endswith('/home/llama.cpp/build/bin/llama-server'))
        self.assertEqual(loaded.fleet.by_id['worker'], support.PARTNER)
        self.assertEqual(loaded.profiles[SINGLE]['context'], 131072)
        self.assertNotIn('tools', loaded.profiles[SINGLE])
        self.assertTrue(loaded.catalog[SINGLE]['tools'])

    def test_invalid_settings_name_the_field(self):
        for server, pattern in (({'api': {'host': '127.0.0.1', 'port': 9292}}, 'different ports'), ({'stateDir': 'relative'}, 'stateDir'),
                                ({'publicApiBase': 'ftp://x'}, 'publicApiBase'), ({'limits': {'loadSeconds': 1}}, 'limits'),
                                ({'tuningReview': {'claudeBinary': 'claude'}}, 'tuningReview'), ({'unknown': 1}, 'unknown')):
            with self.subTest(server=server), self.assertRaisesRegex(support.config.ConfigError, pattern):
                support.configure(self.tmp.name, **server)
        for head, pattern in (({'ssh': 'owner@192.0.2.1'}, 'server runs on the head'), ({'llamaSwap': {'unit': 'bad unit'}}, 'unit'),
                              ({'memory': {'budgetGiB': -1}}, 'positive'), ({'vllmImage': 'image; rm -rf /'}, 'vllmImage')):
            with self.subTest(head=head), self.assertRaisesRegex(support.config.ConfigError, pattern):
                support.configure(self.tmp.name, head=head)
        with self.assertRaisesRegex(support.config.ConfigError, 'only set on the head'):
            support.configure(self.tmp.name, machines=[support.HEAD, {**support.PARTNER, 'vllmImage': 'x'}])

    def test_catalog_entries_are_validated(self):
        good = support.CATALOG['models'][SINGLE]
        for entry, pattern in (({**good, 'engine': 'magic'}, 'engine'), ({**good, 'profile': {**good['profile'], 'nodes': 3}}, 'nodes'),
                               ({**good, 'surprise': True}, 'profile and optionally'), ({**good, 'storage': {'paths': ['/abs'], 'launcherSha256': 'a' * 64}}, 'storage'),
                               ({'profile': {**good['profile'], 'sourceModel': 'missing'}}, 'sourceModel')):
            with self.subTest(entry=entry), self.assertRaisesRegex(support.config.ConfigError, pattern):
                support.configure(self.tmp.name, catalog={'models': {SINGLE: entry}})

    def test_shipped_examples_load(self):
        folder = Path(support.ROOT)
        loaded = support.config.load(folder / 'config.example.json', Path('/home/owner'))
        self.assertEqual(loaded.settings['catalog'], str(folder / 'catalog.example.json'))
        self.assertTrue(loaded.profiles)
        self.assertEqual(loaded.fleet.head['llamaSwap']['profilesDir'], '/home/owner/ownlight/profiles')


if __name__ == '__main__':
    unittest.main()
