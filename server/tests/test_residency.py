import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, Conflict
from model_deck_server.deck import Deck
from model_deck_server.residency import MemoryChoice, memory_reserve


class ResidencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        support.configure(self.root, resident=True)
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'begin_load'), patch.object(s, 'end_load')]
        for p in self.patches: p.start()
        self.deck = s.deck_runtime()
        self.loaded = {'a': 20, 'b': 20}
        self.costs = {'a': 20, 'b': 20, 'c': 90, 'small': 8, 'huge': 120, 'dual': 90}
        self.nodes = {m: (2 if m in ('dual', 'b') else 1) for m in self.costs}
        self.calls = []
        self.failure = False
        self.hold = None
        self.load_entered = asyncio.Event()
        self.worker_external = 0

        async def upstream(req):
            self.calls.append((req.method, req.url.path))
            if req.url.path == '/running':
                return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in self.loaded]})
            if req.url.path.startswith('/api/models/unload/'):
                self.loaded.pop(req.url.path.rsplit('/', 1)[1], None)
                return httpx.Response(200)
            if req.url.path.startswith('/upstream/'):
                model = req.url.path.split('/')[2]
                self.loaded[model] = self.costs[model]
                self.load_entered.set()
                if self.hold: await self.hold.wait()
                return httpx.Response(500 if self.failure else 200, json={'data': [{'id': model}]})
            if req.url.path == '/v1/chat/completions':
                return httpx.Response(200, content=b'data: [DONE]\n\n')
            raise AssertionError(req.url.path)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async def profile(model, *args, **kwargs):
            if model not in self.costs: raise Conflict('Unknown model')
            return {'id': model, 'nodes': self.nodes[model], 'memoryGiB': self.costs[model] + 8, 'available': True}
        async def memory(nodes):
            result = [(121 - sum(self.loaded.values()), 121)]
            if nodes == 2:
                result.append((121 - self.worker_external - sum(v for m, v in self.loaded.items() if self.nodes[m] == 2), 121))
            return result
        async def catalog():
            return [await profile(m) for m in self.costs]
        self.patches += [patch.object(s, 'require_model', side_effect=profile), patch.object(s, 'catalog', side_effect=catalog),
                         patch.object(s, 'memory_need', side_effect=lambda m: self.costs[m] + 8),
                         patch.object(self.deck, 'resident_memory', side_effect=memory)]
        for p in self.patches[-4:]: p.start()
        s.RT.requests['owned'] = {'model': 'c'}

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def load(self, model):
        await self.deck.ensure_resident(model, time.time() + 10, 'owned')

    async def test_a_loaded_model_the_catalog_lacks_is_named_and_never_blamed_on_the_request(self):
        self.loaded['stray'] = 70  # Loaded on the Sparks' llama-swap outside Model Deck.
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        self.assertEqual([m['id'] for m in ask.exception.memory_choice['models']], ['a', 'b'])
        self.loaded = {'stray': 100}
        with self.assertRaisesRegex(Conflict, '^Loaded model stray is not in the Model Deck catalog, so Model Deck cannot unload it. '
                                              'Unload it on the DGX Spark pair, then retry.$'):
            await self.load('c')

    async def test_a_choice_that_leaves_the_partner_short_names_it(self):
        self.worker_external = 30
        with self.assertRaises(MemoryChoice) as ask: await self.load('dual')
        with self.assertRaisesRegex(Conflict, r'^Spark 2 still needs 27\.0 GiB\. Pick a model that runs on both Sparks\.$'):
            await self.deck.prepare_resident('dual', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        self.assertEqual(set(self.loaded), {'a', 'b'})

    async def test_a_choice_that_frees_too_little_names_the_machine_and_the_gibibytes(self):
        self.loaded['small'] = 8
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['small']})
        with self.assertRaisesRegex(Conflict, r'^The selected models did not free enough memory \(Spark 1 still needs 17\.0 GiB\)\.'):
            await self.load('c')

    async def test_retains_multiple_models_and_warm_request_never_reloads(self):
        await self.load('small')
        self.assertEqual(set(self.loaded), {'a', 'b', 'small'})
        self.calls.clear()
        await self.load('a')
        self.assertTrue(all(call == ('GET', '/running') for call in self.calls))
        self.assertIsNotNone(self.deck.db.get('settings', 'resident:a'))

    async def test_desktop_chat_refuses_an_unloaded_model_after_stale_fleet_admission(self):
        s.RT.requests['owned']['noAutoLoad'] = True
        with self.assertRaisesRegex(Conflict, 'no longer loaded'):
            await self.load('small')
        self.assertEqual(set(self.loaded), {'a', 'b'})
        self.assertTrue(all(call == ('GET', '/running') for call in self.calls))
        await self.load('a')
        self.assertEqual(set(self.loaded), {'a', 'b'})

    async def test_unloads_user_choice_instead_of_least_recently_used(self):
        self.deck.db.put('settings', 'resident:a', {'lastUsed': 10})
        self.deck.db.put('settings', 'resident:b', {'lastUsed': 20})
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        self.assertEqual(set(self.loaded), {'a', 'b'})
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['b']})
        await self.load('c')
        self.assertEqual(set(self.loaded), {'a', 'c'})
        self.assertEqual([p for method, p in self.calls if method == 'POST'], ['/api/models/unload/b'])
        self.assertEqual(s.DB.setting('deck.residency-pending'), '')

    async def test_worker_shortage_evicts_worker_resident_not_head_only_model(self):
        self.loaded = {'a': 1, 'b': 20}
        self.worker_external = 4
        self.deck.db.put('settings', 'resident:a', {'lastUsed': 0})
        self.deck.db.put('settings', 'resident:b', {'lastUsed': 20})
        with self.assertRaises(MemoryChoice) as ask: await self.load('dual')
        self.assertEqual([m['id'] for m in ask.exception.memory_choice['models']], ['b'])
        await self.deck.prepare_resident('dual', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['b']})
        await self.load('dual')
        self.assertEqual(set(self.loaded), {'a', 'dual'})

    async def test_impossible_model_rejected_before_eviction(self):
        with self.assertRaises(Conflict): await self.load('huge')
        self.assertEqual(set(self.loaded), {'a', 'b'})
        self.assertFalse(any(method == 'POST' for method, _ in self.calls))

    async def test_failed_load_cleans_only_new_model(self):
        self.failure = True
        with self.assertRaises(Conflict): await self.load('small')
        self.assertEqual(set(self.loaded), {'a', 'b'})
        self.assertEqual(s.DB.setting('deck.residency-pending'), '')

    async def test_cancellation_cleans_target_before_releasing_admission(self):
        self.hold = asyncio.Event()
        task = asyncio.create_task(self.load('small'))
        await self.load_entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertEqual(set(self.loaded), {'a', 'b'})
        self.assertIn('owned', s.RT.requests)
        self.assertEqual(s.DB.setting('deck.residency-pending'), '')

    async def test_other_request_or_recovery_prevents_all_eviction(self):
        s.RT.requests['other'] = {}
        with self.assertRaises(Conflict): await self.load('c')
        s.RT.requests.pop('other')
        await s.quarantine('fixture')
        with self.assertRaises(Conflict): await self.load('c')
        self.assertFalse([c for c in self.calls if c[1] != '/running'])  # Reading what is loaded is allowed; unloading or loading is not.

    async def test_manual_unload_affects_only_selected_model(self):
        await self.deck.unload_resident('a', time.time() + 10, 'owned')
        self.assertEqual(set(self.loaded), {'b'})

    async def unload_control(self, model):
        s.RT.requests.clear()
        with patch.object(s, 'clear_other_domain', AsyncMock()):
            operation = await self.deck.start_control('unload', {'model': model})
            await self.settled(operation)
        return operation

    async def settled(self, operation):
        for _ in range(200):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)

    async def test_an_unload_refused_before_the_runtime_is_asked_locks_nothing(self):
        catalog = s.require_model.side_effect
        answers = iter([True])
        async def asleep_since_the_click(model, *args, **kwargs):
            if next(answers, False): return await catalog(model)
            raise Conflict('This model is not in the qualified live catalog.')
        with patch.object(s, 'require_model', side_effect=asleep_since_the_click):
            operation = await self.unload_control('a')
        self.assertEqual(operation['status'], 'failed')
        self.assertIn('not in the qualified live catalog', operation['error'])
        self.assertEqual(s.DB.setting('quarantine', '0'), '0')
        self.assertEqual(s.DB.setting('deck.residency-pending', ''), '')
        self.assertFalse(any(method == 'POST' for method, _ in self.calls))
        ident, _ = await s.enter_request('b')
        await s.finish_request(ident)

    async def test_an_unload_whose_machine_refuses_the_connection_locks_nothing(self):
        with patch.object(s.RT.http, 'post', AsyncMock(side_effect=httpx.ConnectError('asleep'))):
            operation = await self.unload_control('a')
        self.assertEqual(operation['status'], 'failed')
        self.assertIn('did not answer, so nothing was unloaded', operation['error'])
        self.assertEqual(s.DB.setting('quarantine', '0'), '0')
        self.assertEqual(s.DB.setting('deck.residency-pending', ''), '')
        self.assertEqual(set(self.loaded), {'a', 'b'})

    async def test_unknown_or_nonready_runtime_never_evicted(self):
        with patch.object(s, 'fetch_json', AsyncMock(return_value={'running': [{'model': 'a', 'state': 'starting'}]})):
            with self.assertRaises(Conflict): await self.load('c')
        self.loaded['unknown'] = 20
        with self.assertRaises(Conflict): await self.load('c')
        self.assertIn('unknown', self.loaded)

    async def test_state_and_generated_profile_advertise_no_ttl(self):
        ident = 'e' * 24
        folder = self.root / ident
        folder.mkdir()
        self.deck.root = self.root
        self.deck.vllm_image = 'sha256:' + 'a' * 64
        self.deck.db.put('artifacts', ident, {'id': ident, 'repo': 'test/model', 'format': 'safetensors', 'total': 1500000000, 'files': [], 'destinations': ['head']})
        row = self.deck.profile_spec({'artifactId': ident, 'engine': 'vllm', 'context': 2048, 'memoryFraction': .1})
        config = self.deck.config_entry(row)
        self.assertEqual(config['models'][row['id']]['ttl'], 0)
        self.assertFalse(config['groups'][row['id']]['exclusive'])
        self.assertEqual(row['profile']['ttl'], 0)

    async def test_cold_personal_admission_defers_memory_decision_to_allocator(self):
        s.RT.requests.clear()
        with patch.object(s, 'running', AsyncMock(return_value=[])), patch.object(s, 'available_gib', return_value=1), patch.object(s, 'clear_other_domain', AsyncMock()):
            ident, _ = await s.enter_request('small')
        self.assertTrue(s.RT.requests[ident]['cold'])
        await s.finish_request(ident)

    async def test_streaming_requests_apply_residency(self):
        with patch.object(self.deck, 'ensure_resident', AsyncMock()) as prepare:
            generator = s.stream_upstream('/v1/chat/completions', {'model': 'small'}, s.LLAMA, 'owned', time.time() + 10)
            async for _ in generator: pass
            prepare.assert_awaited_once()

    async def test_a_streamed_request_that_needs_room_gets_the_choice_not_a_retry(self):
        frames = []
        async for frame in s.stream_upstream('/v1/chat/completions', {'model': 'c'}, s.LLAMA, 'owned', time.time() + 10):
            frames.append(frame)
        error = json.loads(frames[-1].decode().removeprefix('data: '))['error']
        self.assertEqual(error['code'], 'unload_required')
        self.assertEqual(error['memoryChoice']['model'], 'c')
        self.assertTrue(error['memoryChoice']['token'])
        self.assertIn("Ownlight's Local tab", error['message'])
        self.assertEqual(set(self.loaded), {'a', 'b'})
        s.RT.requests['owned'] = {'model': 'c'}  # The first stream released its admission.
        frames = [f async for f in s.stream_upstream('/api/chat', {'model': 'c'}, s.LLAMA, 'owned', time.time() + 10, as_sse=False)]
        line = json.loads(frames[-1])
        self.assertEqual((line['code'], line['memoryChoice']['model']), ('unload_required', 'c'))

    def test_claude_code_is_told_not_to_retry_a_memory_choice(self):
        from model_deck_server.anthropic import Stream
        stream = Stream('c')
        stream.failure = {'message': "Unload a in Ownlight's Local tab, then send again.", 'code': 'unload_required'}
        self.assertIn(b'"type": "invalid_request_error"', stream.error_event())
        stream.failure = {'message': 'The model connection ended.', 'code': 'upstream_unavailable'}
        self.assertIn(b'"type": "api_error"', stream.error_event())

    async def test_nonstreaming_lan_requests_use_same_residency_allocator(self):
        s.RT.requests.clear()
        with patch.object(self.deck, 'ensure_resident', AsyncMock()) as prepare, patch.object(self.deck, 'personal_defaults', side_effect=lambda model, data: data), patch.object(s, 'clear_other_domain', AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as client:
                response = await client.post('/v1/chat/completions', json={'model': 'small', 'stream': False, 'messages': []})
            self.assertEqual(response.status_code, 200)
            prepare.assert_awaited_once()

    async def test_cleanup_failure_locks_the_machine_it_was_changing(self):
        self.failure = True
        with patch.object(s.RT.http, 'post', AsyncMock(side_effect=httpx.ConnectError('fixture'))):
            with self.assertRaises(Conflict): await self.load('small')
        self.assertEqual(s.DB.setting('quarantine'), '0')
        self.assertEqual(s.quarantined(), {'head': 'resident-model-cleanup'})
        self.assertEqual(s.DB.setting('deck.residency-pending'), '')  # The lock is the record now; a later operation elsewhere is not judged by it.
        with self.assertRaisesRegex(Conflict, 'DGX Spark pair is recovering'): await s.enter_request('a')

    async def test_one_dropped_read_during_cleanup_does_not_lock_the_machine(self):
        self.failure = True
        dropped = []
        read = s.swap_entries
        async def once_after_the_unload(base):
            if ('POST', '/api/models/unload/small') in self.calls and not dropped:
                dropped.append(1)
                raise httpx.ReadTimeout('No reply.')
            return await read(base)
        with patch.object(s, 'swap_entries', side_effect=once_after_the_unload):
            with self.assertRaisesRegex(Conflict, 'could not start'): await self.load('small')
        self.assertEqual(dropped, [1])
        self.assertEqual(s.quarantined(), {})
        self.assertEqual(s.DB.setting('deck.residency-pending'), '')
        self.assertNotIn('small', self.loaded)

    def test_gguf_context_cache_is_included_in_memory_requirement(self):
        ident = 'f' * 24
        self.deck.root = self.root
        (self.root / ident).mkdir()
        (self.root / ident / 'model.gguf').touch()
        self.deck.db.put('artifacts', ident, {'id': ident, 'total': 1024**3, 'files': [{'name': 'model.gguf'}]})
        self.deck.db.put('profiles', 'small', {'engine': 'llama.cpp', 'artifactId': ident, 'profile': {'context': 262144}})
        meta = {'general.architecture': 'llama', 'llama.block_count': 32, 'llama.embedding_length': 4096, 'llama.attention.head_count': 32, 'llama.attention.head_count_kv': 32}
        with patch('model_deck_server.residency.gguf_metadata', return_value=meta):
            self.assertGreater(self.deck.resident_requirement('small'), 80)
        with patch('model_deck_server.residency.gguf_metadata', return_value={}):
            self.assertEqual(self.deck.resident_requirement('small'), 112)

    async def test_missing_invalid_expired_and_stale_choices_never_unload(self):
        for change in ('missing', 'unknown', 'empty', 'expired', 'stale', 'other-model'):
            with self.subTest(change=change):
                with self.assertRaises(MemoryChoice) as ask: await self.deck.prepare_resident('c', 'owned')
                token = ask.exception.memory_choice['token']
                choice = {'token': token, 'models': ['a']}
                if change == 'missing': choice = None
                if change == 'unknown': choice['models'] = ['unknown']
                if change == 'empty': choice['models'] = []
                if change == 'expired': self.deck._residency_tickets[token]['expires'] = 0
                if change == 'stale': self.loaded['small'] = 8
                if change == 'other-model': self.deck._residency_tickets[token]['model'] = 'dual'
                with self.assertRaises(MemoryChoice): await self.deck.prepare_resident('c', 'owned', choice)
                self.loaded.pop('small', None)
                self.assertEqual(set(self.loaded), {'a', 'b'})
        self.assertFalse(any(method == 'POST' for method, _ in self.calls))

    async def test_insufficient_choice_never_falls_back_to_other_models(self):
        self.loaded = {'a': 4, 'b': 30}
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        with self.assertRaisesRegex(Conflict, 'did not free enough'): await self.load('c')
        self.assertEqual(self.loaded, {'b': 30})
        self.assertFalse(any(path.startswith('/upstream/') for _, path in self.calls))
        self.assertEqual(s.DB.setting('deck.residency-pending'), '')

    async def test_memory_freed_while_dialog_open_needs_no_unload(self):
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        self.loaded = {'a': 4, 'b': 4}
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        await self.load('c')
        self.assertEqual(set(self.loaded), {'a', 'b', 'c'})
        self.assertFalse(any(method == 'POST' for method, _ in self.calls))

    async def test_control_choice_response_releases_guard_without_starting(self):
        s.RT.requests.clear()
        with self.assertRaises(MemoryChoice) as ask: await self.deck.start_control('load', {'model': 'c'})
        response = s.conflict_response(ask.exception)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(response.body)['error']['code'], 'unload_required')
        self.assertFalse(s.RT.requests)
        self.assertFalse(self.deck.operations)
        self.assertEqual(s.DB.setting('deck.control-pending'), '')
        self.assertEqual(set(self.loaded), {'a', 'b'})

    async def test_chat_choice_does_not_save_or_execute_message(self):
        s.RT.requests.clear()
        chat = self.deck.new_chat('c')
        with patch.object(s, 'clear_other_domain', AsyncMock()), patch.object(self.deck, 'validate_parameters', return_value={}), patch.object(self.deck, 'reasoning_payload', return_value={}):
            with self.assertRaises(MemoryChoice): await self.deck.send_chat(chat['id'], {'content': 'CPU diagnostic held for memory choice'})
        current = self.deck.chat_public(self.deck.db.get('chats', chat['id']))
        self.assertEqual(current['messages'], [])
        self.assertIsNone(current['activeRequest'])
        self.assertFalse(s.RT.requests)
        self.assertFalse(self.deck.chat_tasks)
        self.assertEqual(set(self.loaded), {'a', 'b'})

    async def test_a_private_chat_is_sent_to_the_picker_and_never_handed_a_memory_choice(self):
        """Model Deck's chats are private (X-Ownlight-Chat: ephemeral) and never load a model, so the choice
        of what to unload is the picker's Load, which a chat that finds its model gone is told to use."""
        picker = 'This model is no longer loaded. Choose Load in the model picker'
        s.RT.requests.clear()
        with self.assertRaisesRegex(Conflict, picker) as refused:
            await s.enter_request('c', meta={'ephemeral': True}, wait=False)
        self.assertNotIsInstance(refused.exception, MemoryChoice)
        # Unloaded between admission and the load check: the same answer, though c needs a and b gone to fit.
        s.RT.requests['owned'] = {'model': 'c', 'noAutoLoad': True}
        with self.assertRaisesRegex(Conflict, picker) as refused: await self.load('c')
        self.assertNotIsInstance(refused.exception, MemoryChoice)
        s.RT.requests['owned'] = {'model': 'c'}
        with self.assertRaises(MemoryChoice): await self.load('c')

    async def test_a_request_finishing_on_a_loaded_model_keeps_the_choice_valid(self):
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        s.RT.requests['other'] = {'model': 'a', 'machine': 'head'}
        await s.finish_request('other', True)  # Another client's turn on a loaded model ends while the owner chooses.
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        await self.load('c')
        self.assertEqual(set(self.loaded), {'b', 'c'})

    async def test_accepted_choice_rechecks_snapshot_before_unloading(self):
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        self.loaded['small'] = 8
        with self.assertRaisesRegex(Conflict, 'loaded models changed'): await self.load('c')
        self.assertEqual(set(self.loaded), {'a', 'b', 'small'})
        self.assertFalse(any(method == 'POST' for method, _ in self.calls))


MAC_MODEL = 'deck-' + 'f' * 16


class MachineLockTests(unittest.IsolatedAsyncioTestCase):
    """An operation that cannot finish on one machine locks that machine, never the fleet."""
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        support.configure(root, machines=[support.HEAD, support.PARTNER, support.MAC], resident=True)
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'begin_load'), patch.object(s, 'end_load'),
                        patch.object(s, 'clear_other_domain', AsyncMock())]
        for p in self.patches: p.start()
        self.deck = s.deck_runtime()
        self.deck.db.put('profiles', MAC_MODEL, {'id': MAC_MODEL, 'name': 'Qwen MLX', 'engine': 'mlx', 'machine': 'm3-ultra',
                                                 'profile': {'context': 4096, 'nodes': 1, 'memoryGiB': 20}})
        self.loaded = {'head': {support.MODEL}, 'm3-ultra': {MAC_MODEL}}
        self.mac = None  # How the Mac's llama-swap fails: an exception class for every request, or a function of the request.

        def upstream(req):
            machine = 'm3-ultra' if req.url.host == '192.0.2.21' else 'head'
            if machine == 'm3-ultra' and self.mac:
                failure = self.mac(req) if not isinstance(self.mac, type) else self.mac('The Mac does not answer.')
                if failure: raise failure
            path = req.url.path
            if path == '/running':
                return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in self.loaded[machine]]})
            if path == '/v1/models':
                return httpx.Response(200, json={'data': [{'id': m} for m in self.loaded[machine]]})
            if path == '/api/models/unload':
                self.loaded[machine].clear()
                return httpx.Response(200)
            if path.startswith('/api/models/unload/'):
                self.loaded[machine].discard(path.rsplit('/', 1)[1])
                return httpx.Response(200)
            if path.startswith('/upstream/'):
                model = path.split('/')[2]
                self.loaded[machine].add(model)
                return httpx.Response(200, json={'data': [{'id': model}]})
            raise AssertionError((req.method, str(req.url)))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

        async def profile(model, *args, **kwargs):
            return {'id': model, 'nodes': 1, 'memoryGiB': 20, 'machine': s.machine_of(model), 'available': True}
        self.patches.append(patch.object(s, 'require_model', side_effect=profile))
        self.patches[-1].start()

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def control(self, kind, model):
        operation = await self.deck.start_control(kind, {'model': model})
        for _ in range(200):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        return operation

    async def assert_head_serves(self):
        ident, _ = await s.enter_request(support.MODEL, wait=False)
        await s.finish_request(ident)

    async def test_each_running_model_names_the_machine_it_runs_on(self):
        with patch.object(s, 'telemetry', AsyncMock(return_value=[])):
            status = await s.status()
        self.assertEqual(status['runningModels'], [{'model': support.MODEL, 'machine': 'head', 'state': 'ready'},
                                                   {'model': MAC_MODEL, 'machine': 'm3-ultra', 'state': 'ready'}])
        self.assertEqual(status['running'], [support.MODEL, MAC_MODEL])

    async def test_a_model_ready_on_another_machine_is_still_loaded_where_it_was_asked(self):
        """Two machines may list one model id: the head serving it says nothing about the Mac's copy."""
        self.loaded = {'head': {support.MODEL, MAC_MODEL}, 'm3-ultra': set()}
        reading = {'memoryAvailableGiB': 200, 'memoryTotalGiB': 256}
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value=reading)):
            operation = await self.control('load', MAC_MODEL)
            self.assertEqual(operation['status'], 'completed', operation)
            self.assertEqual(self.loaded['m3-ultra'], {MAC_MODEL})
            # A request for it is a request for the Mac's copy too.
            self.loaded['m3-ultra'].clear()
            ident, _ = await s.enter_request(MAC_MODEL, wait=False)
            self.assertTrue(s.RT.requests[ident]['cold'])
            await s.finish_request(ident)

    async def test_a_control_whose_machine_refuses_the_connection_changes_nothing_and_says_which(self):
        self.mac = httpx.ConnectError
        with patch.object(self.deck, 'remove_profile', AsyncMock()) as remove:
            operation = await self.control('remove-profile', MAC_MODEL)
        self.assertEqual(operation['status'], 'failed')
        self.assertIn('Mac Studio M3 Ultra did not answer', operation['error'])
        remove.assert_not_called()
        self.assertEqual(s.DB.setting('quarantine', '0'), '0')
        self.assertEqual(s.quarantined(), {})
        self.assertEqual(s.DB.setting('deck.control-pending', ''), '')
        await self.assert_head_serves()

    async def test_a_connect_timeout_is_a_machine_that_was_never_asked(self):
        self.mac = httpx.ConnectTimeout
        operation = await self.control('unload', MAC_MODEL)
        self.assertEqual(operation['status'], 'failed')
        self.assertIn('Mac Studio M3 Ultra did not answer, so nothing was unloaded', operation['error'])
        self.assertEqual(s.quarantined(), {})
        self.assertEqual(s.DB.setting('deck.residency-pending', ''), '')

    async def test_unload_remains_running_until_the_machine_is_locked(self):
        self.mac = lambda req: httpx.ReadTimeout('No reply.') if req.method == 'POST' else None
        quarantine = s.quarantine
        seen = []
        async def observe(reason, lane):
            ident, = s.lane_entries(lane)
            seen.append(self.deck.operations[ident]['status'])
            await quarantine(reason, lane)
        with patch.object(s, 'quarantine', observe):
            operation = await self.control('unload', MAC_MODEL)
        self.assertEqual(seen, ['running'])
        self.assertEqual(operation['status'], 'failed')
        self.assertEqual(list(s.quarantined()), ['m3-ultra'])
        self.assertFalse(s.lane_entries('m3-ultra'))

    async def test_an_unverified_unload_locks_only_its_machine(self):
        self.mac = lambda req: httpx.ReadTimeout('No reply.') if req.method == 'POST' else None
        operation = await self.control('unload', MAC_MODEL)
        self.assertEqual(operation['status'], 'failed')
        self.assertEqual(s.DB.setting('quarantine', '0'), '0')
        self.assertEqual(list(s.quarantined()), ['m3-ultra'])
        await self.assert_head_serves()
        with self.assertRaisesRegex(Conflict, 'Mac Studio M3 Ultra is recovering'):
            await s.enter_request(MAC_MODEL, wait=False)
        with self.assertRaisesRegex(Conflict, 'Mac Studio M3 Ultra is recovering'):
            await self.deck.start_control('unload', {'model': MAC_MODEL})
        lanes = {lane['id']: lane for lane in s.lane_state()}
        self.assertEqual((lanes['m3-ultra']['quarantined'], lanes['m3-ultra']['held'], lanes['m3-ultra']['operation']), (True, True, 'recovery'))
        self.assertFalse(lanes['head']['quarantined'])
        state = await self.deck.state()
        # A client that reads only the fleet-wide lock still learns of it and offers Resume.
        self.assertEqual((state['locked'], state['lockReason']), (True, s.recovering('m3-ultra')))
        self.assertFalse(state['fleetLocked'])
        self.mac = None
        self.assertEqual(await s.resume_recovery(), {'quarantined': False})
        self.assertEqual(self.loaded['m3-ultra'], set())
        self.assertEqual(self.loaded['head'], {support.MODEL})
        self.assertEqual(s.quarantined(), {})
        ident, _ = await s.enter_request(MAC_MODEL, wait=False)
        await s.finish_request(ident)

    async def test_a_machine_that_is_not_answering_never_rewrites_why_another_is_locked(self):
        s.DB.set_setting('quarantine.machines', json.dumps({'head': 'resident-model-cleanup'}))
        s.RT.standalone['m3-ultra'] = {'reading': {'online': False}, 'at': time.time(), 'due': time.time() + 3600, 'task': None}
        state = await self.deck.state()
        mac = next(m for m in state['models'] if m['id'] == MAC_MODEL)
        self.assertIn('Mac Studio M3 Ultra is not answering', mac['unavailableReason'])
        self.assertEqual((state['locked'], state['lockReason']), (True, s.recovering('head')))

    async def test_resuming_recovery_frees_every_machine_that_answers(self):
        s.DB.set_setting('quarantine.machines', json.dumps({'m3-ultra': 'unload did not finish', 'head': 'unload did not finish'}))
        self.mac = httpx.ConnectError
        with patch.object(s, 'settle_memory', AsyncMock(return_value=True)):
            with self.assertRaisesRegex(Conflict, '^Recovery is still paused on Mac Studio M3 Ultra: Mac Studio M3 Ultra did not answer'):
                await s.resume_recovery()
        self.assertEqual(list(s.quarantined()), ['m3-ultra'])
        self.assertEqual(self.loaded['head'], set())
        await self.assert_head_serves()

    async def test_one_missed_read_after_an_unload_is_read_again(self):
        missed = []
        def once_after_the_unload(req):
            if req.method == 'GET' and req.url.path == '/running' and not self.loaded['m3-ultra'] and not missed:
                missed.append(1)
                return httpx.ReadTimeout('No reply.')
        self.mac = once_after_the_unload
        operation = await self.control('unload', MAC_MODEL)
        self.assertEqual((operation['status'], missed), ('completed', [1]))
        self.assertEqual(s.quarantined(), {})

    async def test_a_machine_silent_after_an_unload_is_locked_well_before_a_long_deadline(self):
        """A request-driven eviction runs to the request's deadline, hours away; while it waits, no other model loads."""
        from model_deck_server import residency
        self.mac = lambda req: httpx.ConnectError('llama-swap stopped answering.') if req.method == 'GET' else None
        s.RT.requests['owned'] = {'model': MAC_MODEL, 'machine': 'm3-ultra'}
        with patch.object(residency, 'UNLOAD_READ_SECONDS', .5, create=True), self.assertRaisesRegex(Conflict, 'did not answer after its unload'):
            await asyncio.wait_for(self.deck.unload_resident(MAC_MODEL, time.time() + s.REQUEST_SECONDS, 'owned'), 3)
        s.RT.requests.clear()

    async def test_an_unload_its_machine_stops_confirming_is_not_recorded_as_done(self):
        acknowledged = []
        def after_the_unload(req):
            if req.method == 'POST': acknowledged.append(req.url.path)
            elif acknowledged: return httpx.ConnectError('llama-swap stopped answering.')
        self.mac = after_the_unload
        s.RT.requests['owned'] = {'model': MAC_MODEL, 'machine': 'm3-ultra'}
        with self.assertRaisesRegex(Conflict, 'Mac Studio M3 Ultra did not answer after its unload; its models may still be running'):
            await self.deck.unload_resident(MAC_MODEL, time.time() + 1.5, 'owned')
        s.RT.requests.clear()
        acknowledged.clear()
        with patch.object(s, 'LOAD_TIMEOUT', 2):
            operation = await self.control('unload', MAC_MODEL)
        self.assertEqual(operation['status'], 'failed')
        self.assertIn('may still be running', operation['error'])
        self.assertFalse(s.DB.query("SELECT id FROM audit WHERE action='deck.resident-unloaded-by-choice'"))
        self.assertEqual(list(s.quarantined()), ['m3-ultra'])
        await self.assert_head_serves()


class ReserveTests(unittest.TestCase):
    def test_a_catalog_model_may_name_its_own_reserve(self):
        catalog = {'glm': {'memoryReserveGiB': 1.0}}
        self.assertEqual(memory_reserve({'id': 'glm', 'diagnostic': True}, catalog), 1.0)
        self.assertEqual(memory_reserve({'id': 'other'}, catalog), 4.0)
        self.assertEqual(memory_reserve({'id': 'deck-' + 'a' * 16, 'ninferDevice': 0}, catalog), 1.0)

class ExclusiveStandaloneLoadTests(unittest.IsolatedAsyncioTestCase):
    """Without resident models, a load on a standalone machine is judged by that machine's own memory."""
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name).resolve(), machines=[support.HEAD, support.PARTNER, support.MAC])
        self.deck = s.deck_runtime()
        self.mac_free = 200.0
        async def reading(*args, **kwargs): return {'memoryAvailableGiB': self.mac_free, 'memoryTotalGiB': 256.0}
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'begin_load'), patch.object(s, 'end_load'),
                        patch.object(s, 'clear_other_domain', AsyncMock()), patch.object(s, 'unload', AsyncMock(return_value=True)),
                        patch.object(s, 'available_gib', lambda: 1.0), patch.object(s, 'memory_need', lambda model: 20.0),
                        patch.object(s, 'machine_of', lambda model: 'm3-ultra'), patch.object(s, 'LOAD_TIMEOUT', 12),
                        patch.object(s, 'require_model', AsyncMock(return_value={'id': MAC_MODEL, 'nodes': 1, 'memoryGiB': 20, 'machine': 'm3-ultra', 'available': True})),
                        patch.object(self.deck, 'machine_helper', side_effect=reading)]
        for p in self.patches: p.start()
        def upstream(req):
            if req.url.host == '192.0.2.21' and req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': MAC_MODEL}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            raise AssertionError(str(req.url))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def load(self):
        operation = await self.deck.start_control('load', {'model': MAC_MODEL})
        for _ in range(500):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        return operation

    async def test_a_busy_head_does_not_refuse_a_load_the_mac_has_room_for(self):
        operation = await self.load()
        self.assertEqual(operation['status'], 'completed', operation.get('error'))

    async def test_a_busy_head_does_not_hold_a_cold_request_for_the_mac(self):
        ident, _ = await s.enter_request(MAC_MODEL)
        self.assertEqual((s.RT.requests[ident]['cold'], s.RT.requests[ident]['machine']), (True, 'm3-ultra'))
        await s.finish_request(ident)

    async def test_a_full_mac_refuses_with_its_own_numbers(self):
        self.mac_free = 6.0
        operation = await self.load()
        self.assertEqual((operation['status'], operation['error']), ('failed', 'Mac Studio M3 Ultra has 6 GiB free and this profile needs 20 GiB. '
                                                                      'Unload a model there or choose a smaller profile.'))
        self.assertEqual(s.DB.setting('quarantine'), '0')

class UnreadableLayoutTests(unittest.TestCase):
    """A GGUF whose metadata cannot be read is sized against its own machine, never the head Spark's budget."""
    def test_the_fallback_is_the_machines_budget_or_the_profiles_estimate(self):
        with tempfile.TemporaryDirectory() as tmp:
            support.configure(Path(tmp).resolve(), machines=[support.HEAD, support.PARTNER, support.MAC, support.PC], resident=True)
            deck = s.deck_runtime()
            for ident, machine in (('deck-' + 'a' * 16, 'dual-5090'), ('deck-' + 'b' * 16, 'm3-ultra'), ('deck-' + 'c' * 16, 'head')):
                deck.db.put('profiles', ident, {'id': ident, 'name': ident, 'engine': 'llama.cpp', 'machine': machine, 'artifactId': 'gone',
                                                'profile': {'context': 8192, 'nodes': 1, 'memoryGiB': 40}})
            self.assertEqual([deck.resident_requirement('deck-' + c * 16) for c in 'abc'], [40, 240, 112])

