"""A changed profile makes its machine's llama-swap reload its configuration, which stops every model it runs."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, Conflict

GLM = 'glm-5.3-flash-exl3-tp2'
ARTIFACT = 'a' * 24
MAC_MODEL, MAC_OTHER = 'deck-' + '1' * 16, 'deck-' + '2' * 16


class ReloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        support.configure(root, machines=[support.HEAD, support.PARTNER, support.MAC], resident=True,
                          head={'llamaSwap': {'profilesDir': str(root / 'profiles')}})
        self.deck = s.deck_runtime()
        self.loaded = {'head': {GLM}, 'm3-ultra': {MAC_MODEL, MAC_OTHER}}
        self.reloads, self.silent = [], None
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'clear_other_domain', AsyncMock()),
                        patch.object(self.deck, 'validate_config', AsyncMock()), patch.object(self.deck, 'reload_config', self.reload),
                        patch.object(self.deck, 'machine_helper', self.helper)]
        for p in self.patches: p.start()
        for model, name in ((MAC_MODEL, 'Qwen MLX'), (MAC_OTHER, 'Muse MLX')):
            self.deck.db.put('profiles', model, {'id': model, 'name': name, 'engine': 'mlx', 'machine': 'm3-ultra', 'artifactId': ARTIFACT,
                                                 'profile': {'context': 4096, 'nodes': 1, 'memoryGiB': 20}})
        self.deck.db.put('artifacts', ARTIFACT, {'id': ARTIFACT, 'name': 'Tiny', 'repo': 'owner/Tiny-GGUF', 'format': 'gguf', 'total': 1024**3,
                                                 'destinations': ['head'], 'files': [{'name': 'tiny.gguf', 'size': 1024**3}]})
        self.folder = self.deck.root / ARTIFACT
        self.folder.mkdir(parents=True)

        def upstream(req):
            machine = 'm3-ultra' if req.url.host == '192.0.2.21' else 'head'
            if self.silent and machine == 'm3-ultra': raise self.silent('The Mac does not answer.')
            path = req.url.path
            if path == '/running':
                return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in sorted(self.loaded[machine])]})
            if path == '/v1/models':
                names = {GLM: GLM, support.SINGLE: support.SINGLE} if machine == 'head' else {r['id']: r['name'] for r in self.deck.db.all('profiles') if r['machine'] == machine}
                if machine == 'head':
                    for file in self.deck.config_dir.glob('*.yaml'):
                        names |= {m: entry['name'] for m, entry in json.loads(file.read_text())['models'].items()}
                return httpx.Response(200, json={'data': [{'id': m, 'name': name} for m, name in names.items()]})
            if path == '/api/models/unload':
                self.loaded[machine].clear()
                return httpx.Response(200)
            raise AssertionError((req.method, str(req.url)))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        await s.catalog()

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def reload(self):
        self.reloads.append('head')
        self.loaded['head'].clear()
        s.RT.catalog_at = 0

    async def helper(self, machine, action, *args, **kwargs):
        assert action == 'profile', action
        self.reloads.append(machine)
        self.loaded[machine].clear()
        return {'previous': None}

    async def change(self, kind, **data):
        operation = await self.deck.start_control(kind, data)
        for _ in range(200):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        return operation

    def assert_untouched(self):
        self.assertEqual(self.loaded, {'head': {GLM}, 'm3-ultra': {MAC_MODEL, MAC_OTHER}})
        self.assertEqual(self.reloads, [])
        self.assertFalse(s.RT.requests)
        self.assertEqual(s.DB.setting('deck.control-pending', ''), '')

    async def test_a_new_profile_never_stops_a_loaded_model_nobody_agreed_to_lose(self):
        new = {'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 8192, 'name': 'Tiny'}
        with self.assertRaisesRegex(Conflict, f'^Unload {GLM} first, then try again. This change restarts the model runtime on the DGX Spark pair, '
                                              'which would stop it. Nothing was changed.$'):
            await self.change('configure', **new)
        self.assert_untouched()
        operation = await self.change('configure', **new, unloads=[GLM])
        self.assertEqual((operation['status'], self.reloads, self.loaded['head']), ('completed', ['head'], set()), operation)
        self.assertEqual(self.loaded['m3-ultra'], {MAC_MODEL, MAC_OTHER})

    async def test_a_removed_profile_takes_its_own_model_with_it_and_asks_about_the_others(self):
        with self.assertRaisesRegex(Conflict, '^Unload Muse MLX first, .* on Mac Studio M3 Ultra, '):
            await self.change('remove-profile', model=MAC_MODEL)
        with self.assertRaisesRegex(Conflict, '^Unload Muse MLX first'):
            await self.change('remove-profile', model=MAC_MODEL, unloads=[GLM, 'other'])
        self.assert_untouched()
        self.loaded['m3-ultra'] = {MAC_MODEL}
        self.assertEqual((await self.change('remove-profile', model=MAC_MODEL))['status'], 'completed')
        self.assertEqual(self.reloads, ['m3-ultra'])

    async def test_a_personal_copy_of_a_loaded_model_asks_about_that_model(self):
        source = support.SINGLE
        path = self.deck.root.parent / 'swap.yaml'
        path.write_text(json.dumps({'models': {source: {'name': 'GPT', 'cmd': self.deck.llama_binary + ' --port ${PORT} -m /fixed/model.gguf -c 131072'}}}))
        self.deck.swap_config, self.loaded['head'] = str(path), {source}
        with self.assertRaisesRegex(Conflict, f'^Unload {source} first'):
            await self.change('configure', model=source, context=8192)
        self.assertEqual((self.loaded['head'], self.reloads), ({source}, []))

    async def test_the_refusal_lists_what_a_client_must_send_back_to_agree(self):
        """An app asks with the server's own list and answers with it. One that knows nothing of the list reads the refusal
        it always got."""
        self.loaded['m3-ultra'].add('stray')  # Loaded on that Mac outside Model Deck.
        with self.assertRaises(Conflict) as refused: await self.change('remove-profile', model=MAC_MODEL, unloads=[MAC_OTHER])
        response = s.conflict_response(refused.exception)
        answer = json.loads(response.body)['error']
        self.assertEqual((response.status_code, answer['code'], answer['type'], answer['message']), (409, 'resource_locked', 'resource_locked', str(refused.exception)))
        self.assertEqual(sorted(m['id'] for m in answer['unloads']), [MAC_OTHER, 'stray'])
        self.assertIn({'id': MAC_OTHER, 'name': 'Muse MLX'}, answer['unloads'])
        operation = await self.change('remove-profile', model=MAC_MODEL, unloads=[m['id'] for m in answer['unloads']])
        self.assertEqual((operation['status'], self.loaded['m3-ultra']), ('completed', set()))

    async def test_a_profile_that_cannot_be_made_unloads_nothing(self):
        self.folder.rmdir()
        with self.assertRaisesRegex(Conflict, 'missing from managed storage'):
            await self.change('configure', artifactId=ARTIFACT, engine='llama.cpp', context=8192, unloads=[GLM])
        self.assert_untouched()

    async def test_saving_a_profile_unchanged_neither_asks_nor_unloads(self):
        new = {'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 8192, 'name': 'Tiny'}
        await self.change('configure', **new, unloads=[GLM])
        self.loaded['head'], self.reloads = {GLM}, []
        operation = await self.change('configure', **new)
        self.assertEqual(operation['status'], 'completed', operation)
        self.assert_untouched()

    async def test_deleting_files_asks_only_when_a_profile_goes_with_them(self):
        self.deck.db.delete('profiles', MAC_OTHER)
        self.loaded['m3-ultra'] = {MAC_MODEL, 'stray'}
        artifact = self.deck.db.get('artifacts', ARTIFACT)
        self.deck.db.put('artifacts', ARTIFACT, {**artifact, 'destinations': ['m3-ultra']})
        token = (await self.deck.preview_delete(f'managed-{ARTIFACT}-m3-ultra'))['token']
        with self.assertRaisesRegex(Conflict, '^Unload stray first'): await self.change('delete-storage', token=token)
        self.assertEqual(self.loaded['m3-ultra'], {MAC_MODEL, 'stray'})
        with patch.object(self.deck, 'command', AsyncMock(return_value='{}')):
            operation = await self.change('delete-storage', token=token, unloads=['stray'])
        self.assertEqual((operation['status'], self.loaded['m3-ultra']), ('completed', set()), operation)
        self.assertEqual(self.loaded['head'], {GLM})

    async def test_a_machine_that_does_not_answer_is_named_and_left_alone(self):
        self.silent = httpx.ConnectError
        operation = await self.change('remove-profile', model=MAC_MODEL)
        self.assertEqual(operation['status'], 'failed')
        self.assertIn('Mac Studio M3 Ultra did not answer, so nothing on it was changed', operation['error'])
        self.assert_untouched()
        self.silent = httpx.ReadTimeout
        with self.assertRaisesRegex(Conflict, 'Mac Studio M3 Ultra did not say which models it runs, so nothing on it was changed'):
            await self.change('remove-profile', model=MAC_MODEL)
        self.assert_untouched()

    async def test_the_models_agreed_to_are_a_list_of_names(self):
        for bad in ('all', [1], {'a': 1}, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(Conflict, 'List the ids'):
                await self.change('remove-profile', model=MAC_MODEL, unloads=bad)
        self.assert_untouched()


if __name__ == '__main__':
    unittest.main()
