import importlib.util
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401  (the run's process guard: tests/support.py)

spec = importlib.util.spec_from_file_location('comfy_storage', Path(__file__).parents[1] / 'helpers/deck_comfy_storage.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

class ComfyStorageTests(unittest.TestCase):
    def test_overlap_hardlinks_symlinks_and_missing_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); models = root / 'models'; models.mkdir()
            file = models / 'fixture.bin'; file.write_bytes(b'12345')
            (models / 'hardlink.bin').hardlink_to(file)
            (models / 'loop').symlink_to(models, target_is_directory=True)
            result = helper.measure([f'Models={models}', f'Everything={root}', f'Missing={root / "absent"}'])
            self.assertEqual([g['bytes'] for g in result['groups']], [5, 0, 0])
            self.assertEqual(result['groups'][0]['files'], 1)
            self.assertFalse(result['complete'])
    def test_deadline_does_not_claim_complete(self):
        self.assertFalse(helper.measure(['Models=/unused'], deadline=-1)['complete'])
