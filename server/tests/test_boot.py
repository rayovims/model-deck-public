import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import httpx
import support
from support import s
import sqlite3
from model_deck_server.store import Store, StateError, state_errors

ROOT = Path(__file__).resolve().parents[1]


def damage(root, name):
    """Overwrite a state database with bytes SQLite cannot read, as a bad disk or a stray copy would."""
    for left in root.glob(name + '-*'): left.unlink()
    (root / name).write_bytes(b'this is not a database' * 100)


class BootTests(unittest.TestCase):
    """A state database the server cannot use stops it with a sentence that names the file and what to do."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name).resolve()
        support.configure(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def boot(self):
        """Start the server as its unit does and return how it ended. It never gets as far as its listeners."""
        environment = {**os.environ, **support.ENVIRONMENT, 'PYTHONPATH': str(ROOT)}
        return subprocess.run([sys.executable, '-m', 'model_deck_server', '--config', str(self.root / 'config.json')],
                              cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60)

    def test_a_damaged_state_database_stops_the_boot_with_its_name_and_the_remedy(self):
        for name in ('guard.sqlite', 'model-deck.sqlite'):
            with self.subTest(name=name):
                for left in self.root.glob('*.sqlite*'): left.unlink()
                support.configure(self.root)
                damage(self.root, name)
                ended = self.boot()
                self.assertEqual(ended.returncode, 1)
                self.assertEqual(ended.stderr.strip().splitlines()[-1],
                                 f'model-deck: The state database {self.root / name} cannot be used: file is not a database. '
                                 'Restore a backup or move the damaged file aside, then restart.')

    def test_a_state_database_that_is_busy_full_or_unwritable_says_so(self):
        path = self.root / 'causes.sqlite'
        holder = sqlite3.connect(path, isolation_level=None)
        holder.execute('CREATE TABLE t(x)'); holder.execute('BEGIN EXCLUSIVE')
        def refusal(work):
            with self.assertRaises(StateError) as caught, state_errors(path): work()
            return str(caught.exception)
        self.assertEqual(refusal(lambda: sqlite3.connect(path, timeout=.1).execute('SELECT * FROM t')),
                         f'The state database {path} cannot be used: database is locked. Another process holds it: check that only one '
                         'Model Deck server uses this state folder, then retry.')
        holder.execute('ROLLBACK'); holder.execute('PRAGMA max_page_count=2')
        self.assertEqual(refusal(lambda: holder.execute('INSERT INTO t VALUES (?)', (b'x' * 100000,))),
                         f'The state database {path} cannot be used: database or disk is full. Free up space on its disk, then retry.')
        holder.close()
        locked_out = self.root / 'locked-out'; locked_out.mkdir(); locked_out.chmod(0o500)
        self.assertEqual(refusal(lambda: sqlite3.connect(locked_out / 'guard.sqlite').execute('CREATE TABLE t(x)')),
                         f'The state database {path} cannot be used: unable to open database file. Make it and its folder readable '
                         "and writable by the server's user, then restart.")
        with self.assertRaises(sqlite3.OperationalError), state_errors(path):  # A mistake in the server's own SQL is not the file's.
            sqlite3.connect(path).execute('SELECT nothing FROM nowhere')

    def test_an_empty_state_database_starts_fresh_with_a_warning(self):
        path = self.root / 'empty' / 'guard.sqlite'
        path.parent.mkdir(); path.touch()
        with self.assertLogs('model-deck', 'WARNING') as logged:
            Store(path)
        self.assertEqual(logged.output, [f'WARNING:model-deck:The state database {path} is empty, so it starts fresh. '
                                         'If it held settings or history, stop the server and restore a backup.'])


class DamagedAfterBootTests(unittest.IsolatedAsyncioTestCase):
    """A state database that fails while the server runs is named to the owner, never to a LAN client."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name).resolve()
        support.configure(self.root)
        self.deck = s.deck_runtime()
        self.transport = httpx.ASGITransport(app=s.app)

    async def asyncTearDown(self):
        await self.deck.close()
        self.tmp.cleanup()

    async def test_the_owner_is_told_which_file_failed_and_a_lan_client_is_not(self):
        damage(self.root, 'model-deck.sqlite')
        async with httpx.AsyncClient(transport=self.transport, base_url='http://fixture:9410', headers={'Authorization': 'Bearer ' + support.API_KEY}) as owner:
            r = await owner.post('/bridge/model-deck/chats', json={'model': support.MODEL})
        self.assertEqual((r.status_code, r.json()['error']['code']), (503, 'state_unavailable'), r.text)
        self.assertTrue(r.json()['error']['message'].startswith(f"The state database {self.root / 'model-deck.sqlite'} cannot be used: file is not a database."))
        damage(self.root, 'guard.sqlite')
        async with httpx.AsyncClient(transport=self.transport, base_url='http://fixture:9292') as lan:
            r = await lan.post('/v1/chat/completions', json={'model': support.MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual((r.status_code, r.json()['error']['message']), (503, 'The machine connection is unavailable. Retry shortly.'))


if __name__ == '__main__':
    unittest.main()
