import hashlib
import unittest
from unittest.mock import patch
import test_deck as fixture
import test_tools
import support
from support import s, Conflict


class StorageTests(unittest.IsolatedAsyncioTestCase):
    """Which copies of model files the owner may delete, and what a deletion takes with it."""
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown
    storage_fixture = test_tools.DeckToolsTests.storage_fixture

    async def test_a_launcher_folder_reached_through_a_link_stays_protected(self):
        home, _, config = self.storage_fixture()
        live = home / 'gguf' / 'modelA'
        live.mkdir(parents=True)
        (live / 'weights.gguf').write_bytes(b'live model weights')
        (home / 'models' / 'current').symlink_to(live)
        launcher = home / 'launch.sh'
        launcher.write_bytes(b'#!/bin/sh\n')
        config.write_text(f'models:\n  custom-model:\n    cmd: {launcher} start\n')
        storage = {'paths': ['models/current'], 'launcherSha256': hashlib.sha256(launcher.read_bytes()).hexdigest()}
        with patch.dict(s.CATALOG, {'custom-model': {'storage': storage}}):
            rows = {row['name']: row for row in await self.deck.storage_rows()}
            self.assertEqual((rows['modelA']['protected'], rows['modelA']['profiles']), (True, ['custom-model']))
            self.assertFalse(rows['personal']['protected'])
            with self.assertRaisesRegex(Conflict, 'Used by an existing runtime profile'):
                await self.deck.preview_delete(rows['modelA']['id'])
        self.assertTrue((live / 'weights.gguf').exists())

    async def test_the_partner_copy_of_a_two_spark_model_keeps_its_runtime_profile(self):
        self.storage_fixture()
        artifact, profile = 'd' * 24, 'deck-' + '2' * 16
        self.deck.db.put('artifacts', artifact, {'id': artifact, 'name': 'Qwen pair', 'total': 100, 'destinations': ['head', 'worker'], 'completedAt': 1.0})
        self.deck.db.put('profiles', profile, {'id': profile, 'name': 'Qwen pair', 'artifactId': artifact, 'machine': 'head', 'runtimeRecipe': 'qwen-pair',
                                                'profile': {'context': 8192, 'nodes': 2}})
        rows = {row['destination']: row for row in await self.deck.storage_rows() if row.get('artifactId') == artifact}
        self.assertEqual((rows['worker']['protected'], rows['worker']['reason']),
                         (True, "This copy backs the model's two-Spark runtime. Remove that profile first, then delete the copies."))
        with self.assertRaisesRegex(Conflict, 'two-Spark runtime'):
            await self.deck.preview_delete(rows['worker']['id'])
        self.assertFalse(rows['head']['protected'])  # The head copy goes with the profile, as before.
        self.assertEqual(rows['head']['profiles'], [profile])
        self.assertIsNotNone(self.deck.db.get('profiles', profile))

    async def test_a_standalone_copy_of_a_two_spark_model_is_its_own(self):
        """The two-Spark runtime reads the Sparks' copies only: a Mac's copy of the same download neither backs it nor takes it."""
        self.storage_fixture()
        artifact, profile = 'd' * 24, 'deck-' + '2' * 16
        self.deck.db.put('artifacts', artifact, {'id': artifact, 'name': 'Qwen pair', 'total': 100, 'destinations': ['head', 'worker', 'm3-ultra'], 'completedAt': 1.0})
        self.deck.db.put('profiles', profile, {'id': profile, 'name': 'Qwen pair', 'artifactId': artifact, 'machine': 'head', 'runtimeRecipe': 'qwen-pair',
                                                'profile': {'context': 8192, 'nodes': 2}})
        with patch.dict(s.FLEET.by_id, {'m3-ultra': support.MAC}):
            rows = {row['destination']: row for row in await self.deck.storage_rows() if row.get('artifactId') == artifact}
        self.assertEqual((rows['m3-ultra']['protected'], rows['m3-ultra']['profiles']), (False, []))
        self.assertTrue(rows['worker']['protected'])
