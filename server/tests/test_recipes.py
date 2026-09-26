"""A catalog recipe pins one checkpoint to one installed pair launcher."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch, AsyncMock

import support
import test_deck as fixture
from support import s, Conflict
from ownlight_server import recipes

QWEN_ARTIFACT = '5351898c7090fd1eb111b8ac'
QWEN_REVISION = 'fc694b54fb0174e0913e6adf86691ef85a4ead47'
QWEN_RECIPE = 'qwen38-nvfp4-tp2'
LAUNCHER = b'#!/usr/bin/env python3\nprint("fixture pair launcher")\n'


class RecipeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown

    def prepare(self):
        root = self.root / 'models' / QWEN_ARTIFACT
        root.mkdir(parents=True)
        (root / 'config.json').write_text(json.dumps({'vision_config': {}, 'text_config': {
            'model_type': 'qwen4_exp_text', 'max_position_embeddings': 262144}}))
        (root / 'chat_template.jinja').write_text('{{ tools }}{{ enable_thinking }}{{ reasoning_effort }}')
        folder = self.root / 'qwen-nvfp4'
        folder.mkdir()
        (folder / 'launcher.py').write_bytes(LAUNCHER)
        catalog = copy.deepcopy(support.CATALOG)
        catalog['recipes'] = {QWEN_RECIPE: {
            'artifact': {'id': QWEN_ARTIFACT, 'repo': 'nvidia/Qwen3.8-Flash-Next-NVFP4', 'revision': QWEN_REVISION, 'format': 'safetensors'},
            'launcher': str(folder / 'launcher.py'), 'launcherSha256': hashlib.sha256(LAUNCHER).hexdigest(),
            'maxParallel': 4, 'maxImages': 64, 'memoryFraction': 0.72, 'acceptedFractions': [0.72, 0.8], 'memoryGiB': 105}}
        support.configure(self.root, catalog=catalog)
        self.deck.vllm_image = 'sha256:' + 'a' * 64
        self.artifact = {'id': QWEN_ARTIFACT, 'repo': 'nvidia/Qwen3.8-Flash-Next-NVFP4',
                         'revision': QWEN_REVISION, 'format': 'safetensors',
                         'destinations': ['head', 'worker'], 'total': 132734493103,
                         'files': [], 'name': 'Fixture model'}
        self.deck.db.put('artifacts', QWEN_ARTIFACT, self.artifact)
        return {'artifactId': QWEN_ARTIFACT, 'engine': 'vllm', 'context': 262144,
                'name': 'Personal Qwen'}

    async def test_pinned_recipe_is_managed_and_uses_both_nodes(self):
        data = self.prepare()
        row = self.deck.profile_spec(data)
        self.deck.db.put('profiles', row['id'], row)
        self.assertTrue(recipes.usable(self.artifact))
        self.assertEqual(row['runtimeRecipe'], QWEN_RECIPE)
        self.assertEqual(row['memoryFraction'], .72)
        self.assertEqual(self.deck.profiles()[row['id']]['nodes'], 2)
        self.assertEqual(s.memory_need(row['id']), 105)
        self.assertTrue(self.deck.profiles()[row['id']]['diagnostic'])
        cfg = self.deck.config_entry(row)['models'][row['id']]
        self.assertIn('start ${PORT} 262144 ' + row['id'], cfg['cmd'])
        self.assertTrue(cfg['cmdStop'].endswith('launcher.py stop'))
        caps = self.deck.capabilities(row['id'])
        self.assertEqual((caps['maxImages'], caps['parallelEditable'], caps['imagesEditable']), (64, False, False))

    async def test_an_older_saved_fraction_is_accepted_and_the_launcher_fraction_reported(self):
        row = self.deck.profile_spec({**self.prepare(), 'memoryFraction': 0.8})
        self.assertEqual(row['memoryFraction'], .72)
        with self.assertRaisesRegex(Conflict, '72% memory'):
            self.deck.profile_spec({**self.prepare_again(), 'memoryFraction': 0.75})

    def prepare_again(self):
        return {'artifactId': QWEN_ARTIFACT, 'engine': 'vllm', 'context': 262144, 'name': 'Personal Qwen'}

    async def test_context_and_generation_controls_keep_profile_id(self):
        row = self.deck.profile_spec(self.prepare())
        self.deck.db.put('profiles', row['id'], row)
        caps = self.deck.capabilities(row['id'])
        self.assertTrue(caps['vision'] and caps['tools'] and caps['thinking'])
        self.assertEqual(caps['effortLevels'], ['low', 'medium', 'xhigh'])
        changed = self.deck.profile_spec({'model': row['id'], 'context': 32768})
        self.assertEqual(changed['id'], row['id'])
        self.assertEqual(changed['runtimeRecipe'], QWEN_RECIPE)
        self.assertEqual(changed['profile']['nodes'], 2)
        self.assertIn('start ${PORT} 32768 ', self.deck.config_entry(changed)['models'][row['id']]['cmd'])
        self.assertEqual(self.deck.reasoning_payload(row['id'], {'reasoning_effort': 'low', 'thinking': True}),
                         {'chat_template_kwargs': {'reasoning_effort': 'low', 'enable_thinking': True}})

    async def test_parallel_upgrade_preserves_id_context_and_legacy_limit(self):
        data = self.prepare()
        row = self.deck.profile_spec({**data, 'parallel': 1})
        self.deck.db.put('profiles', row['id'], row)
        unchanged = self.deck.profile_spec({'model': row['id'], 'context': 262144})
        self.assertEqual(unchanged['parallel'], 1)
        changed = self.deck.profile_spec({'model': row['id'], 'parallel': 4})
        self.assertEqual((changed['id'], changed['parallel'], changed['profile']['context']),
                         (row['id'], 4, 262144))
        self.deck.db.put('profiles', row['id'], changed)
        self.assertEqual(self.deck.profiles()[row['id']]['concurrency'], 4)
        cmd = self.deck.config_entry(changed)['models'][row['id']]['cmd']
        self.assertTrue(cmd.endswith(row['id'] + ' 4'))
        for value in (0, 5, 16, True, '4'):
            with self.subTest(value=value), self.assertRaises(Conflict):
                self.deck.profile_spec({'model': row['id'], 'parallel': value})
        corrupted = {**changed, 'parallel': 5}
        self.deck.db.put('profiles', row['id'], corrupted)
        self.assertNotIn(row['id'], self.deck.profiles())
        with self.assertRaises(Conflict): self.deck.config_entry(corrupted)

    async def test_recipe_requests_beyond_the_parallel_setting_are_admitted_for_vllm_to_queue(self):
        row = self.deck.profile_spec(self.prepare())
        self.deck.db.put('profiles', row['id'], row)
        profile = {'id': row['id'], **self.deck.profiles()[row['id']]}
        active = []
        with patch.object(s, 'running', AsyncMock(return_value=[row['id']])), \
             patch.object(s, 'require_model', AsyncMock(return_value=profile)), \
             patch.object(s, 'clear_other_domain', AsyncMock()):
            try:
                for _ in range(5):
                    ident, _ = await s.enter_request(row['id'], wait=False)
                    active.append(ident)
                self.assertEqual(len(s.RT.requests), 5)
                self.assertFalse(any(v.get('queued') for v in s.RT.requests.values()))
                self.assertTrue(all(self.deck.db.get('requests', ident)['queuedMs'] is None for ident in active))
                with self.assertRaises(Conflict): await self.deck.begin_control('unload', row['id'])
            finally:
                for ident in active: await s.finish_request(ident, True)
        self.assertFalse(s.RT.requests)

    async def test_unverified_runtime_copy_revision_and_settings_are_rejected(self):
        data = self.prepare()
        for changes in ({'memoryFraction': .75}, {'eager': True}, {'context': 262145}):
            with self.subTest(changes=changes), self.assertRaises(Conflict):
                self.deck.profile_spec({**data, **changes})
        for changes in ({'revision': 'a' * 40}, {'destinations': ['head']}):
            self.deck.db.put('artifacts', QWEN_ARTIFACT, {**self.artifact, **changes})
            with self.subTest(changes=changes), self.assertRaises(Conflict): self.deck.profile_spec(data)
        self.deck.db.put('artifacts', QWEN_ARTIFACT, self.artifact)
        row = self.deck.profile_spec(data)
        self.deck.db.put('profiles', row['id'], row)
        (self.root / 'qwen-nvfp4/launcher.py').write_text('changed launcher')
        self.assertNotIn(row['id'], self.deck.profiles())
        with self.assertRaises(Conflict): self.deck.config_entry(row)
        with self.assertRaises(Conflict): self.deck.profile_spec(data)

    async def test_worker_deletion_reviews_and_removes_dependent_pair_profile_only(self):
        row = self.deck.profile_spec(self.prepare())
        self.deck.db.put('profiles', row['id'], row)
        preview = await self.deck.preview_delete('managed-' + QWEN_ARTIFACT + '-worker')
        self.assertEqual(preview['profiles'], [row['id']])
        with patch.object(self.deck, 'remove_profile', AsyncMock()) as remove, \
             patch.object(self.deck, 'delete_artifact', AsyncMock()) as delete:
            await self.deck.delete_storage(preview['token'])
            remove.assert_awaited_once_with(row['id'])
            delete.assert_awaited_once_with(QWEN_ARTIFACT, destination='worker')


if __name__ == '__main__':
    unittest.main()
