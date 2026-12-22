import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from model_deck_orchestrator.assistant import history_for
from model_deck_orchestrator.host import Host
from model_deck_orchestrator.service import Controller
from model_deck_orchestrator.workspace import TaskError


class HostTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_owner_command_scopes_environment_and_reports_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            allowed = AsyncMock()
            host = Host({'hostCommandsEnabled': True, 'hostMachine': 'fixture'}, allowed)
            with patch.dict(os.environ, {'MODEL_DECK_API_KEY': 'never-pass-this'}):
                result = await host.run(Path(directory), {'command': 'printf general-assistant > result.txt; printf "%s" "${MODEL_DECK_API_KEY-absent}"'})
            self.assertEqual(result['exitCode'], 0)
            self.assertEqual(result['output'], 'absent')
            self.assertEqual((Path(directory) / 'result.txt').read_text(), 'general-assistant')
            self.assertTrue(result['computer']['hostname'])
            self.assertEqual(result['computer']['machine'], 'fixture')
            allowed.assert_awaited_once()

    async def test_host_requires_enablement_and_admission_and_cancels_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host = Host({}, AsyncMock())
            with self.assertRaises(TaskError):
                await host.run(root, {'command': 'true'})
            host.config['hostCommandsEnabled'] = True
            host.check_access = AsyncMock(side_effect=TaskError('Reserved'))
            with self.assertRaisesRegex(TaskError, 'Reserved'):
                await host.run(root, {'command': 'touch forbidden'})
            self.assertFalse((root / 'forbidden').exists())
            host.check_access = AsyncMock()
            result = await host.run(root, {'command': 'printf partial-output; sleep 20', 'timeoutSeconds': 1})
            self.assertEqual(result['exitCode'], 124)
            self.assertTrue(result['output'].startswith('partial-output'))


class AssistantTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.c = Controller(root, {'sandboxImage': 'fixture', 'guardUrl': 'http://fixture',
            'hermesPython': sys.executable, 'hermesSource': str(root),
            'hostCommandsEnabled': True, 'hostMachine': 'fixture'}, 'key')
        (root / '.model-deck-revision').write_text('fixture')
        self.c.fleet = AsyncMock(return_value={'running': ['model'], 'models': [
            {'id': 'model', 'status': 'loaded', 'context': 131072, 'capabilities': {'tools': True}}]})
        self.project = await self.c.import_project({'kind': 'assistant', 'name': 'General assistant'})

    async def asyncTearDown(self):
        jobs = list(self.c.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await self.c.http.aclose()
        self.temp.cleanup()

    async def test_two_turns_retain_history_and_reconnect_does_not_repeat_commands(self):
        calls = []
        async def execute(*args, **kwargs):
            calls.append((args, kwargs))
            kwargs['on_text']('Streaming reply')
            return {'summary': 'I am on the fixture computer.'}
        self.c.hermes.execute = execute
        first = {'id': '1' * 24, 'projectId': self.project['id'], 'coordinator': 'model', 'prompt': 'Hi'}
        a, b = await asyncio.gather(self.c.create(first), self.c.create(first))
        self.assertEqual(a['id'], b['id'])
        if a['id'] in self.c.jobs:
            await self.c.jobs[a['id']]
        await asyncio.sleep(0)
        self.assertEqual(len(calls), 1)
        again = await self.c.create(first)
        self.assertEqual(again['status'], 'completed')
        second = {'id': '2' * 24, 'conversationId': a['id'], 'prompt': 'What did I just say?'}
        await self.c.create(second)
        await self.c.jobs[a['id']]
        await asyncio.sleep(0)
        self.assertEqual(calls[1][1]['history'][0], {'role': 'user', 'content': 'Hi'})
        self.assertIs(calls[1][1]['host'], self.c.assistant.host)
        self.assertEqual(self.c.detail(a['id'])['task']['status'], 'completed')
        self.assertEqual(len(self.c.detail(a['id'])['task']['messages']), 4)
        with self.assertRaises(TaskError):
            await self.c.create({**second, 'prompt': 'Changed duplicate'})

    async def test_stop_preserves_conversation_and_restart_marks_partial_reply(self):
        self.c.hermes.execute = AsyncMock(side_effect=lambda *args, **kwargs: asyncio.sleep(30))
        async def slow(*args, **kwargs):
            kwargs['on_text']('Partial reply')
            await asyncio.sleep(30)
        self.c.hermes.execute = slow
        row = await self.c.create({'id': '3' * 24, 'projectId': self.project['id'], 'coordinator': 'model', 'prompt': 'Inspect this computer.'})
        await asyncio.sleep(.02)
        await self.c.stop(row['id'])
        saved = self.c.detail(row['id'])['task']
        self.assertEqual(saved['status'], 'cancelled')
        self.assertEqual(saved['messages'][-1]['content'], 'Partial reply')
        saved['status'] = 'running'
        saved['messages'][-1]['status'] = 'running'
        self.c.store.put('tasks', saved)
        self.c.store.recover()
        self.assertEqual(self.c.detail(row['id'])['task']['messages'][-1]['status'], 'interrupted')

    def test_history_budget_keeps_recent_messages(self):
        messages = [{'role': 'user', 'content': str(i) * 1000, 'status': 'completed'} for i in range(40)]
        history = history_for(messages)
        self.assertLessEqual(len(history), 20)
        self.assertEqual(history[-1]['content'], messages[-1]['content'])


if __name__ == '__main__':
    unittest.main()
