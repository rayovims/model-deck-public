import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from model_deck_orchestrator.engine import Hermes, output_budget
from model_deck_orchestrator.workspace import TaskError, plan_steps, check_scope, command, git, tool_path


class ScopeTests(unittest.IsolatedAsyncioTestCase):
    def test_parallel_scope_overlap_and_transitive_dependencies(self):
        def step(ident, files, deps):
            return {'id': ident, 'title': ident, 'goal': 'Implement this part.',
                    'files': files, 'dependsOn': deps}
        first = step('game', ['public/'], [])
        second = step('style', ['public/style.css'], [])
        with self.assertRaisesRegex(TaskError, 'Independent workers'):
            plan_steps([first, second])
        second['dependsOn'] = ['game']
        third = step('verify', ['public/index.html'], ['style'])
        self.assertEqual(len(plan_steps([first, second, third])), 3)
        for files in (None, ['../escape'], ['/tmp'], ['.'], ['a//b'], ['.git/config']):
            with self.assertRaises(TaskError):
                plan_steps([step('bad', files, [])])
        for ident in ('integration', 'result'):
            with self.assertRaisesRegex(TaskError, 'reserved'):
                plan_steps([step(ident, ['a.py'], [])])

    async def test_shell_scope_catches_deleted_and_untracked_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            await command(['git', 'init', str(root)])
            (root / 'protected.txt').write_text('Keep')
            await git(root, 'add', '.')
            await git(root, 'commit', '-m', 'Fixture')
            (root / 'protected.txt').unlink()
            with self.assertRaisesRegex(TaskError, 'protected.txt'):
                await check_scope(root, ['game/'])
            (root / 'protected.txt').write_text('Keep')
            (root / 'rogue.txt').write_text('Outside')
            with self.assertRaisesRegex(TaskError, 'rogue.txt'):
                await check_scope(root, ['game/'])
            (root / 'rogue.txt').unlink()
            (root / 'game').mkdir()
            await git(root, 'mv', 'protected.txt', 'game/protected.txt')
            with self.assertRaisesRegex(TaskError, 'protected.txt'):
                await check_scope(root, ['game/'])

    def test_tool_path_includes_the_services_git_and_docker(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ('git', 'docker'):
                tool = Path(directory) / name
                tool.write_text('#!/bin/sh\n')
                tool.chmod(0o755)
            with patch.dict(os.environ, {'PATH': directory}):
                self.assertEqual(tool_path(), directory + ':/usr/local/bin:/usr/bin:/bin')


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def run_fixture(self, completed):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / 'workspace'
            workspace.mkdir()
            script = root / 'fixture.py'
            script.write_text('''import json, sys
spec = json.loads(sys.stdin.readline())
assert spec['maxTokens'] == 32768
print(json.dumps({'kind': 'tool', 'name': 'model_deck_list_files', 'arguments': {}}), flush=True)
assert 'files' in json.loads(sys.stdin.readline())
def call(path):
    print(json.dumps({'kind': 'tool', 'name': 'model_deck_write_file', 'arguments': {'path': path, 'content': 'value = 1'}}), flush=True)
    return json.loads(sys.stdin.readline())
assert 'error' in call('unrelated.py')
assert call('game.py')['saved'] == 'game.py'
print(json.dumps({'kind': 'result', 'completed': ''' + repr(completed) + ''', 'summary': 'Done', 'apiCalls': 4, 'error': 'Response remained truncated after 4 continuation attempts'}), flush=True)
''')
            original = asyncio.create_subprocess_exec
            async def fixture(*args, **kwargs):
                return await original(sys.executable, str(script), **kwargs)
            events = []
            hermes = Hermes({'hermesSource': str(root), 'hermesPython': sys.executable,
                             'inferenceUrl': 'http://fixture'}, root, None,
                            lambda *args: events.append(args))
            with patch('model_deck_orchestrator.engine.asyncio.create_subprocess_exec', fixture):
                if completed:
                    result = await hermes.execute('task', 'game', 'model', workspace,
                                                  'Build game', 'worker', files=['game.py'])
                    self.assertEqual(result['summary'], 'Done')
                    self.assertTrue(any(e[1] == 'agent-result' for e in events))
                else:
                    with self.assertRaisesRegex(TaskError, 'Saved workspace changes are retained'):
                        await hermes.execute('task', 'game', 'model', workspace,
                                             'Build game', 'worker', files=['game.py'])
            self.assertFalse((workspace / 'unrelated.py').exists())
            self.assertTrue((workspace / 'game.py').exists())

    async def test_write_scope_and_budget_reach_runner(self):
        await self.run_fixture(True)

    async def test_exhausted_continuations_fail_with_actionable_error(self):
        await self.run_fixture(False)

    async def run_script(self, body, workspace_setup=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / 'workspace'
            workspace.mkdir()
            if workspace_setup:
                workspace_setup(workspace)
            script = root / 'fixture.py'
            script.write_text('import json, sys, time\nspec = json.loads(sys.stdin.readline())\n' + body)
            original = asyncio.create_subprocess_exec
            async def fixture(*args, **kwargs):
                return await original(sys.executable, str(script), **kwargs)
            hermes = Hermes({'hermesSource': str(root), 'hermesPython': sys.executable,
                             'inferenceUrl': 'http://fixture'}, root, None, lambda *args: None)
            with patch('model_deck_orchestrator.engine.asyncio.create_subprocess_exec', fixture):
                return await hermes.execute('task', 'plan', 'model', workspace, 'Plan', 'review')

    async def test_symlinked_guidance_is_read_without_aborting_the_turn(self):
        def setup(workspace):
            (workspace / 'AGENTS.md').write_text('Use tabs.')
            (workspace / 'CLAUDE.md').symlink_to('AGENTS.md')
        result = await self.run_script('''assert spec['instructions'].count('Use tabs.') == 2
print(json.dumps({'kind': 'tool', 'name': 'model_deck_review', 'arguments': {'approved': True, 'summary': 'Fine'}}), flush=True)
sys.stdin.readline()
print(json.dumps({'kind': 'result', 'completed': True, 'summary': 'Done'}), flush=True)
''', setup)
        self.assertTrue(result['review']['approved'])

    async def test_stray_output_and_time_limit_fail_with_task_errors(self):
        with self.assertRaisesRegex(TaskError, 'unsupported event'):
            await self.run_script('print("warning from a library", flush=True)\ntime.sleep(5)\n')
        original = asyncio.timeout
        with patch('model_deck_orchestrator.engine.asyncio.timeout', lambda _: original(.2)):
            with self.assertRaisesRegex(TaskError, '30-minute limit'):
                await self.run_script('time.sleep(5)\n')

    def test_output_budget_bounds(self):
        for value in (True, 0, 65536, '32768'):
            with self.assertRaises(TaskError):
                output_budget({'maxOutputTokens': value}, 'worker')
        self.assertEqual(output_budget({'maxOutputTokens': {'worker': 16384}}, 'worker'), 16384)
