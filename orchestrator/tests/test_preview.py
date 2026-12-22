import socket
import tempfile
import unittest
from pathlib import Path

import httpx

from model_deck_orchestrator.preview import Previews
from model_deck_orchestrator.workspace import TaskError, command, git


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_survives_tool_workspace_and_service_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'repo'
            await command(['git', 'init', str(repo)])
            public = repo / 'public'
            public.mkdir()
            (public / 'index.html').write_text('<canvas>Pac-Man fixture</canvas>')
            (public / '.env').write_text('secret')
            (public / 'manifest.json').write_text('{"name":"fixture"}')
            await git(repo, 'add', '.')
            await git(repo, 'commit', '-m', 'Fixture')
            (public / 'untracked.js').write_text('private')
            busy = socket.socket()
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            port = busy.getsockname()[1]
            previews = Previews(root / 'previews')
            try:
                info = await previews.start('task', repo, {'directory': 'public', 'port': port})
                self.assertGreater(info['port'], port)
                (public / 'index.html').unlink()
                async with httpx.AsyncClient() as client:
                    response = await client.get(info['url'])
                    self.assertIn('Pac-Man', response.text)
                    for path in ('.env', '.git/config', 'untracked.js', '../README.md'):
                        self.assertEqual((await client.get(info['url'] + path)).status_code, 404)
                    self.assertEqual((await client.get(info['url'], headers={'Host': 'attacker.example'})).status_code, 403)
                await previews.close()
                restored = previews.restore('task', info)
                self.assertEqual(restored['port'], info['port'])
                async with httpx.AsyncClient() as client:
                    self.assertEqual((await client.get(restored['url'])).status_code, 200)
                    self.assertEqual((await client.get(restored['url'] + 'manifest.json')).json(), {'name': 'fixture'})
            finally:
                busy.close()
                await previews.close()

    async def test_symlinks_cannot_escape_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            await command(['git', 'init', str(root)])
            (root / 'public').mkdir()
            (root / 'secret.html').write_text('Private')
            (root / 'public/index.html').symlink_to('../secret.html')
            await git(root, 'add', '.')
            await git(root, 'commit', '-m', 'Fixture')
            with self.assertRaisesRegex(TaskError, 'Symbolic links'):
                await Previews(root / 'previews').start('task', root, {'directory': 'public', 'port': 5090})
