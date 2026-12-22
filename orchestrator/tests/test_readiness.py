import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from model_deck_orchestrator.service import Controller
from model_deck_orchestrator.workspace import TaskError


class WakeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.c = Controller(root, {'sandboxImage': 'fixture', 'guardUrl': 'http://fixture',
            'hermesPython': sys.executable, 'hermesSource': str(root),
            'hostCommandsEnabled': True, 'hostMachine': 'main'}, 'test-key')
        (root / '.model-deck-revision').write_text('fixture')
        self.project = await self.c.import_project({'kind': 'assistant', 'name': 'Wake diagnostic'})
        self.state = {'residentModels': True, 'running': ['brain', 'unrelated'], 'operations': [], 'models': [
            {'id': ident, 'machine': pc, 'nodes': 1, 'status': 'loaded' if ident in ('brain', 'unrelated') else 'offline',
             'context': 131072, 'capabilities': {'tools': True}, 'name': ident}
            for ident, pc in [('brain', 'main'), ('fast', 'workstation'), ('fast-two', 'workstation'), ('unrelated', 'other')]],
            'machines': [{'id': 'main', 'label': 'Coordinator computer', 'online': True},
                         {'id': 'workstation', 'label': 'Workstation', 'online': False, 'power': {'control': True, 'state': 'asleep'}},
                         {'id': 'other', 'label': 'Other computer', 'online': True, 'power': {'control': True, 'state': 'awake'}}]}
        self.actions = []
        self.mode = 'normal'
        self.hide_sleeping = False
        self.catalog_lag = 0
        async def guard(request):
            self.assertEqual(request.headers['Authorization'], 'Bearer test-key')
            if request.method == 'GET':
                state = copy.deepcopy(self.state)
                if self.hide_sleeping and (not state['machines'][1]['online'] or self.catalog_lag > 0):
                    state['models'] = [m for m in state['models'] if m['machine'] != 'workstation']
                    if state['machines'][1]['online']:
                        self.catalog_lag -= 1
                return httpx.Response(200, json=state)
            path = request.url.path.removeprefix('/bridge/model-deck/')
            body = json.loads(request.content)
            self.actions.append((path, body))
            if self.mode == 'null-answer':
                return httpx.Response(200, content=b'null')
            if path == 'machines/workstation/wake':
                pc = self.state['machines'][1]
                if self.mode == 'no-wake':
                    pc['power'].update(state='asleep', note='No response')
                elif self.mode == 'waiting':
                    pc['power']['state'] = 'waking'
                else:
                    pc.update(online=True)
                    pc['power']['state'] = 'awake'
                if self.mode == 'locked-after-wake':
                    self.state['locked'] = True
                return httpx.Response(200, json={'power': pc['power']})
            self.assertEqual(path, 'models/load')
            if self.mode == 'memory':
                return httpx.Response(409, json={'error': {'message': 'Not enough memory'}, 'memoryChoice': {'token': 'never-auto-approve'}})
            ident = body['model']
            operation = {'id': ident + '-load', 'status': 'completed'}
            if self.mode == 'load-fails':
                operation.update(status='failed', error='Fixture load failure.')
            elif self.mode == 'load-waits':
                operation['status'] = 'running'
            elif self.mode == 'load-unlisted':
                pass
            else:
                self.state['running'].append(ident)
                next(m for m in self.state['models'] if m['id'] == ident)['status'] = 'loaded'
            self.state['operations'].append(operation)
            return httpx.Response(202, json=operation)
        await self.c.http.aclose()
        self.c.http = httpx.AsyncClient(transport=httpx.MockTransport(guard))
        self.c.hermes.execute = AsyncMock(return_value={'summary': 'Diagnostic reply'})
        self.c.readiness.interval = .001
        self.c.readiness.wake_timeout = .2
        self.c.readiness.load_timeout = .2

    async def asyncTearDown(self):
        jobs = list(self.c.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await self.c.http.aclose()
        self.temp.cleanup()

    def request(self, model='fast', wake=True, ident='1'):
        return {'id': ident * 24, 'projectId': self.project['id'], 'coordinator': model,
                'prompt': 'Wake diagnostic', 'wakeSleeping': wake}

    async def finish(self, row):
        job = self.c.jobs.get(row['id'])
        if job:
            await job
        await asyncio.sleep(0)
        return self.c.detail(row['id'])['task']

    async def test_opt_out_and_unrelated_sleeping_computers(self):
        with self.assertRaisesRegex(TaskError, 'Workstation is asleep'):
            await self.c.create(self.request(wake=False))
        with self.assertRaises(TaskError):
            await self.c.create(self.request(wake='true'))
        for ident, wake in [('2', False), ('3', True)]:
            row = await self.finish(await self.c.create(self.request('brain', wake, ident)))
            self.assertEqual(row['status'], 'completed')
        self.assertEqual(self.actions, [])

    async def test_wake_load_and_duplicate_send_then_followup_inherits_choice(self):
        request = self.request()
        a, b = await asyncio.gather(self.c.create(request), self.c.create(request))
        result = await self.finish(a)
        self.assertEqual(a['id'], b['id'])
        self.assertEqual(result['status'], 'completed', result.get('error'))
        self.assertEqual(self.actions, [('machines/workstation/wake', {}), ('models/load', {'model': 'fast'})])
        self.assertIn('unrelated', self.state['running'])
        self.c.hermes.execute.assert_awaited_once()
        self.state['machines'][1].update(online=False)
        self.state['machines'][1]['power']['state'] = 'asleep'
        result = await self.finish(await self.c.create({'id': '4' * 24, 'conversationId': a['id'], 'prompt': 'Another question'}))
        self.assertTrue(result['wakeSleeping'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(len([a for a in self.actions if a[0].endswith('/wake')]), 2)
        # An explicit unchecked option overrides the saved preference.
        result = await self.finish(await self.c.create({'id': '5' * 24, 'conversationId': a['id'], 'prompt': 'Stay awake?', 'wakeSleeping': False}))
        self.assertFalse(result['wakeSleeping'])

    async def test_team_wakes_shared_machine_once_and_loads_only_selected_models(self):
        row = {'id': '6' * 24, 'coordinator': 'brain', 'workers': ['fast', 'fast-two'],
               'wakeSleeping': True, 'guidance': [], 'status': 'queued'}
        await self.c.readiness.prepare(row)
        self.assertEqual(self.actions, [('machines/workstation/wake', {}), ('models/load', {'model': 'fast'}), ('models/load', {'model': 'fast-two'})])
        self.assertEqual(row['preparation'], '')

    async def test_failed_wake_load_and_memory_never_start_an_agent(self):
        for mode, error in [('no-wake', 'did not wake'), ('load-fails', 'Model preparation failed'), ('memory', 'needs more memory')]:
            with self.subTest(mode=mode):
                self.mode = mode
                self.state['machines'][1].update(online=False, power={'control': True, 'state': 'asleep'})
                row = await self.finish(await self.c.create(self.request(ident=str(len(self.actions) + 1))))
                self.assertEqual(row['status'], 'blocked')
                self.assertIn(error, row['error'])
                self.c.hermes.execute.assert_not_awaited()
        self.assertTrue(all('unload' not in path and 'unloadChoice' not in body for path, body in self.actions))

    async def test_stop_during_wake_and_ready_model_does_not_wait_for_it(self):
        self.mode = 'waiting'
        row = await self.c.create(self.request())
        await asyncio.sleep(.01)
        ready = await self.finish(await self.c.create(self.request('brain', True, '2')))
        self.assertEqual(ready['status'], 'completed')
        await self.c.stop(row['id'])
        self.assertEqual(self.c.detail(row['id'])['task']['status'], 'cancelled')
        self.assertEqual(self.actions, [('machines/workstation/wake', {})])
        self.assertEqual(self.c.hermes.execute.await_count, 1)

    async def test_locked_offline_and_disabled_power_fail_closed(self):
        self.state['locked'] = True
        with self.assertRaises(TaskError):
            await self.c.create(self.request())
        self.state['locked'] = False
        self.state['machines'][1]['power']['control'] = False
        with self.assertRaisesRegex(TaskError, 'cannot be woken by Model Deck'):
            await self.c.create(self.request())
        self.state['machines'][1]['power']['state'] = 'awake'
        with self.assertRaisesRegex(TaskError, 'not ready'):
            await self.c.create(self.request())
        self.assertEqual(self.actions, [])

    async def test_wake_timeout_and_reservation_after_wake_do_not_start_inference(self):
        self.mode = 'waiting'
        self.c.readiness.wake_timeout = 0
        row = await self.finish(await self.c.create(self.request()))
        self.assertIn('did not wake', row['error'])
        self.state['machines'][1]['power']['state'] = 'asleep'
        self.mode = 'locked-after-wake'
        row = await self.finish(await self.c.create(self.request(ident='2')))
        self.assertIn('reservation', row['error'])
        self.c.hermes.execute.assert_not_awaited()
        self.assertFalse(any(path == 'models/load' for path, _ in self.actions))

    async def test_completed_load_that_never_appears_fails_before_the_load_timeout(self):
        self.mode = 'load-unlisted'
        self.c.readiness.load_timeout = 60
        self.c.readiness.settle_timeout = .02
        row = await asyncio.wait_for(self.finish(await self.c.create(self.request())), 5)
        self.assertIn('does not list it as loaded', row['error'])
        self.c.hermes.execute.assert_not_awaited()
        self.assertEqual(len([path for path, _ in self.actions if path == 'models/load']), 1)

    async def test_non_object_server_answers_are_task_errors(self):
        self.mode = 'null-answer'
        row = await self.finish(await self.c.create(self.request()))
        self.assertIn('The Model Deck server answered unexpectedly', row['error'])
        self.c.hermes.execute.assert_not_awaited()
        self.state = ['not', 'an', 'object']
        with self.assertRaisesRegex(TaskError, 'answered unexpectedly'):
            await self.c.fleet()

    async def test_load_timeout_is_visible_and_does_not_repeat_the_load(self):
        self.mode = 'load-waits'
        self.c.readiness.load_timeout = .01
        row = await self.finish(await self.c.create(self.request()))
        self.assertIn('timed out', row['error'])
        self.c.hermes.execute.assert_not_awaited()
        self.assertEqual(len([path for path, _ in self.actions if path == 'models/load']), 1)

    async def test_sleeping_catalog_survives_restart_and_waits_for_live_model_after_wake(self):
        pc = self.state['machines'][1]
        pc.update(online=True, power={'control': True, 'state': 'awake'})
        await self.c.fleet()
        self.assertTrue(self.c.store.get('catalog', 'models'))
        pc.update(online=False, power={'control': True, 'state': 'asleep'})
        self.hide_sleeping = True
        self.c.sleeping_models = []
        fleet = await self.c.fleet()
        cached = next(m for m in fleet['models'] if m['id'] == 'fast')
        self.assertTrue(cached['sleepingCatalog'])
        self.assertEqual(cached['status'], 'offline')
        self.assertIn('fast', [m['id'] for m in self.c.index()['sleepingModels']])
        self.catalog_lag = 3
        result = await self.finish(await self.c.create(self.request()))
        self.assertEqual(result['status'], 'completed', result.get('error'))
        self.assertEqual(self.actions, [('machines/workstation/wake', {}), ('models/load', {'model': 'fast'})])
        self.assertEqual(self.c.index()['sleepingModels'], [])
        self.state['models'] = [m for m in self.state['models'] if m['id'] != 'fast-two']
        await self.c.fleet()
        self.assertNotIn('fast-two', [m['id'] for m in self.c.store.get('catalog', 'models')['models']])
