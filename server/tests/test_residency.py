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
from test_hangup import Client
from model_deck_server.deck import Deck
from model_deck_server.residency import MemoryChoice, make_room, memory_reserve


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

    async def test_a_suggestion_counts_with_the_figures_and_not_with_what_is_shown(self):
        """48.04 GiB make room for 48.02, though both show as 48.0 and the shown one is not enough."""
        self.costs.update(a=40.04, c=84.98)
        self.loaded = {'a': 48.04, 'b': 28}
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        plan = ask.exception.memory_choice
        self.assertEqual((plan['suggested'], [m['estimatedGiB'] for m in plan['models']]), (['a'], [48.0, 28]))

    async def test_a_choice_that_leaves_the_partner_short_names_it(self):
        self.worker_external = 30
        with self.assertRaises(MemoryChoice) as ask: await self.load('dual')
        with self.assertRaisesRegex(Conflict, r'^Spark 2 still needs 27\.0 GiB\. Also choose a model that runs there\.$'):
            await self.deck.prepare_resident('dual', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        self.assertEqual(set(self.loaded), {'a', 'b'})

    async def test_a_choice_that_frees_too_little_names_the_machine_and_the_gibibytes(self):
        self.loaded['small'] = 8
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['small']})
        with self.assertRaisesRegex(Conflict, r'^The selected models did not free enough memory \(Spark 1 still needs 17\.0 GiB\)\.'):
            await self.load('c')

    async def test_a_model_unloaded_while_another_ones_counters_are_read_stays_unloaded(self):
        """llama-swap's /upstream starts a model that is not running. The first model's answer takes long enough for a
        person's unload of the second to finish."""
        for model in ('a', 'b'):
            self.deck.db.put('profiles', model, {'id': model, 'engine': 'llama.cpp', 'machine': 'head', 'profile': {'context': 4096}})
        served, asked = s.RT.http._transport.handler, []
        async def upstream(req):
            reply = await served(req)
            if req.url.path.startswith('/upstream/'):
                asked.append(req.url.path.split('/')[2])
                if len(asked) == 1: self.loaded.pop('b' if asked == ['a'] else 'a')
            return reply
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        await self.deck.poll_runtime_metrics()
        self.assertEqual((set(asked), set(self.loaded)), ({asked[0]}, {asked[0]}))

    async def test_a_model_being_unloaded_is_not_asked_for_its_counters(self):
        self.loaded = {'a': 40}
        self.deck.db.put('profiles', 'a', {'id': 'a', 'engine': 'llama.cpp', 'machine': 'head', 'profile': {'context': 4096}})
        s.RT.requests['control'] = {'model': 'a', 'deckControl': True}
        await self.deck.poll_runtime_metrics()
        self.assertFalse([path for _, path in self.calls if path.startswith('/upstream/')])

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
        self.assertEqual([p for method, p in self.calls if 'unload' in p], ['/api/models/unload/b'])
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

    async def test_a_load_right_after_one_that_failed_waits_for_the_memory_it_gives_back(self):
        self.loaded, self.failure = {}, True
        with self.assertRaisesRegex(Conflict, 'could not start'): await self.load('small')
        self.failure, gone, read = False, time.monotonic(), self.deck.resident_memory

        async def late(nodes):
            held = 60 if time.monotonic() - gone < .8 else 0
            return [(free - held, total) for free, total in await read(nodes)]
        with patch.object(self.deck, 'resident_memory', side_effect=late):
            await self.load('c')
        self.assertEqual(set(self.loaded), {'c'})

    async def test_memory_another_process_keeps_after_a_failed_load_is_not_waited_for_long(self):
        self.loaded, self.failure = {}, True
        with patch('model_deck_server.residency.SETTLE_SECONDS', .6):
            with self.assertRaises(Conflict): await self.load('small')
            began = time.monotonic()
            with patch.object(self.deck, 'resident_memory', AsyncMock(return_value=[(50.0, 121)])):
                with self.assertRaisesRegex(Conflict, 'Other processes are using the memory'): await self.load('c')
        self.assertLess(time.monotonic() - began, 3)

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
        self.assertFalse(any('unload' in path for _, path in self.calls))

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


class MeasuredLoadTests(unittest.IsolatedAsyncioTestCase):
    """A load lasts until the model answers. Its runtime's check may pass long before that."""
    asyncTearDown = ResidencyTests.asyncTearDown
    load = ResidencyTests.load
    settled = ResidencyTests.settled

    async def asyncSetUp(self):
        await ResidencyTests.asyncSetUp(self)
        for p in self.patches[1:3]: p.stop()  # The clock of a load, which the other tests leave out.
        self.asked, self.answers = [], lambda seconds: httpx.Response(200, json={'choices': [{'message': {'content': 'Hello'}}]})
        old = s.RT.http
        started = time.monotonic()

        async def upstream(req):
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            if req.url.path == '/api/models/unload':
                self.loaded.clear()
                return httpx.Response(200, text='OK')
            if req.url.path != '/v1/chat/completions': return await old._transport.handler(req)
            self.asked.append(json.loads(req.content))
            return self.answers(time.monotonic() - started)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        await old.aclose()

    def recorded(self):
        return [(r['model'], r['seconds'], r['answered']) for r in s.DB.query('SELECT model, seconds, answered FROM load_times')]

    async def test_a_load_ends_with_the_first_answer_and_not_with_the_check(self):
        ready = httpx.Response(200, json={'choices': []})
        self.answers = lambda seconds: ready if seconds > 1.6 else httpx.Response(503, json={'error': 'Loading model'})
        await self.load('small')
        self.assertEqual(self.recorded(), [('small', 2, 1)])
        self.assertEqual((self.asked[-1]['model'], self.asked[-1]['max_tokens'], self.asked[-1]['stream']), ('small', 1, False))
        self.assertGreater(len(self.asked), 1)
        self.assertIsNone(s.RT.load)

    async def test_a_model_that_ends_while_it_reads_its_weights_was_not_loaded(self):
        for status in (502, 507):
            with self.subTest(status):
                self.answers = lambda seconds, status=status: httpx.Response(status, text='the process is gone')
                with self.assertRaisesRegex(Conflict, 'stopped before its first answer'): await self.load('small')
                self.assertEqual(set(self.loaded), {'a', 'b'})
                self.assertEqual((self.recorded(), s.RT.load, s.DB.setting('deck.residency-pending')), ([], None, ''))

    async def test_a_model_that_is_gone_after_a_refusal_was_not_loaded(self):
        def answers(seconds):
            self.loaded.pop('small')
            return httpx.Response(500, text='unable to start process: upstream command exited prematurely')
        self.answers = answers
        with self.assertRaisesRegex(Conflict, 'stopped before its first answer'): await self.load('small')
        self.assertEqual((set(self.loaded), self.recorded()), ({'a', 'b'}, []))

    def mute(self):
        """A runtime that passes its check, takes the question and never answers it."""
        served = s.RT.http._transport.handler
        self.waiting = asyncio.Event()

        async def upstream(req):
            if req.url.path == '/v1/chat/completions':
                self.waiting.set()
                await asyncio.sleep(3600)
            return await served(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def test_a_model_that_never_answers_does_not_load_for_ever(self):
        """The load's own limit is twenty minutes, and nothing else can be loaded or unloaded until it ends."""
        with patch('model_deck_server.residency.FIRST_ANSWER_SECONDS', 1.5), patch.object(s, 'memory_need', lambda m: 1):
            for busy in (True, False):
                with self.subTest(busy=busy):
                    self.answers = lambda seconds: httpx.Response(503, json={'error': 'Loading model'})
                    if not busy: self.mute()
                    began = time.monotonic()
                    with self.assertRaisesRegex(Conflict, 'said it was ready but did not answer in time, so it was unloaded'): await self.load('small')
                    self.assertLess(time.monotonic() - began, 4)
                    self.assertEqual((set(self.loaded), self.recorded(), s.RT.load), ({'a', 'b'}, [], None))

    async def test_a_large_model_has_a_second_per_gibibyte_for_its_first_answer(self):
        """oMLX reads the weights only for the first request."""
        self.answers = lambda seconds: httpx.Response(200 if seconds > 2 else 503, json={'choices': []})
        with patch('model_deck_server.residency.FIRST_ANSWER_SECONDS', .5), patch.object(s, 'memory_need', lambda m: 5):
            await self.load('small')
        self.assertEqual((self.recorded()[0][2], set(self.loaded)), (1, {'a', 'b', 'small'}))

    async def test_a_person_who_unloads_a_model_ends_the_wait_for_its_first_answer(self):
        for asked in ('small', ''):
            with self.subTest(asked):
                self.mute()
                s.RT.requests.clear()
                with patch.object(s, 'settle_memory', AsyncMock(return_value=True)):
                    load = await self.deck.start_control('load', {'model': 'small'})
                    await self.waiting.wait()
                    with self.assertRaisesRegex(Conflict, 'already running'): await self.deck.start_control('unload', {'model': 'a'})
                    began = time.monotonic()
                    unload = await self.deck.start_control('unload', {'model': asked})
                    await self.settled(unload)
                self.assertLess(time.monotonic() - began, 3)
                self.assertEqual((load['status'], load['error']), ('failed', 'This model was unloaded before its first answer.'))
                self.assertEqual((unload['status'], unload['error']), ('completed', None))
                self.assertEqual((set(self.loaded), self.recorded(), s.RT.load, s.RT.requests), ({'a', 'b'} if asked else set(), [], None, {}))
                self.assertEqual((s.DB.setting('deck.residency-pending'), s.DB.setting('deck.control-pending')), ('', ''))
                self.loaded = {'a': 40, 'b': 28}

    async def test_whoever_waits_for_a_model_that_is_unloaded_before_its_first_answer_is_told(self):
        """The next one in line loaded it again, and the person was told that another operation runs."""
        for asked in ('small', ''):
            with self.subTest(asked):
                self.mute()
                s.RT.requests.clear()
                with patch.object(s, 'settle_memory', AsyncMock(return_value=True)):
                    ended = [asyncio.create_task(self.app('small', .1))]
                    await self.waiting.wait()
                    ended += [asyncio.create_task(s.enter_request('small')) for _ in range(2)]
                    while sum('queuedAt' in v for v in s.RT.requests.values()) < 2: await asyncio.sleep(.02)
                    unload = await self.deck.start_control('unload', {'model': asked})
                    await self.settled(unload)
                self.assertEqual((unload['status'], unload['error']), ('completed', None))
                self.assertEqual([str(e) for e in await asyncio.wait_for(asyncio.gather(*ended, return_exceptions=True), 5)],
                                 ['This model was unloaded before its first answer.'] * 3)
                self.assertEqual((set(self.loaded), s.RT.requests), ({'a', 'b'} if asked else set(), {}))
                self.loaded = {'a': 40, 'b': 28}

    async def test_a_loaded_model_answers_while_requests_wait_for_the_one_being_loaded(self):
        """They stood in the queue before everyone else's, for as long as that model owed its first answer."""
        self.mute()
        s.RT.requests.clear()
        tasks = [asyncio.create_task(self.app('small', .1))]
        await self.waiting.wait()
        tasks.append(asyncio.create_task(self.app('small', .1)))
        while not any(v.get('queued') for v in s.RT.requests.values()): await asyncio.sleep(.02)
        ident, _ = await s.enter_request('a', wait=False)
        await s.finish_request(ident)
        # One that waits for a third model goes first, as ever.
        tasks.append(asyncio.create_task(s.enter_request('c')))
        while not any(v['model'] == 'c' for v in s.RT.requests.values()): await asyncio.sleep(.02)
        with self.assertRaisesRegex(Conflict, 'A model load or control operation is running'): await s.enter_request('a', wait=False)
        for task in reversed(tasks): task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(s.RT.requests, {})

    async def test_a_loaded_model_answers_while_a_load_somebody_pressed_owes_its_first_answer(self):
        """Its requests waited until then, up to five minutes, and a chat on the site was refused."""
        self.mute()
        s.RT.requests.clear()
        starting, passed, served = asyncio.Event(), asyncio.Event(), s.RT.http._transport.handler

        async def upstream(req):
            if req.url.path.startswith('/upstream/'):
                starting.set()
                await passed.wait()
            return await served(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        load = await self.deck.start_control('load', {'model': 'small'})
        await starting.wait()
        with self.assertRaisesRegex(Conflict, 'A model load or control operation is running'): await s.enter_request('a', wait=False)
        passed.set()
        await self.waiting.wait()
        second = asyncio.create_task(s.enter_request('small'))
        while not any(v.get('queued') for v in s.RT.requests.values()): await asyncio.sleep(.02)
        ident, _ = await s.enter_request('a', wait=False)
        await s.finish_request(ident)
        self.assertFalse(second.done())
        await self.settled(await self.deck.start_control('unload', {'model': 'small'}))
        with self.assertRaisesRegex(Conflict, 'unloaded before its first answer'): await asyncio.wait_for(second, 5)
        self.assertEqual((load['status'], s.RT.requests), ('failed', {}))

    async def test_a_model_unloaded_before_its_first_answer_is_reported_as_unloaded_while_another_one_answers(self):
        """It was gone, and the person was told that it can't be unloaded because the other model is answering a request."""
        for pressed in (True, False):
            with self.subTest(pressed=pressed):
                self.mute()
                s.RT.requests.clear()
                load = asyncio.create_task(self.deck.start_control('load', {'model': 'small'}) if pressed else self.app('small', .1))
                await self.waiting.wait()
                neighbour, _ = await s.enter_request('a', wait=False)
                unload = await self.deck.start_control('unload', {'model': 'small'})
                self.assertEqual((unload['status'], unload['error'], unload['model']), ('completed', None, 'small'))
                self.assertEqual((set(self.loaded), set(s.RT.requests)), ({'a', 'b'}, {neighbour}))
                self.assertEqual((self.deck.operations[unload['id']], self.deck.db.get('operations', 'unload:small')), (unload, unload))
                # The others are still loaded, so everything can't be unloaded yet.
                with self.assertRaisesRegex(Conflict, 'a is answering a request'): await self.deck.start_control('unload', {'model': ''})
                await asyncio.gather(load, return_exceptions=True)
        self.mute()
        s.RT.requests.clear()
        await self.deck.start_control('load', {'model': 'small'})
        await self.waiting.wait()
        with patch.object(self.deck, 'stop', AsyncMock(side_effect=RuntimeError('still running'))):
            with self.assertRaisesRegex(Conflict, 'is recovering'): await self.deck.start_control('unload', {'model': 'small'})

    async def test_a_cancelled_request_ends_the_wait_for_the_first_answer_and_unloads_the_model(self):
        """Nobody has read yet what it takes. Left loaded, its weights could arrive beside those of the next model."""
        self.mute()
        task = asyncio.create_task(self.load('small'))
        await self.waiting.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await asyncio.wait_for(task, 3)
        self.assertEqual((set(self.loaded), self.recorded(), s.RT.load), ({'a', 'b'}, [], None))

    async def test_a_request_gets_its_answer_when_the_one_that_loads_its_model_goes_away(self):
        """It was let in while the model was still being unloaded, and refused: another model is starting or stopping."""
        for stage in ('starting', 'answering'):
            with self.subTest(stage):
                states, started, there, gone = {'a': 'ready', 'b': 'ready'}, [], asyncio.Event(), asyncio.Event()

                async def upstream(req):
                    path, model = req.url.path, 'small'
                    if path == '/running': return httpx.Response(200, json={'running': [{'model': m, 'state': state} for m, state in states.items()]})
                    if path == '/api/ps': return httpx.Response(200, json={'models': []})
                    if path == '/api/models/unload/small':
                        states[model] = 'stopping'
                        await asyncio.sleep(.5)
                        states.pop(model)
                        return httpx.Response(200, text='OK')
                    if path == '/upstream/small/v1/models':
                        states[model] = 'starting'
                        started.append(model)
                        if stage == 'starting' and len(started) == 1:
                            there.set()
                            await gone.wait()
                        states[model] = 'ready'
                        return httpx.Response(200, json={'data': [{'id': model}]})
                    if json.loads(req.content)['stream']:
                        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
                                              headers={'content-type': 'text/event-stream'})
                    if stage == 'answering' and not there.is_set():
                        there.set()
                        await gone.wait()
                    return httpx.Response(200, json={'choices': []})
                s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
                s.RT.requests.clear()
                first, second = (Client({'model': 'small', 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]}) for _ in range(2))
                calls = [first.start()]
                await there.wait()
                calls.append(second.start())
                while not any(v.get('queued') for v in s.RT.requests.values()): await asyncio.sleep(.02)
                first.hangup.set()
                while states['small'] != 'stopping': await asyncio.sleep(.01)
                ident, _ = await s.enter_request('a', wait=False)  # A loaded model waits for none of this.
                await s.finish_request(ident)
                await asyncio.wait_for(asyncio.gather(*calls), 8)
                self.assertIn(b'Hello', b''.join(m.get('body', b'') for m in second.messages))
                self.assertEqual((len(started), states['small'], s.RT.requests), (2, 'ready', {}))

    async def app(self, model, seconds):
        """A request as the gateway runs one, on a runtime with one place."""
        ident, deadline = await s.enter_request(model)
        try:
            await self.deck.ensure_resident(model, deadline, ident)
            self.taken += 1
            await asyncio.sleep(seconds)
            self.assertIn(model, self.loaded, 'unloaded in the middle of an answer')
            self.taken -= 1
        finally: await s.finish_request(ident)

    async def test_nobody_is_let_in_before_the_load_is_over(self):
        """The second request got the runtime's only place, the load's question met 503 until its limit, and the model
        was unloaded in the middle of the second request's answer."""
        self.taken = 0
        self.answers = lambda seconds: httpx.Response(503 if seconds < 1.2 or self.taken else 200, json={'choices': []})
        s.RT.requests.clear()
        with patch.object(s, 'LOAD_TIMEOUT', 3), patch('model_deck_server.residency.FIRST_ANSWER_SECONDS', 3, create=True), patch.object(s, 'memory_need', lambda m: 1):
            first = asyncio.create_task(self.app('small', .1))
            await asyncio.sleep(.5)
            self.assertIn('small', self.loaded)
            await asyncio.gather(first, self.app('small', 5))
        self.assertEqual([row[0] for row in self.recorded()], ['small'])

    async def test_a_request_whose_model_is_loaded_holds_up_nobody(self):
        """Also one that waits for its whole answer: later loads and the model's other requests need not wait for it."""
        self.taken = 0
        s.RT.requests.clear()
        first = asyncio.create_task(self.app('small', 1.5))
        while not self.taken and not first.done(): await asyncio.sleep(.02)
        ident, _ = await asyncio.wait_for(s.enter_request('small', wait=False), 1)
        self.assertFalse([v for v in s.RT.requests.values() if v['cold']])
        await s.finish_request(ident)
        await first

    async def test_a_model_that_cannot_chat_is_loaded_and_its_refusal_ends_the_load(self):
        """One for embeddings or pictures refuses the question, each runtime in its own way. A 500 may be anything."""
        for status in (400, 404, 422, 500, 501):
            with self.subTest(status):
                self.loaded.pop('small', None)
                s.DB.execute('DELETE FROM load_times')
                self.answers = lambda seconds, status=status: httpx.Response(status, json={'error': 'This model does not support chat.'})
                await self.load('small')
                self.assertEqual(set(self.loaded), {'a', 'b', 'small'})
                self.assertEqual(self.recorded(), [('small', 1, int(status != 500))])

    async def test_what_a_model_leaves_free_is_read_after_its_weights_are_in(self):
        def answers(seconds):
            self.costs['small'], self.loaded['small'] = 80, 80  # The weights arrive with the first request.
            return httpx.Response(200, json={'choices': []})
        self.answers = answers
        with self.assertRaisesRegex(Conflict, 'left too little free memory'): await self.load('small')
        self.assertEqual(set(self.loaded), {'a', 'b'})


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
        self.states = {}  # A model that is not ready, by what llama-swap says of it.
        self.mac = None  # How the Mac's llama-swap fails: an exception class for every request, or a function of the request.

        def upstream(req):
            machine = 'm3-ultra' if req.url.host == '192.0.2.21' else 'head'
            if machine == 'm3-ultra' and self.mac:
                failure = self.mac(req) if not isinstance(self.mac, type) else self.mac('The Mac does not answer.')
                if failure: raise failure
            path = req.url.path
            if path == '/running':
                return httpx.Response(200, json={'running': [{'model': m, 'state': self.states.get(m, 'ready')} for m in self.loaded[machine]]})
            if path == '/v1/models':
                return httpx.Response(200, json={'data': [{'id': m} for m in self.loaded[machine]]})
            if path == '/api/models/unload':
                self.loaded[machine].clear()
                return httpx.Response(200)
            if path.startswith('/api/models/unload/'):
                model = path.rsplit('/', 1)[1]
                if self.states.get(model) == 'unknown': return httpx.Response(404, json={'error': 'model not found'})
                self.loaded[machine].discard(model)
                return httpx.Response(200)
            if path.startswith('/upstream/'):
                model = path.split('/')[2]
                self.loaded[machine].add(model)
                return httpx.Response(200, json={'data': [{'id': model}]})
            if path == '/v1/chat/completions':
                return httpx.Response(200, json={'choices': []})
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
            await support.read_fleet()
            ident, _ = await s.enter_request(MAC_MODEL, wait=False)
            self.assertTrue(s.RT.requests[ident]['cold'])
            await s.finish_request(ident)

    async def test_whoever_waits_for_a_macs_model_is_not_let_in_as_if_it_were_loaded_once_it_is_gone(self):
        """The Mac's list still named the model that the first request had given up. The next one was let in beside a busy
        neighbour, found it gone, and was refused."""
        other, asked, served = 'deck-' + 'e' * 16, asyncio.Event(), s.RT.http._transport.handler
        self.deck.db.put('profiles', other, {'id': other, 'name': 'Other', 'engine': 'mlx', 'machine': 'm3-ultra',
                                             'profile': {'context': 4096, 'nodes': 1, 'memoryGiB': 20}})

        async def upstream(req):
            if req.url.path == '/v1/chat/completions':
                asked.set()
                await asyncio.sleep(3600)
            return served(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        reading = {'memoryAvailableGiB': 200, 'memoryTotalGiB': 256}
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value=reading)):
            first, deadline = await s.enter_request(other)
            load = asyncio.create_task(self.deck.ensure_resident(other, deadline, first))
            await asked.wait()
            await support.read_fleet()
            second = asyncio.create_task(s.enter_request(other))
            while not any(v.get('queued') for v in s.RT.requests.values()): await asyncio.sleep(.01)
            neighbour, _ = await s.enter_request(MAC_MODEL)
            load.cancel()
            await asyncio.gather(load, return_exceptions=True)
            await s.finish_request(first)
            await asyncio.sleep(.1)
            self.assertFalse(second.done())
            await s.finish_request(neighbour)
            ident, _ = await asyncio.wait_for(second, 5)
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

    async def test_a_crash_in_the_middle_of_a_load_or_unload_costs_only_that_model(self):
        """What else runs there served before the operation and is no part of it; nobody agreed to lose it."""
        other = 'deck-' + 'e' * 16
        transport, client = s.RT.http._transport, httpx.AsyncClient
        for machine, serving in (('m3-ultra', MAC_MODEL), ('head', support.MODEL)):
            self.deck.db.put('profiles', other, {'id': other, 'name': 'Other', 'engine': 'llama.cpp', 'machine': machine,
                                                 'profile': {'context': 4096, 'nodes': 1, 'memoryGiB': 20}})
            for kind, state in (('load', 'starting'), ('unload', 'ready'), ('unload', 'stopping'), ('load', 'unknown')):
                with self.subTest(machine=machine, kind=kind, state=state):
                    self.loaded = {'head': {support.MODEL}, 'm3-ultra': {MAC_MODEL}}
                    if state != 'unknown': self.loaded[machine] = {serving, other}
                    self.states = {other: state}
                    s.DB.set_setting('booted', '1')
                    s.DB.set_setting('deck.control-pending', json.dumps({'id': 'a' * 24, 'kind': kind, 'model': other, 'machine': machine}))
                    s.DB.set_setting('deck.residency-pending', other)
                    with (patch.object(s.httpx, 'AsyncClient', lambda **kw: client(transport=transport)), patch.object(s, 'tick', AsyncMock()),
                          patch.object(s, 'settle_memory', AsyncMock(return_value=True)), patch.object(s, 'BOOT_UNLOAD_DELAY', .01)):
                        async with s.lifespan(s.app): pass
                    self.assertEqual(self.loaded, {'head': {support.MODEL}, 'm3-ultra': {MAC_MODEL}})
                    self.assertEqual((s.quarantined(), s.DB.setting('quarantine', '0'), s.DB.setting('deck.residency-pending')), ({}, '0', ''))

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


THIRD, FOURTH = ({**support.PARTNER, 'id': f'spark-{n}', 'name': f'DGX Spark {n}', 'label': f'Spark {n}', 'ssh': f'owner@spark-{n}.invalid'} for n in (3, 4))


class FourSparkTests(unittest.IsolatedAsyncioTestCase):
    """Loads on a fleet of four Sparks, from the click to the runtime, with only llama-swap and the memory readings faked.

    Each model: the Sparks it runs on, the GiB it asks for on each of them, and the GiB it really holds there."""
    MODELS = {'glm': (4, 105, 103), 'pair': (2, 60, 58), 'other-pair': (2, 40, 40), 'one': (1, 30, 28), 'two': (1, 40, 40), 'three': (1, 45, 44), 'five': (5, 90, 90),
              'four': (4, 60, 58), 'other-four': (4, 75, 75)}

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # The registry lists the partner of the pair last: a model across two Sparks still takes the head and it.
        support.configure(Path(self.tmp.name).resolve(), machines=[support.HEAD, THIRD, FOURTH, support.PARTNER], resident=True)
        self.deck = s.deck_runtime()
        self.ids = {name: 'deck-' + str(index) * 16 for index, name in enumerate(self.MODELS)}
        self.names = {ident: name for name, ident in self.ids.items()}
        for name, (nodes, need, _) in self.MODELS.items():
            self.deck.db.put('profiles', self.ids[name], {'id': self.ids[name], 'name': name.capitalize(), 'engine': 'llama.cpp', 'machine': 'head', 'artifactId': None,
                                                          'profile': {'context': 8192, 'nodes': nodes, 'memoryGiB': need, 'format': 'GGUF'}})
        self.loaded, self.lingering, self.silent, self.posts, self.reads = [], [], set(), [], []
        self.starting = set()

        def upstream(req):
            path = req.url.path
            if path == '/v1/models' and req.method == 'GET':
                return httpx.Response(200, json={'data': [{'id': i, 'name': n} for n, i in self.ids.items()]})
            if path == '/running':
                return httpx.Response(200, json={'running': [{'model': self.ids[n], 'state': 'starting' if n in self.starting else 'ready'} for n in self.loaded]})
            if path == '/api/models/unload':
                self.loaded.clear()
                return httpx.Response(200)
            if path.startswith('/api/models/unload/'):
                name = self.names[path.rsplit('/', 1)[1]]
                self.posts.append(name)
                self.loaded.remove(name)
                return httpx.Response(200)
            if path.startswith('/upstream/'):
                self.loaded.append(self.names[path.split('/')[2]])
                return httpx.Response(200, json={'data': [{}]})
            if path == '/api/ps':
                return httpx.Response(200, json={'models': []})
            if path == '/v1/chat/completions':
                return httpx.Response(200, json={'choices': []})
            raise AssertionError((req.method, path))

        async def command(*args, **kwargs):
            spark = next(m for m in s.FLEET.partners if m['ssh'] in args)
            self.reads.append(spark['id'])
            if spark['id'] in self.silent: raise Conflict('The machine operation failed. Check the runtime and retry.')
            return json.dumps([self.free(s.FLEET.sparks.index(spark)), 121.7])
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(self.deck, 'command', side_effect=command), patch.object(s, 'telemetry', AsyncMock(return_value=[])),
                        patch.object(s, 'model_memory', lambda kind: (self.free(0), 121.7)), patch('model_deck_server.residency.SETTLE_SECONDS', 1),
                        patch('model_deck_server.residency.SPARKS_SETTLE_SECONDS', 3)]
        for p in self.patches: p.start()
        s.RT.deck = self.deck
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def free(self, index):
        """What a Spark has free: a model holds its share on the first Sparks it says it runs on."""
        held = sum(self.MODELS[n][2] for n in self.loaded + self.lingering if self.MODELS[n][0] > index)
        return 117.0 - held

    async def ask(self, model, choice=None):
        """The owner's Load, as the site and Ownlight send it: the finished operation, or the question's figures."""
        try:
            operation = await self.deck.start_control('load', {'model': self.ids[model], **({'unloadChoice': choice} if choice else {})})
        except MemoryChoice as question:
            return question.memory_choice
        for _ in range(400):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        return operation

    def picks(self, plan):
        return [self.names[i] for i in plan['suggested']]

    async def test_a_model_across_four_sparks_makes_room_for_one_across_two(self):
        self.loaded = ['glm']
        plan = await self.ask('pair')
        self.assertEqual([(m['name'], m['availableGiB'], m['neededGiB']) for m in plan['machines']], [('Spark 1', 14.0, 46.0), ('Spark 2', 14.0, 46.0)])
        self.assertEqual(plan['models'], [{'id': self.ids['glm'], 'name': 'glm', 'nodes': 4, 'machine': 'head',
                                           'machines': ['Spark 1', 'Spark 2', 'Spark 3', 'Spark 4'], 'active': 0, 'estimatedGiB': 105.0}])
        self.assertEqual((plan['requiredGiB'], self.picks(plan), self.posts), (60.0, ['glm'], []))
        operation = await self.ask('pair', {'token': plan['token'], 'models': plan['suggested']})
        self.assertEqual((operation['status'], operation['error']), ('completed', None))
        self.assertEqual((self.loaded, self.posts), (['pair'], ['glm']))
        self.assertEqual((s.quarantined(), s.RT.requests), ({}, {}))

    async def test_a_model_across_four_sparks_is_refused_until_every_spark_has_room(self):
        self.loaded = ['pair', 'one']
        plan = await self.ask('glm')
        self.assertEqual([(m['name'], m['neededGiB']) for m in plan['machines']], [('Spark 1', 74.0), ('Spark 2', 46.0), ('Spark 3', 0), ('Spark 4', 0)])
        self.assertEqual({m['name']: m['machines'] for m in plan['models']}, {'pair': ['Spark 1', 'Spark 2'], 'one': ['Spark 1']})
        self.assertEqual(self.picks(plan), ['pair', 'one'])
        with self.assertRaisesRegex(Conflict, r'^Spark 2 still needs 46\.0 GiB\. Also choose a model that runs there\.$'):
            await self.ask('glm', {'token': plan['token'], 'models': [self.ids['one']]})
        self.assertEqual((self.loaded, self.posts), (['pair', 'one'], []))
        plan = await self.ask('glm')
        self.assertEqual((await self.ask('glm', {'token': plan['token'], 'models': plan['suggested']}))['status'], 'completed')
        self.assertEqual(self.loaded, ['glm'])

    async def test_a_small_model_loads_beside_a_pair_without_asking(self):
        self.loaded = ['pair']
        self.assertEqual((await self.ask('one'))['status'], 'completed')
        self.assertEqual((self.loaded, self.reads), (['pair', 'one'], []))  # A one-Spark model never asks the other Sparks.

    async def test_the_suggestion_is_the_fewest_models_that_make_room(self):
        """Of three small models two have to go for a pair, and the choice that frees the least is offered."""
        self.loaded = ['one', 'two', 'three']  # 5 GiB free on Spark 1.
        plan = await self.ask('pair')
        self.assertEqual({m['name'] for m in plan['models']}, {'one', 'two', 'three'})
        self.assertEqual(self.picks(plan), ['one', 'two'])
        self.assertEqual((await self.ask('pair', {'token': plan['token'], 'models': plan['suggested']}))['status'], 'completed')
        self.assertEqual((self.loaded, self.posts), (['three', 'pair'], ['one', 'two']))

    async def test_a_chosen_model_is_not_unloaded_for_a_spark_it_does_not_run_on(self):
        self.loaded = ['pair', 'one']
        free = self.free
        with patch.dict(self.MODELS, one=(1, 30, 5)), patch.object(self, 'free', lambda index: free(index) - 30 * (index == 1)):
            plan = await self.ask('glm')
            operation = await self.ask('glm', {'token': plan['token'], 'models': [self.ids['pair'], self.ids['one']]})
        self.assertEqual(operation['error'], 'The selected models did not free enough memory (Spark 2 still needs 18.0 GiB). '
                                             'Retry to choose additional models; no other model was unloaded.')
        self.assertEqual((self.loaded, self.posts), (['one'], ['pair']))

    async def test_memory_other_sparks_give_back_late_is_waited_for(self):
        """The launcher stops its workers over SSH, so their memory returns after llama-swap calls the model gone."""
        self.loaded, self.lingering = ['glm'], []
        plan = await self.ask('pair')
        free = self.free
        gone = []

        def late(index):
            if 'glm' in self.loaded or index == 0: return free(index)
            gone.append(time.monotonic())
            return 14.0 if gone[-1] - gone[0] < 1.5 else free(index)
        with patch.object(self, 'free', late):
            operation = await self.ask('pair', {'token': plan['token'], 'models': plan['suggested']})
        self.assertEqual((operation['status'], operation['error'], self.loaded), ('completed', None, ['pair']))

    async def test_a_load_right_after_an_unload_waits_for_the_memory_it_gives_back(self):
        """llama-swap calls the model gone while the other Sparks still free theirs. Until they have, the next load was told
        that other programs use the memory, or asked for another model's."""
        for then, beside in (('glm', []), ('other-pair', ['one'])):
            with self.subTest(then):
                self.loaded, self.lingering = ['pair', *beside], []
                operation = await self.deck.start_control('unload', {'model': self.ids['pair']})
                self.lingering = ['pair']
                while operation['status'] == 'running': await asyncio.sleep(.01)
                asyncio.get_running_loop().call_later(.8, self.lingering.clear)
                self.assertEqual((operation['status'], self.loaded), ('completed', beside))
                operation = await self.ask(then)
                self.assertEqual((operation.get('status'), operation.get('error'), self.loaded), ('completed', None, [*beside, then]))

    async def unload_and_lag(self, model, back):
        """Unload a model whose memory returns back[i] seconds later on Spark i, after llama-swap calls it gone."""
        s.RT.machines = [{'id': m['id'], 'memoryAvailableGiB': self.free(i)} for i, m in enumerate(s.FLEET.sparks)]
        settle = patch('model_deck_server.residency.SPARKS_SETTLE_SECONDS', 30)
        settle.start()
        self.addCleanup(settle.stop)
        operation = await self.deck.start_control('unload', {'model': self.ids[model]})
        while operation['status'] == 'running': await asyncio.sleep(.01)
        self.assertEqual(operation['status'], 'completed')
        free, gone, holds = self.free, time.monotonic(), self.MODELS[model][2]
        late = patch.object(self, 'free', lambda i: free(i) - holds * (time.monotonic() - gone < back[i]))
        late.start()
        self.addCleanup(late.stop)

    async def test_memory_that_one_spark_gives_back_last_is_waited_for(self):
        """The wait ended a settling time after the first of them, or after the click when none had begun."""
        for back in ((0, .4, 2.5, 2.5), (2.5, 2.5, 2.5, 2.5)):
            with self.subTest(back):
                self.loaded = ['four', 'one']
                await self.unload_and_lag('four', back)
                operation = await self.ask('other-four')
                self.assertEqual((operation.get('status'), self.loaded), ('completed', ['one', 'other-four']))

    async def test_what_must_go_is_asked_soon_when_the_memory_is_back_already(self):
        self.loaded = ['four', 'one']
        await self.unload_and_lag('four', (0, 0, 0, 0))
        began = time.monotonic()
        plan = await self.ask('glm')
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual((self.picks(plan), self.loaded), (['one'], ['one']))

    async def test_a_load_is_answered_before_ownlight_stops_waiting(self):
        self.loaded = ['four', 'one']
        await self.unload_and_lag('four', (99, 99, 99, 99))
        began = time.monotonic()
        with patch('model_deck_server.residency.RECLAIM_SECONDS', .6, create=True): plan = await self.ask('glm')
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn('token', plan)

    async def test_a_load_right_after_a_restart_waits_for_the_memory_of_the_one_it_cut_off(self):
        self.loaded, self.starting, self.lingering = ['pair', 'two'], {'two'}, ['two']
        s.DB.set_setting('deck.residency-pending', self.ids['two'])
        self.assertIsNone(await s.recover_cut_off(*s.cut_off_operation()))
        self.assertEqual((self.loaded, self.posts), (['pair'], ['two']))
        s.DB.set_setting('deck.residency-pending', '')
        asyncio.get_running_loop().call_later(.6, self.lingering.clear)
        operation = await self.ask('three')
        self.assertEqual((operation.get('status'), operation.get('error'), self.loaded), ('completed', None, ['pair', 'three']))

    async def test_a_load_right_after_everything_was_unloaded_waits_for_the_other_sparks(self):
        self.loaded = ['pair']
        free, held = self.free, [58]
        with patch.object(self, 'free', lambda index: free(index) - sum(held) * (index == 1 and not self.loaded)):
            operation = await self.deck.start_control('unload', {'model': ''})
            while operation['status'] == 'running': await asyncio.sleep(.01)
            asyncio.get_running_loop().call_later(.8, held.clear)
            self.assertEqual((operation['status'], operation['error'], self.loaded), ('completed', None, []))
            operation = await self.ask('glm')
        self.assertEqual((operation.get('status'), operation.get('error'), self.loaded), ('completed', None, ['glm']))

    async def test_one_dropped_reading_after_an_unload_does_not_fail_the_load(self):
        self.loaded = ['glm']
        plan = await self.ask('pair')
        read, missed = self.deck.command.side_effect, []

        async def once(*args, **kwargs):
            if 'glm' not in self.loaded and not missed:
                missed.append(1)
                raise TimeoutError()
            return await read(*args, **kwargs)
        with patch.object(self.deck, 'command', side_effect=once):
            operation = await self.ask('pair', {'token': plan['token'], 'models': plan['suggested']})
        self.assertEqual((operation['status'], operation['error'], missed), ('completed', None, [1]))

    async def test_silent_sparks_are_named_and_nothing_is_unloaded(self):
        self.loaded, self.silent = ['pair'], {'spark-3'}
        with self.assertRaisesRegex(Conflict, '^Spark 3 did not answer, so its free memory is unknown. Check that it is on and connected, then try again.$'):
            await self.ask('glm')
        self.silent = {'spark-3', 'worker'}
        with self.assertRaisesRegex(Conflict, '^Spark 2 and Spark 3 did not answer, so their free memory is unknown'): await self.ask('glm')
        self.assertEqual((self.loaded, self.posts, s.RT.requests), (['pair'], [], {}))
        self.assertEqual((await self.ask('one'))['status'], 'completed')  # Spark 1 answers for itself.

    async def test_every_spark_is_read_at_the_same_time(self):
        inside, most = [0], [0]

        async def slow(*args, **kwargs):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            await asyncio.sleep(.05)
            inside[0] -= 1
            return '[100.0, 121.7]'
        with patch.object(self.deck, 'command', side_effect=slow):
            self.assertEqual(await self.deck.resident_memory(4), [(117.0, 121.7)] + [(100.0, 121.7)] * 3)
        self.assertEqual(most, [3])

    async def test_a_model_across_more_sparks_than_there_are_is_refused_in_words(self):
        reason = ('^This model runs across 5 DGX Sparks, and Model Deck knows 4. Add the others to the machine registry, or choose another model.$')
        listed = next(m for m in await s.catalog() if m['id'] == self.ids['five'])
        self.assertEqual((listed['nodes'], listed['available']), (5, False))
        self.assertRegex(listed['unavailableReason'], reason)
        with self.assertRaisesRegex(Conflict, reason): await self.ask('five')
        with self.assertRaisesRegex(Conflict, reason): await s.enter_request(self.ids['five'])
        with self.assertRaisesRegex(Conflict, reason): await self.deck.resident_memory(5)
        self.assertEqual((self.posts, self.loaded), ([], []))

    async def test_a_model_that_answers_is_asked_about_but_never_unloaded(self):
        self.loaded = ['glm']
        ident, _ = await s.enter_request(self.ids['glm'])
        plan = await self.ask('pair')
        self.assertEqual([(m['name'], m['active']) for m in plan['models']], [('glm', 1)])
        self.assertEqual(self.picks(plan), ['glm'])
        choice = {'token': plan['token'], 'models': plan['suggested']}
        with self.assertRaisesRegex(Conflict, '^Glm is answering a request on the DGX Spark cluster, and no model there can be loaded, unloaded or changed '
                                              'until it finishes. Wait for it or stop it, then try again.$'):
            await self.ask('pair', choice)
        second, _ = await s.enter_request(self.ids['glm'])
        with self.assertRaisesRegex(Conflict, '^Glm is answering 2 requests on the DGX Spark cluster, .* until they finish. Wait for them or stop them, then try again.$'):
            await self.deck.start_control('unload', {'model': self.ids['glm']})
        self.assertEqual((self.loaded, self.posts), (['glm'], []))
        for request in (ident, second): await s.finish_request(request)
        self.assertEqual((await self.ask('pair', choice))['status'], 'completed')  # The answer to the question still stands.
        self.assertEqual(self.loaded, ['pair'])

    async def test_an_idle_model_goes_before_one_that_answers(self):
        self.loaded = ['two', 'three', 'one']
        ident, _ = await s.enter_request(self.ids['two'])
        self.assertEqual(self.picks(await self.ask('other-pair')), ['three'])  # Less would be freed by unloading Two, which is answering.
        await s.finish_request(ident)
        self.assertEqual(self.picks(await self.ask('other-pair')), ['two'])

    async def test_nothing_is_suggested_when_no_choice_would_do(self):
        self.loaded, self.lingering = ['one'], ['three', 'two']  # Something outside Model Deck holds the rest.
        plan = await self.ask('glm')
        self.assertEqual(([m['name'] for m in plan['models']], plan['suggested']), (['one'], []))
        # The most it ever had free doesn't make that memory the model's.
        s.note_free([{'id': m['id'], 'memoryAvailableGiB': 117.0} for m in s.FLEET.sparks])
        plan = await self.ask('glm')
        self.assertEqual((plan['models'][0]['estimatedGiB'], plan['suggested']), (36.0, []))

    async def test_a_model_that_holds_more_than_its_estimate_still_makes_room(self):
        """One set to 90 GiB held 103, so the next was told that unloading everything there would not do."""
        low = self.deck.db.get('profiles', self.ids['five'])
        self.deck.db.put('profiles', low['id'], {**low, 'profile': {**low['profile'], 'nodes': 4}})
        self.loaded = ['five']
        with patch.dict(self.MODELS, five=(4, 90, 103)):
            self.assertEqual((await self.ask('glm'))['suggested'], [])
            s.note_free([{'id': m['id'], 'memoryAvailableGiB': 117.0} for m in s.FLEET.sparks])
            s.note_free([{'id': m['id'], 'memoryAvailableGiB': 14.0} for m in s.FLEET.sparks] + [{'id': 'head', 'online': False}])
            plan = await self.ask('glm')
            self.assertEqual(([m['estimatedGiB'] for m in plan['models']], self.picks(plan)), ([103.0], ['five']))
            operation = await self.ask('glm', {'token': plan['token'], 'models': plan['suggested']})
        self.assertEqual((operation['status'], self.loaded, self.posts), ('completed', ['glm'], ['five']))

    async def test_room_that_was_promised_and_did_not_come_is_not_promised_again(self):
        s.note_free([{'id': m['id'], 'memoryAvailableGiB': 117.0} for m in s.FLEET.sparks])
        self.loaded, self.lingering = ['two'], ['one']
        with patch.dict(self.MODELS, one=(1, 30, 15)):  # Something outside Model Deck, not much more than a guess is off.
            plan = await self.ask('glm')
            self.assertEqual(self.picks(plan), ['two'])
            operation = await self.ask('glm', {'token': plan['token'], 'models': plan['suggested']})
        self.assertEqual(operation['error'], 'The selected models did not free enough memory (Spark 1 still needs 3.0 GiB). '
                                             'Retry to choose additional models; no other model was unloaded.')
        self.assertEqual(s.DB.setting('deck.most-free'), '{}')

    async def test_a_profile_made_from_a_download_never_claims_more_than_its_machine(self):
        """Its launcher is written here and starts one process, whatever a restored or edited row says."""
        row = self.deck.db.get('profiles', self.ids['glm'])
        self.assertEqual(self.deck.profiles()[self.ids['glm']]['nodes'], 4)
        self.deck.db.put('profiles', self.ids['glm'], {**row, 'artifactId': 'download'})
        self.assertEqual(self.deck.profiles()[self.ids['glm']]['nodes'], 1)
        for wrong in ('4', True, 0, -2, 2.5, None):
            self.deck.db.put('profiles', self.ids['glm'], {**row, 'profile': {**row['profile'], 'nodes': wrong}})
            self.assertEqual(self.deck.profiles()[self.ids['glm']]['nodes'], 1, wrong)

    def test_words_for_where_a_model_runs(self):
        self.assertEqual([m['id'] for m in s.FLEET.sparks], ['head', 'worker', 'spark-3', 'spark-4'])
        self.assertEqual([s.FLEET.place({'nodes': n}) for n in (1, 2, 3, 4)], ['DGX Spark 1', 'DGX Spark pair', '3 DGX Sparks', '4 DGX Sparks'])


class MakeRoomTests(unittest.TestCase):
    def models(self, *rows):
        return [{'id': ident, 'active': active, 'estimatedGiB': gib} for ident, active, gib, _ in rows], {ident: machines for ident, _, _, machines in rows}

    def room(self, short, *rows):
        return make_room(short, *self.models(*rows))

    def test_fewest_then_idle_then_least_freed(self):
        both = ['one', 'two']
        self.assertEqual(self.room({'one': 40, 'two': 40}, ('a', 0, 50, ['one']), ('b', 0, 50, ['two']), ('c', 3, 60, both)), ['c'])
        self.assertEqual(self.room({'one': 40}, ('a', 1, 40, ['one']), ('b', 0, 90, ['one']), ('c', 0, 80, both)), ['b'])
        self.assertEqual(self.room({'one': 60, 'two': 20}, ('a', 0, 30, ['one']), ('b', 0, 30, both), ('c', 0, 45, ['one'])), ['a', 'b'])
        self.assertEqual(self.room({'one': 60}, ('a', 0, 20, ['one']), ('b', 0, 30, ['one'])), [])

    def test_a_crowded_machine_is_answered_at_once(self):
        started = time.monotonic()
        rows = [(f'm{i:02}', 0, 10, ['one']) for i in range(40)]
        self.assertEqual(len(self.room({'one': 195}, *rows)), 20)
        self.assertLess(time.monotonic() - started, 2)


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
            if req.url.path == '/v1/chat/completions': return httpx.Response(200, json={'choices': []})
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

