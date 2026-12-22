import asyncio
import json
import os
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from model_deck_orchestrator.store import Store
from model_deck_orchestrator.workspace import TaskError, scoped_file, plan_steps, github_url, git, command
from model_deck_orchestrator.service import Controller, create_app, listen_address


class StoreTests(unittest.TestCase):
    def test_encryption_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root)
            store.put('tasks', {'id': 'a' * 24, 'status': 'running', 'steps': [{'status': 'running'}], 'prompt': 'private source body'})
            store.event('a' * 24, 'test', 'private result body')
            store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            self.assertNotIn(b'private source body', (root / 'tasks.sqlite').read_bytes())
            self.assertNotIn(b'private result body', (root / 'tasks.sqlite').read_bytes())
            store.recover()
            self.assertEqual(store.get('tasks', 'a' * 24)['status'], 'interrupted')

    def test_paths_and_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'escape').symlink_to('/tmp')
            for name in ('../escape', '/etc/passwd', '.git/config', 'escape/file'):
                with self.assertRaises(TaskError):
                    scoped_file(root, name, write=True)
        for value in ('https://user:secret@github.com/a/b', 'https://localhost/a/b', 'https://github.com/a/../b', 'https://github.com/a/b?x=1'):
            with self.assertRaises(TaskError):
                github_url(value)
        task = {'id': 'first', 'title': 'Implement', 'goal': 'Implement the required behavior.', 'dependsOn': ['later'], 'files': ['result.py']}
        with self.assertRaises(TaskError):
            plan_steps([task])
        task['dependsOn'] = []
        self.assertEqual(plan_steps([task])[0]['status'], 'pending')

    def test_root_that_would_break_the_docker_mount_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'model-deck,readonly=false'
            with self.assertRaisesRegex(ValueError, 'Move the orchestrator directory'):
                Controller(root, {'sandboxImage': 'test'}, 'secret')
            self.assertFalse(root.exists())

    def test_listen_address_defaults_and_validation(self):
        self.assertEqual(listen_address({}), ('127.0.0.1', 9460))
        self.assertEqual(listen_address({'listen': {'port': 9461}}), ('127.0.0.1', 9461))
        for listen in ([], {'port': '9460'}, {'port': 0}, {'host': ''}):
            with self.assertRaisesRegex(ValueError, 'Set listen in config.json'):
                listen_address({'listen': listen})

    def test_startup_removes_only_old_agent_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, recent = root / 'sessions' / 'old', root / 'sessions' / 'recent'
            for home in (old, recent):
                home.mkdir(parents=True)
                (home / 'config.yaml').write_text('model: {}\n')
            month_ago = time.time() - 30 * 86400
            os.utime(old, (month_ago, month_ago))
            controller = Controller(root, {'sandboxImage': 'test'}, 'secret')
            asyncio.run(controller.http.aclose())
            self.assertFalse(old.exists())
            self.assertTrue((recent / 'config.yaml').exists())


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.controller = Controller(root, {'sandboxImage': 'test', 'guardUrl': 'http://127.0.0.1:9410', 'hermesPython': sys.executable, 'hermesSource': str(root)}, 'secret')
        (root / '.model-deck-revision').write_text('fixture')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.controller)), base_url='http://test', headers={'Authorization': 'Bearer secret'})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.controller.http.aclose()
        self.temp.cleanup()

    async def test_auth_and_request_validation(self):
        response = await self.client.get('/orchestration', headers={'Authorization': 'Bearer bad'})
        self.assertEqual(response.status_code, 401)
        response = await self.client.post('/orchestration/tasks', json={'prompt': 'test'})
        self.assertEqual(response.status_code, 409)
        response = await self.client.post('/orchestration/projects', json={'name': 'Secret', 'source': 'http://localhost/secret', 'testCommand': 'true'})
        self.assertEqual(response.status_code, 409)
        response = await self.client.post('/orchestration/tasks', json={'projectId': ['c' * 24], 'prompt': 'Implement the feature.'})
        self.assertEqual(response.status_code, 409)

    async def test_guidance_is_not_lost_to_running_snapshot(self):
        row = {'id': 'b' * 24, 'status': 'running', 'guidance': []}
        self.controller.store.put('tasks', row)
        response = await self.client.post('/orchestration/tasks/' + row['id'] + '/guidance', json={'message': 'Keep the API compatible.'})
        self.assertEqual(response.status_code, 200)
        self.controller.save(row, phase='implementing')
        self.assertEqual(self.controller.guidance(row['id']), 'Keep the API compatible.')

    async def test_stop_before_queued_coroutine_starts(self):
        ident = 'e' * 24
        self.controller.store.put('tasks', {'id': ident, 'status': 'queued', 'guidance': []})
        job = asyncio.create_task(asyncio.sleep(30))
        self.controller.jobs[ident] = job
        await self.controller.stop(ident)
        self.assertEqual(self.controller.store.get('tasks', ident)['status'], 'cancelled')

    def test_gpu_collision_and_loaded_requirement(self):
        models = [{'id': ident, 'machine': 'pc', 'status': 'loaded', 'context': 131072, 'capabilities': {'tools': True}, 'runtimeSettings': {'ninfer': {'device': device}}} for ident, device in [('planner', 0), ('worker', 0)]]
        with self.assertRaises(TaskError):
            Controller.check_team({'models': models, 'running': ['planner', 'worker']}, 'planner', ['worker'])
        models[1]['runtimeSettings']['ninfer']['device'] = 1
        Controller.check_team({'models': models, 'running': ['planner', 'worker']}, 'planner', ['worker'])
        with self.assertRaises(TaskError):
            Controller.check_team({'models': models, 'running': ['planner']}, 'planner', ['worker'])

    async def test_coding_graph_integrates_two_workers_and_requires_test_evidence(self):
        await self.run_coding_graph()

    async def test_failed_tests_get_one_correction_pass(self):
        await self.run_coding_graph(failures=1)

    async def test_persistently_failing_tests_never_complete(self):
        await self.run_coding_graph(failures=2)

    async def test_successful_patch_is_retained_when_sibling_fails(self):
        await self.run_coding_graph(worker_failure=True)

    async def test_dependent_steps_rotate_between_selected_workers(self):
        await self.run_coding_graph(sequential=True)

    async def test_new_guidance_invalidates_an_inflight_review(self):
        ident = 'f' * 24
        row = {'id': ident, 'coordinator': 'planner', 'guidance': []}
        self.controller.store.put('tasks', row)
        seen = []
        async def execute(*args):
            seen.append(args[-1])
            if len(seen) == 1:
                saved = self.controller.store.get('tasks', ident)
                saved['guidance'].append('Reject invalid player spawns.')
                self.controller.store.put('tasks', saved)
            return {'review': {'approved': len(seen) == 1, 'summary': 'Reviewed'}}
        self.controller.hermes.execute = execute
        reviewed, guidance = await self.controller.review_current(row, Path(self.temp.name), 'Review')
        self.assertEqual(seen, ['', 'Reject invalid player spawns.'])
        self.assertFalse(reviewed['review']['approved'])
        self.assertEqual(guidance, seen[-1])

    async def test_stop_during_preview_check_keeps_preview_stopped_after_restart(self):
        async def verify(url):
            await asyncio.sleep(30)
        self.controller.http.get = verify
        job = asyncio.create_task(self.run_coding_graph(preview=True))
        for _ in range(500):
            await asyncio.sleep(.01)
            if self.controller.previews.servers:
                break
        await asyncio.sleep(.05)
        self.assertEqual(self.controller.store.get('tasks', 'd' * 24)['status'], 'running')
        self.controller.jobs['d' * 24] = job
        await self.controller.stop('d' * 24)
        saved = self.controller.store.get('tasks', 'd' * 24)
        self.assertEqual(saved['status'], 'cancelled')
        self.assertEqual(saved['preview']['status'], 'stopped')
        self.assertFalse(self.controller.previews.servers)

    async def test_cleanup_without_docker_installed(self):
        with patch('model_deck_orchestrator.workspace.clean_env', return_value={'PATH': self.temp.name}):
            await self.controller.sandbox.cleanup()

    async def run_coding_graph(self, failures=0, worker_failure=False, sequential=False, preview=False):
        project_id, task_id = 'c' * 24, 'd' * 24
        repo = self.controller.project_path(project_id)
        repo.mkdir(parents=True)
        await command(['git', 'init', str(repo)])
        (repo / 'README.md').write_text('Fixture')
        await git(repo, 'add', '.')
        await git(repo, 'commit', '-m', 'Initial fixture')
        project = {'id': project_id, 'name': 'Fixture', 'source': 'local diagnostic', 'testCommand': 'python3 -m unittest', 'status': 'ready'}
        self.controller.store.put('projects', project)
        row = {'id': task_id, 'projectId': project_id, 'prompt': 'Implement two independent functions.', 'coordinator': 'planner', 'workers': ['one', 'two'], 'status': 'queued', 'steps': [], 'guidance': []}
        self.controller.store.put('tasks', row)
        models = [{'id': ident, 'status': 'loaded', 'context': 131072, 'capabilities': {'tools': True}} for ident in ['planner', 'one', 'two']]
        self.controller.fleet = AsyncMock(return_value={'models': models, 'running': ['planner', 'one', 'two']})
        seen = []
        async def execute(task, step, model, path, prompt, mode, guidance, **kwargs):
            if mode == 'plan':
                return {'steps': plan_steps([{'id': name, 'title': name, 'goal': 'Implement function ' + name, 'dependsOn': ['alpha'] if sequential and name == 'beta' else [], 'files': [name + '.py', *(['public/'] if preview and name == 'alpha' else [])]} for name in ('alpha', 'beta')]),
                        'summary': 'Two tasks', 'preview': {'directory': 'public', 'port': 20000} if preview else None}
            if mode == 'worker':
                seen.append(model)
                await asyncio.sleep(.01)
                if worker_failure and step == 'beta':
                    raise TaskError('Fixture output exhaustion')
                if preview and step == 'alpha':
                    (path / 'public').mkdir()
                    (path / 'public/index.html').write_text('<p>Preview</p>')
                (path / (kwargs['files'][0] if step.startswith('review-fix') else step + '.py')).write_text('value = 1\n')
                return {'summary': 'Implemented ' + step}
            return {'summary': 'Reviewed', 'review': {'approved': True, 'summary': 'The changes satisfy the request.'}}
        self.controller.hermes.execute = execute
        passed = {'command': project['testCommand'], 'exitCode': 0, 'output': 'Tests passed'}
        failed = {**passed, 'exitCode': 1, 'output': 'Required behavior failed'}
        self.controller.sandbox.run = AsyncMock(side_effect=[failed] * failures + [passed])
        await self.controller.run(row)
        if preview:
            return
        result = self.controller.detail(task_id)
        if worker_failure:
            self.assertEqual(result['task']['status'], 'blocked')
            self.assertIn('alpha.py', result['diff'])
            self.assertNotIn('beta.py', result['diff'])
            self.controller.sandbox.run.assert_not_awaited()
            return
        self.assertEqual(result['task']['status'], 'blocked' if failures == 2 else 'completed', result['task'].get('error'))
        self.assertEqual(self.controller.sandbox.run.await_count, 2 if failures else 1)
        self.assertEqual(set(seen), {'one', 'two'})
        self.assertIn('alpha.py', result['diff'])
        self.assertIn('beta.py', result['diff'])
        self.assertFalse((repo / 'alpha.py').exists())


if __name__ == '__main__':
    unittest.main()
