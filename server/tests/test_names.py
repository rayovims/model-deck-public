"""Released Ownlight desktop apps connect with the names Model Deck had before the rename. These must never stop working."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

import support
from model_deck_server import fleet, names, server

KEY = 'k' * 40


class SettingTests(unittest.TestCase):
    def test_the_old_setting_still_configures_the_server(self):
        self.assertEqual(names.setting('API_KEY', {'OWNLIGHT_API_KEY': KEY}), KEY)

    def test_the_same_key_under_both_names_is_accepted(self):
        self.assertEqual(names.setting('API_KEY', {'OWNLIGHT_API_KEY': KEY, 'MODEL_DECK_API_KEY': KEY}), KEY)

    def test_two_different_keys_are_refused_by_name(self):
        with self.assertRaisesRegex(names.NameConflict, 'MODEL_DECK_API_KEY and OWNLIGHT_API_KEY'):
            names.setting('API_KEY', {'OWNLIGHT_API_KEY': KEY, 'MODEL_DECK_API_KEY': 'other'})

    def test_an_existing_state_file_keeps_its_name(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(names.database(folder).name, 'model-deck.sqlite')
            (Path(folder) / 'ownlight.sqlite').touch()
            self.assertEqual(names.database(folder).name, 'ownlight.sqlite')


class FolderTests(unittest.TestCase):
    MAC = {'id': 'mac', 'name': 'Mac', 'label': 'Mac', 'kind': 'mac-studio', 'role': 'standalone', 'ssh': 'me@mac',
           'swapUrl': 'http://192.0.2.5:9293', 'python': '/usr/bin/python3', 'home': '/Users/me'}

    def test_a_machine_set_up_under_the_old_name_keeps_its_folders(self):
        new = fleet.machine(dict(self.MAC), 'machines[0]', '/home/me')
        old = fleet.machine({**self.MAC, 'folder': 'ownlight'}, 'machines[0]', '/home/me')
        self.assertEqual((fleet.helper(new), new['models']), ('model-deck/deck_mac.py', '/Users/me/models/model-deck'))
        self.assertEqual((fleet.helper(old), fleet.worker(old), old['models']),
                         ('ownlight/deck_mac.py', 'ownlight/deck_transfer.py', '/Users/me/models/ownlight'))

    def test_no_other_folder_is_accepted(self):
        with self.assertRaises(fleet.RegistryError):
            fleet.machine({**self.MAC, 'folder': '../elsewhere'}, 'machines[0]', '/home/me')

    def test_the_mac_helper_works_out_of_the_folder_it_is_installed_in(self):
        helpers = Path(__file__).resolve().parents[1] / 'helpers'
        for folder in ('model-deck', 'ownlight'):
            with tempfile.TemporaryDirectory() as home:
                target = Path(home) / folder
                target.mkdir()
                for name in ('deck_mac.py', 'mac_memory.py'):
                    (target / name).write_text((helpers / name).read_text())
                found = subprocess.run([sys.executable, '-c', 'import deck_mac as d; print(d.ROOT, d.PROFILES, d.LABEL)'], cwd=target,
                                       env={**os.environ, 'HOME': home, 'PYTHONDONTWRITEBYTECODE': '1'}, capture_output=True, text=True, check=True).stdout.split()
                self.assertEqual(found, [f'{home}/models/{folder}', f'{home}/{folder}/profiles', f'dev.{folder}.llama-swap'])
