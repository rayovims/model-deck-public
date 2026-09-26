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
from ownlight_server.deck import Ownlight
from ownlight_server.residency import MemoryChoice, memory_reserve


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
            return {'id': model, 'nodes': self.nodes[model], 'memoryGiB': self.costs[model] + 8}
        async def memory(nodes):
            result = [(121 - sum(self.loaded.values()), 121)]
            if nodes == 2:
                result.append((121 - self.worker_external - sum(v for m, v in self.loaded.items() if self.nodes[m] == 2), 121))
            return result
        self.patches += [patch.object(s, 'require_model', side_effect=profile),
                         patch.object(s, 'memory_need', side_effect=lambda m: self.costs[m] + 8),
                         patch.object(self.deck, 'resident_memory', side_effect=memory)]
        for p in self.patches[-3:]: p.start()
        s.RT.requests['owned'] = {'model': 'c'}

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def load(self, model):
        await self.deck.ensure_resident(model, time.time() + 10, 'owned')

    async def test_retains_multiple_models_and_warm_request_never_reloads(self):
        await self.load('small')
        self.assertEqual(set(self.loaded), {'a', 'b', 'small'})
        self.calls.clear()
        await self.load('a')
        self.assertTrue(all(call == ('GET', '/running') for call in self.calls))
        self.assertIsNotNone(self.deck.db.get('settings', 'resident:a'))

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

    async def test_nonstreaming_lan_requests_use_same_residency_allocator(self):
        s.RT.requests.clear()
        with patch.object(self.deck, 'ensure_resident', AsyncMock()) as prepare, patch.object(self.deck, 'personal_defaults', side_effect=lambda model, data: data), patch.object(s, 'clear_other_domain', AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as client:
                response = await client.post('/v1/chat/completions', json={'model': 'small', 'stream': False, 'messages': []})
            self.assertEqual(response.status_code, 200)
            prepare.assert_awaited_once()

    async def test_cleanup_failure_quarantines_and_retains_recovery_journal(self):
        self.failure = True
        with patch.object(s.RT.http, 'post', AsyncMock(side_effect=httpx.ConnectError('fixture'))):
            with self.assertRaises(Conflict): await self.load('small')
        self.assertEqual(s.DB.setting('quarantine'), '1')
        self.assertEqual(s.DB.setting('deck.residency-pending'), 'small')

    def test_gguf_context_cache_is_included_in_memory_requirement(self):
        ident = 'f' * 24
        self.deck.root = self.root
        (self.root / ident).mkdir()
        (self.root / ident / 'model.gguf').touch()
        self.deck.db.put('artifacts', ident, {'id': ident, 'total': 1024**3, 'files': [{'name': 'model.gguf'}]})
        self.deck.db.put('profiles', 'small', {'engine': 'llama.cpp', 'artifactId': ident, 'profile': {'context': 262144}})
        meta = {'general.architecture': 'llama', 'llama.block_count': 32, 'llama.embedding_length': 4096, 'llama.attention.head_count': 32, 'llama.attention.head_count_kv': 32}
        with patch('ownlight_server.residency.gguf_metadata', return_value=meta):
            self.assertGreater(self.deck.resident_requirement('small'), 80)
        with patch('ownlight_server.residency.gguf_metadata', return_value={}):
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
                if change == 'stale': self.deck.touch_resident('a')
                if change == 'other-model': self.deck._residency_tickets[token]['model'] = 'dual'
                with self.assertRaises(MemoryChoice): await self.deck.prepare_resident('c', 'owned', choice)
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

    async def test_accepted_choice_rechecks_snapshot_before_unloading(self):
        with self.assertRaises(MemoryChoice) as ask: await self.load('c')
        await self.deck.prepare_resident('c', 'owned', {'token': ask.exception.memory_choice['token'], 'models': ['a']})
        self.deck.touch_resident('a')
        with self.assertRaisesRegex(Conflict, 'loaded models changed'): await self.load('c')
        self.assertEqual(set(self.loaded), {'a', 'b'})
        self.assertFalse(any(method == 'POST' for method, _ in self.calls))


class ReserveTests(unittest.TestCase):
    def test_a_catalog_model_may_name_its_own_reserve(self):
        catalog = {'glm': {'memoryReserveGiB': 1.0}}
        self.assertEqual(memory_reserve({'id': 'glm', 'diagnostic': True}, catalog), 1.0)
        self.assertEqual(memory_reserve({'id': 'other'}, catalog), 4.0)
        self.assertEqual(memory_reserve({'id': 'deck-' + 'a' * 16, 'ninferDevice': 0}, catalog), 1.0)
