"""The job queue against pretend machines: each is a folder with the real runner in it and a llama-swap that answers
from the test. Nothing here opens an SSH connection."""
import asyncio
import json
import sys
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import API_KEY, Conflict, HEAD, MAC, PAIR, PARTNER, PC, s
from helpers.deck_jobs import PROGRAMS
from model_deck_server import job_files, jobs as queue, placement

LINUX = {'id': 'mini', 'name': 'Mini PC', 'label': 'Mini', 'kind': 'linux-pc', 'role': 'standalone', 'ssh': 'owner@192.0.2.40',
         'swapUrl': 'http://192.0.2.40:9293', 'python': '/usr/bin/python3', 'home': '/home/owner', 'models': '/home/owner/model-deck/models'}
QWEN, GEMMA = 'deck-' + 'a' * 16, 'deck-' + 'b' * 16
HOSTS = {'192.0.2.40': 'mini', '192.0.2.21': 'm3-ultra', '192.0.2.30': 'dual-5090'}


class Stand(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        support.configure(self.root, machines=[HEAD, PARTNER, MAC, LINUX, PC], groups=[PAIR], resident=True)
        self.loaded = {'head': set(), 'mini': set(), 'm3-ultra': set(), 'dual-5090': set()}
        self.away, self.unloads, self.loads = {'dual-5090'}, [], []
        self.sizes = {QWEN: 22, GEMMA: 20}
        self.runtime = s.Runtime()
        # Each machine's runner lives in this test's folder, so an installation writes there and nowhere else.
        self.patches = [patch.object(s, 'RT', self.runtime), patch.object(queue, 'RELOAD_AFTER', 0.2),
                        patch.object(queue.registry, 'runner', lambda record: self.script(record['id']))]
        for p in self.patches: p.start()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(self.upstream))
        self.open()

    def open(self):
        """The server's Model Deck over this test's folder, as a start of the server builds it."""
        s.RT.deck = None
        self.deck = s.deck_runtime()
        for ident, name, machine in ((QWEN, 'Qwen', 'mini'), (GEMMA, 'Gemma', 'm3-ultra')):
            self.deck.db.put('profiles', ident, {'id': ident, 'name': name, 'engine': 'llama.cpp' if machine == 'mini' else 'mlx', 'machine': machine,
                                                 'profile': {'context': 4096, 'nodes': 1, 'memoryGiB': self.sizes[ident]}})
        self.jobs = self.deck.jobs
        self.jobs.runner_argv = self.argv
        self.settle()
        for name, value in (('machine_helper', self.helper), ('disk_state', AsyncMock(return_value=[
                {'id': m['id'], 'online': m['id'] not in self.away, 'free': 500 * 2**30, 'total': 1000 * 2**30} for m in s.FLEET.machines]))):
            p = patch.object(self.deck, name, value)
            p.start()
            self.patches.append(p)
        for name, value in (('telemetry', AsyncMock(return_value=[])), ('clear_other_domain', AsyncMock())):
            p = patch.object(s, name, value)
            p.start()
            self.patches.append(p)

    async def asyncTearDown(self):
        for job in list(self.jobs.rows.values()):
            if job['status'] in queue.OPEN and job['machine']:
                await queue.call(self.argv(job['machine'], self.script(job['machine']), 'stop', job['id']))
        for _ in range(100):
            alive = [p for p in self.root.glob('machines/*/jobs/*/state.json') if json.loads(p.read_text())['status'] in ('starting', 'running')]
            if not alive: break
            await asyncio.sleep(.1)
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    # ---------- The pretend machines ----------

    def script(self, machine):
        return str(self.root / 'machines' / machine / 'deck_jobs.py')

    def argv(self, machine, *args):
        """What would travel over SSH runs here, in the machine's own folder."""
        if machine in self.away: return [sys.executable, '-c', 'raise SystemExit(255)']
        return [sys.executable, *args]

    def used(self, machine):
        return sum(self.sizes.get(m, 0) for m in self.loaded[machine])

    def reading(self, machine):
        if machine in self.away: return {'online': False}
        if machine == 'm3-ultra': return {'online': True, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 200.0 - self.used(machine), 'gpuUtilization': 0}
        card = {'index': 0, 'name': 'NVIDIA GeForce RTX 5090', 'memoryTotalGiB': 31.8, 'memoryUsedGiB': .5 + self.used(machine), 'utilization': 0,
                'temperature': 40, 'powerWatts': 20}
        return {'online': True, 'gpus': [card], 'systemMemoryTotalGiB': 60.0, 'systemMemoryAvailableGiB': 40.0,
                'memoryTotalGiB': 91.8, 'memoryAvailableGiB': 71.3 - self.used(machine)}

    async def helper(self, machine, *args, **kwargs):
        if machine in self.away: raise Conflict('not answering')
        return self.reading(machine)

    def settle(self):
        """The machines' readings as they are now, and none due while a test runs."""
        for machine in ('mini', 'm3-ultra', 'dual-5090'):
            s.RT.standalone[machine] = {'reading': self.reading(machine), 'at': time.time(), 'due': time.time() + 3600, 'task': None}

    def upstream(self, req):
        machine = HOSTS.get(req.url.host, 'head')
        if machine in self.away: raise httpx.ConnectError('away')
        path = req.url.path
        if path == '/running': return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in sorted(self.loaded[machine])]})
        if path == '/v1/models': return httpx.Response(200, json={'data': [{'id': m, 'name': m} for m, p in self.deck.profiles().items() if p['machine'] == machine]})
        if path.startswith('/api/models/unload/'):
            self.unloads.append(path.rsplit('/', 1)[1])
            self.loaded[machine].discard(self.unloads[-1])
            return httpx.Response(200, json={})
        if path.startswith('/upstream/'):
            self.loads.append(path.split('/')[2])
            self.loaded[machine].add(self.loads[-1])
            return httpx.Response(200, json={'data': [{'id': self.loads[-1]}]})
        if path == '/v1/chat/completions': return httpx.Response(200, json={'choices': []})
        if path == '/api/ps': return httpx.Response(200, json={'models': []})
        raise AssertionError((req.method, str(req.url)))

    # ---------- What a test does ----------

    async def owner(self, method, path, body=None, content=None, status=200):
        transport = httpx.ASGITransport(app=s.app, client=('127.0.0.1', 1))
        port = s.SETTINGS['api']['port']
        async with httpx.AsyncClient(transport=transport, base_url=f'http://127.0.0.1:{port}') as client:
            reply = await client.request(method, '/bridge/ownlight/' + path, json=body, content=content, headers={'Authorization': 'Bearer ' + API_KEY})
        self.assertEqual(reply.status_code, status, reply.text[:400])
        return reply.json() if reply.headers['content-type'].startswith('application/json') else reply.content

    async def send(self, command='echo hello > out.txt', files=(), **values):
        files = dict(files)
        body = {'name': 'Tower', 'kind': 'command', 'command': command, 'from': {'computer': 'Desk', 'folder': '/work/tower', 'agent': ''},
                'files': [{'path': p, 'size': len(b)} for p, b in files.items()], **values}
        job = await self.owner('POST', 'jobs', body)
        for path, data in files.items():
            await self.owner('PUT', f"jobs/{job['id']}/files/{urllib.parse.quote(path)}", content=data)
        return await self.owner('POST', f"jobs/{job['id']}/send") if files else job

    async def until(self, ident, *statuses, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            self.settle()
            self.jobs.tick()
            job = self.jobs.rows[ident]
            if job['status'] in statuses: return self.jobs.public(job)
            await asyncio.sleep(.05)
        self.fail(f"{job['status']} and not {statuses}: {job['reason']}\n{self.jobs.files.log(ident)}")

    def only(self, *machines):
        for m in ('mini', 'm3-ultra', 'dual-5090'):
            self.jobs.choices[m] = {'enabled': m in machines}


class JobTests(Stand):
    async def test_a_folder_goes_out_and_what_the_program_wrote_comes_back(self):
        files = {'in put/größe #1 100%.txt': b'x' * 100_000, 'leer.txt': b''}
        job = await self.send('tr x y < "in put/größe #1 100%.txt" > result.txt; mkdir -p deep/er; echo 1 > deep/er/a', files)
        self.assertEqual((job['status'], job['position'], job['files']), ('waiting', 1, {'count': 2, 'bytes': 100_000}))
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['machine'], done['slot'], done['resultFiles']['count']), ('done', done['machine'], 'processor', 2), done)
        found = await self.owner('GET', 'jobs/' + job['id'])
        self.assertEqual({r['path'] for r in found['results']}, {'result.txt', 'deep/er/a'})
        self.assertEqual(await self.owner('GET', f"jobs/{job['id']}/results/result.txt"), b'y' * 100_000)
        await self.owner('GET', f"jobs/{job['id']}/results/in%20put/other", status=404)
        self.assertFalse(found['delivered'])
        self.assertTrue((await self.owner('POST', f"jobs/{job['id']}/received", {'count': 2}))['delivered'])

    async def test_the_server_installs_the_runner_and_replaces_an_older_one(self):
        self.only('m3-ultra')
        old = Path(self.script('m3-ultra'))
        old.parent.mkdir(parents=True)
        old.write_text(self.jobs.runner.decode() + '\n# older\n')
        job = await self.send()
        await self.until(job['id'], 'done')
        self.assertEqual(old.read_bytes(), self.jobs.runner)

    async def test_a_render_beside_a_model_leaves_it_answering_and_keeps_others_from_loading(self):
        self.only('mini')
        self.sizes[QWEN] = 12
        self.loaded['mini'] = {QWEN}
        other = 'deck-' + 'c' * 16
        self.deck.db.put('profiles', other, {'id': other, 'name': 'Other', 'engine': 'llama.cpp', 'machine': 'mini', 'profile': {'context': 4096, 'nodes': 1, 'memoryGiB': 4}})
        job = await self.send('sleep 30', needs={'card': 'nvidia', 'cardMemoryGiB': 8})
        await self.until(job['id'], 'running')
        await support.read_fleet()
        ident, _ = await s.enter_request(QWEN)
        self.assertFalse(s.RT.requests[ident]['cold'])
        await s.finish_request(ident)
        began = time.time()
        with self.assertRaisesRegex(Conflict, 'Mini is running a job'):
            await s.enter_request(other)
        with self.assertRaisesRegex(Conflict, 'Mini is running a job'):
            await self.deck.start_control('load', {'model': other})
        self.assertLess(time.time() - began, 2)
        self.assertEqual(self.unloads, [])
        await self.owner('POST', f"jobs/{job['id']}/stop")
        self.assertEqual((await self.until(job['id'], 'stopped', 'done', 'failed'))['status'], 'stopped')
        ident, _ = await s.enter_request(other)
        await s.finish_request(ident)

    async def test_a_model_in_the_way_is_unloaded_for_the_job_and_loaded_again(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        job = await self.send('echo x > x', needs={'card': 'any', 'cardMemoryGiB': 24})
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['unloaded'], self.unloads), ('done', 'Qwen', [QWEN]), done)
        for _ in range(200):
            self.settle(); self.jobs.tick()
            if self.loaded['mini'] and not self.jobs.displaced: break
            await asyncio.sleep(.05)
        self.assertEqual((self.loaded['mini'], self.jobs.displaced), ({QWEN}, {}))

    async def test_models_are_named_without_their_remarks(self):
        with patch.object(self.deck, 'model_names', lambda models: ['Qwen 4 35B NVFP4 (Basalt, RTX 5090)', 'GLM (paired) Air', '(probe)']):
            self.assertEqual(self.jobs.titles([]), ['Qwen 4 35B NVFP4', 'GLM (paired) Air', '(probe)'])

    async def test_a_model_that_answers_or_just_did_is_not_unloaded(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        await support.read_fleet()
        ident, _ = await s.enter_request(QWEN)
        job = await self.send('true', needs={'card': 'any', 'cardMemoryGiB': 24})
        for _ in range(60):
            self.settle(); self.jobs.tick(); await asyncio.sleep(.05)
        self.assertEqual(self.jobs.public(self.jobs.rows[job['id']])['reason'], 'Qwen is answering on Mini.')
        await s.finish_request(ident)
        for _ in range(20):
            self.jobs.tick(); await asyncio.sleep(.05)
        self.assertEqual(self.jobs.rows[job['id']]['reason'], 'Qwen on Mini answered less than two minutes ago.')
        self.assertEqual(self.unloads, [])
        self.jobs.used.clear()
        self.deck.db.put('settings', 'resident:' + QWEN, {'lastUsed': 0})
        await self.until(job['id'], 'done')

    async def test_a_restart_follows_a_running_job_and_holds_its_machine_from_the_start(self):
        self.only('mini')
        job = await self.send('echo begun; while [ ! -e go ]; do sleep .1; done; echo ended > out.txt', needs={'card': 'any'})
        await self.until(job['id'], 'running')
        await self.deck.close()
        s.RT.requests.clear()
        self.open()
        with self.assertRaisesRegex(Conflict, 'Mini is running a job'):
            await s.enter_request(QWEN)
        self.assertEqual(self.jobs.rows[job['id']]['status'], 'running')
        (self.root / 'machines/mini/jobs' / job['id'] / 'work/go').touch()
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['attempt']), ('done', 1), done)
        self.assertIn('begun', self.jobs.files.log(job['id']))

    async def test_a_machine_out_of_sight_stays_held_and_its_job_goes_on(self):
        self.only('mini')
        job = await self.send('sleep 1; echo x > x', needs={'card': 'any'})
        await self.until(job['id'], 'running')
        self.away.add('mini')
        for _ in range(80):
            self.jobs.tick(); await asyncio.sleep(.05)
            if self.jobs.rows[job['id']]['reason']: break
        self.assertEqual(self.jobs.rows[job['id']]['reason'], 'Mini is not answering. Trying again.')
        self.assertIsNotNone(self.jobs.holder('mini'))
        self.away.discard('mini')
        self.assertEqual((await self.until(job['id'], 'done', 'failed'))['status'], 'done')

    async def test_a_command_that_failed_says_so_and_runs_again(self):
        self.only('mini')
        job = await self.send('test -e fixed || exit 3', {'a.txt': b'a'})
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['reason'], done['canRunAgain']),
                         ('failed', 'The program ended with exit code 3.', True))
        again = await self.owner('POST', f"jobs/{job['id']}/again")
        self.assertEqual((again['againOf'], again['status'], again['from']['folder']), (job['id'], 'waiting', '/work/tower'))
        await self.until(again['id'], 'failed')

    async def test_a_command_whose_runner_was_killed_says_so_and_its_program_is_ended(self):
        self.only('mini')
        job = await self.send('echo $$ > pid; echo begun; while [ ! -e go ]; do sleep .1; done; kill -9 $PPID; sleep 60')
        await self.until(job['id'], 'running')
        place = self.root / 'machines/mini/jobs' / job['id']
        for _ in range(200):
            state = json.loads((place / 'state.json').read_text()) if (place / 'state.json').exists() else {}
            if (place / 'work/pid').exists() and (place / 'work/pid').read_text().strip() and 'program' in state: break
            await asyncio.sleep(.05)
        program = state['program']['pid']
        (place / 'work/go').touch()
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['reason']), ('failed', 'Mini restarted or ended the job while it ran. Run it again.'))
        self.assertIn('begun', self.jobs.files.log(job['id']))
        for _ in range(100):
            self.jobs.tick(); await asyncio.sleep(.05)
            if not place.exists(): break
        self.assertFalse(place.exists())
        self.assertNotIn(str(program), (await queue.call(['ps', '-Ao', 'pid']))[1].decode().split())

    async def test_a_render_whose_runner_was_killed_goes_on_from_its_missing_frames(self):
        self.only('mini')
        job = await self.send('true')
        await self.until(job['id'], 'done')
        states = iter([{'status': 'lost', 'error': 'This machine restarted.', 'results': [], 'log': 'half', 'logSize': 4, 'logNext': 4}])
        row = {**self.jobs.rows[job['id']], 'kind': 'blender', 'status': 'running', 'outcome': None}
        async def ask(machine, command, *args, **kwargs): return next(states)
        with patch.object(self.jobs, 'ask', ask), self.assertRaises(queue.Moved) as moved:
            await self.jobs.follow(row)
        self.assertTrue(moved.exception.started)

    async def test_a_job_that_failed_with_words_keeps_its_output_and_results(self):
        self.only('mini')
        real = self.jobs.ask
        async def ask(machine, command, *args, **kwargs):
            answer = await real(machine, command, *args, **kwargs)
            if command == 'state' and answer['status'] == 'done': answer.update(status='failed', error='The job used more memory than it may.')
            return answer
        self.jobs.ask = ask
        job = await self.send('echo so far; echo x > part')
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['reason'], done['resultFiles']['count']), ('failed', 'The job used more memory than it may.', 1))
        self.assertIn('so far', self.jobs.files.log(job['id']))

    async def test_stop_in_every_state(self):
        self.only('mini')
        first = await self.send('sleep 60')
        second = await self.send('true')
        await self.until(first['id'], 'running')
        self.assertEqual((await self.owner('POST', f"jobs/{second['id']}/stop"))['status'], 'stopped')
        self.assertEqual((await self.owner('POST', f"jobs/{first['id']}/stop"))['reason'], 'Stopping')
        self.assertEqual((await self.until(first['id'], 'stopped', 'done', 'failed'))['status'], 'stopped')
        sending = await self.owner('POST', 'jobs', {'name': 'Half', 'kind': 'command', 'command': 'true', 'files': [{'path': 'a', 'size': 3}]})
        self.assertIn('a', (await self.owner('POST', f"jobs/{sending['id']}/send", status=409))['error']['message'])
        stopped = await self.owner('POST', f"jobs/{sending['id']}/stop")
        self.assertEqual((stopped['status'], stopped['canRunAgain']), ('stopped', False))
        self.assertEqual(await self.owner('DELETE', f"jobs/{sending['id']}"), {'deleted': True})
        await self.owner('GET', f"jobs/{sending['id']}", status=404)

    async def test_one_job_of_a_kind_at_a_time_and_the_front_of_the_queue(self):
        self.only('mini')
        first = await self.send('while [ ! -e go ]; do sleep .1; done')
        await self.until(first['id'], 'running')
        jobs = [await self.send('true', name=name) for name in ('Second', 'Third')]
        self.assertEqual((await self.owner('POST', f"jobs/{jobs[1]['id']}/next"))['position'], 1)
        for _ in range(10):
            self.jobs.tick(); await asyncio.sleep(.05)
        listed = await self.owner('GET', 'jobs')
        self.assertEqual([j['name'] for j in listed['jobs']], ['Tower', 'Third', 'Second'])
        self.assertEqual(listed['jobs'][1]['reason'], 'Mini is running Tower.')
        mini = next(m for m in listed['machines'] if m['id'] == 'mini')
        self.assertEqual((mini['state'], mini['line'], [p['job'] for p in mini['slots']]), ('busy', 'Running Tower', [None, first['id']]))
        (self.root / 'machines/mini/jobs' / first['id'] / 'work/go').touch()
        for job in jobs: await self.until(job['id'], 'done')
        self.assertLess(self.jobs.rows[jobs[1]['id']]['startedAt'], self.jobs.rows[jobs[0]['id']]['startedAt'])

    async def test_a_paused_queue_starts_nothing(self):
        self.only('mini')
        await self.owner('PUT', 'jobs/settings', {'paused': True})
        job = await self.send('true')
        for _ in range(20):
            self.jobs.tick(); await asyncio.sleep(.05)
        self.assertEqual(self.jobs.public(self.jobs.rows[job['id']])['reason'], 'The queue is paused.')
        await self.owner('PUT', 'jobs/settings', {'paused': False})
        await self.until(job['id'], 'done')

    async def test_a_sleeping_pc_is_woken_for_the_job_that_needs_it_and_put_back(self):
        self.only('dual-5090')
        job = await self.send('echo x > x', needs={'card': 'nvidia', 'system': 'windows'})
        asked = []
        async def wake(machine):
            asked.append(machine)
            s.RT.power[machine] = {'state': 'waking', 'since': time.time()}
        async def sleep(machine): asked.append('sleep ' + machine)
        s.RT.power['dual-5090'] = {'state': 'asleep', 'since': 0}
        with patch.object(self.deck, 'wake_machine', wake), patch.object(self.deck, 'sleep_machine', sleep), patch.object(queue, 'SLEEP_AFTER', 0):
            for _ in range(20):
                self.jobs.tick(); await asyncio.sleep(.05)
            self.assertEqual((asked, self.jobs.rows[job['id']]['reason']), (['dual-5090'], 'Dual 5090 is waking.'))
            self.away.discard('dual-5090')
            s.RT.power.pop('dual-5090')
            self.assertEqual((await self.until(job['id'], 'done', 'failed'))['status'], 'done')
            for _ in range(60):
                self.settle(); self.jobs.tick(); await asyncio.sleep(.05)
                if asked[-1] != 'dual-5090': break
        self.assertEqual((asked, self.jobs.woken), (['dual-5090', 'sleep dual-5090'], {}))

    async def test_a_restart_while_results_come_back_loses_none(self):
        self.only('mini')
        job = await self.send('for i in 1 2 3; do echo $i > r$i; done')
        real, calls = self.jobs.fetch, []
        async def cut(job, rows):
            calls.append(len(rows))
            if job['status'] == 'returning': await asyncio.sleep(3600)
            await real(job, rows[:1])
        self.jobs.fetch = cut
        await self.until(job['id'], 'returning')
        await asyncio.sleep(.3)
        await self.deck.close()
        self.open()
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['resultFiles']['count']), ('done', 3), done)

    async def test_a_result_written_again_comes_back_again(self):
        self.only('mini')
        job = await self.send('echo one > a.png; sleep 10; echo three > a.png; while [ ! -e go ]; do sleep .1; done')
        end = time.time() + 20
        while time.time() < end and not self.jobs.files.results(job['id']):
            self.jobs.tick(); await asyncio.sleep(.05)
        first = await self.owner('GET', f"jobs/{job['id']}/results/a.png")
        self.assertEqual(first, b'one\n')
        (self.root / 'machines/mini/jobs' / job['id'] / 'work/go').touch()
        await self.until(job['id'], 'done')
        self.assertEqual(await self.owner('GET', f"jobs/{job['id']}/results/a.png"), b'three\n')

    async def test_a_model_that_does_not_come_back_is_tried_again_and_then_reported(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        job = await self.send('true', needs={'card': 'any', 'cardMemoryGiB': 24})
        tried, told = [], []
        real = self.deck.start_control
        async def control(kind, data):
            if kind != 'load': return await real(kind, data)
            tried.append(data['model'])
            return {'status': 'failed', 'error': 'It does not fit.'}
        with patch.object(self.deck, 'start_control', control), patch.object(queue, 'RELOAD_WAITS', (0, 0, 0)), \
             patch.object(s, 'alert', lambda kind, message, priority=None: told.append(message)):
            await self.until(job['id'], 'done')
            for _ in range(100):
                self.jobs.tick(); await asyncio.sleep(.05)
                if told: break
        self.assertEqual((tried, told), ([QWEN] * 3, ['Qwen was unloaded on Mini for a job and could not be loaded again.']))
        self.assertEqual(self.jobs.displaced.get('mini', {}).get('models', []), [])

    async def test_old_files_go_and_the_newest_rows_stay(self):
        self.only('mini')
        jobs = [await self.send('echo x > x', name=f'Job {i}', files={'a': b'1'}) for i in range(3)]
        for job in jobs: await self.until(job['id'], 'done')
        rows = [self.jobs.rows[j['id']] for j in jobs]
        rows[0].update(finishedAt=time.time() - 4 * 86400, delivered=True)
        rows[1].update(finishedAt=time.time() - 4 * 86400, delivered=False)
        await self.jobs.prune()
        self.assertEqual([r['kept'] for r in rows], [False, True, True])
        self.assertEqual(self.jobs.public(rows[0])['resultFiles']['count'], 1)
        self.assertIn('no longer has', (await self.owner('POST', f"jobs/{jobs[0]['id']}/again", status=409))['error']['message'])
        rows[1].update(delivered=True)
        with patch.object(queue, 'KEPT', 1): await self.jobs.prune()
        self.assertEqual(list(self.jobs.rows), [jobs[2]['id']])
        self.assertEqual([p.name for p in (self.root / 'jobs').iterdir()], [jobs[2]['id']])

    async def test_the_machines_page_and_its_switches(self):
        listed = await self.owner('GET', 'jobs')
        self.assertEqual([(m['id'], m['enabled'], m['canUnload'], m['state']) for m in listed['machines']],
                         [('mini', True, True, 'ready'), ('dual-5090', True, True, 'asleep'), ('m3-ultra', True, True, 'ready'), ('head', False, False, 'off'), ('worker', False, False, 'off')])
        self.assertEqual((await self.owner('PUT', 'jobs/machines/mini', {'enabled': False}))['line'], 'Switched off for jobs')
        self.assertIn('never unloaded', (await self.owner('PUT', 'jobs/machines/head', {'unload': True}, status=409))['error']['message'])
        order = ['m3-ultra', 'mini', 'dual-5090', 'worker', 'head']
        self.assertEqual([m['id'] for m in (await self.owner('PUT', 'jobs/order', {'machines': order}))['machines']], order)
        await self.owner('PUT', 'jobs/order', {'machines': order[1:]}, status=409)
        self.open()
        self.assertEqual([m['id'] for m in (await self.owner('GET', 'jobs'))['machines']], order)

    async def test_a_large_upload_is_streamed_past_the_body_limit(self):
        self.only('mini')
        with patch.object(s, 'MAX_BODY', 1000):
            job = await self.owner('POST', 'jobs', {'name': 'Big', 'kind': 'command', 'command': 'true', 'files': [{'path': 'a', 'size': 5000}]})
            row = await self.owner('PUT', f"jobs/{job['id']}/files/a", content=b'z' * 5000)
            self.assertEqual(row['size'], 5000)
            await self.owner('PUT', 'jobs/settings', content=b'z' * 5000, status=413)

    async def test_bad_requests_are_refused_with_words(self):
        for body, words in (({'kind': 'shell'}, 'command or a Blender render'), ({'kind': 'command', 'name': 'A'}, 'command must be text'),
                            ({'kind': 'command', 'name': '', 'command': 'x'}, 'name must be text'),
                            ({'kind': 'command', 'name': 'A', 'command': 'x', 'files': [{'path': '../a', 'size': 1}]}, 'not a path inside'),
                            ({'kind': 'command', 'name': 'A', 'command': 'x', 'files': [{'path': '/a', 'size': 1}]}, 'not a path inside'),
                            ({'kind': 'command', 'name': 'A', 'command': 'x', 'files': [{'path': 'C:/a', 'size': 1}]}, 'not a path inside'),
                            ({'kind': 'command', 'name': 'A', 'command': 'x', 'needs': {'machine': 'gone'}}, 'No machine is called gone'),
                            ({'kind': 'blender', 'name': 'A', 'blender': {'file': 'a.blend'}}, 'not a .blend file among'),
                            ({'kind': 'blender', 'name': 'A', 'blender': {'file': 'a.blend', 'frames': '9-1'}, 'files': [{'path': 'a.blend', 'size': 1}]}, 'end before they begin')):
            with self.subTest(words):
                self.assertIn(words, (await self.owner('POST', 'jobs', body, status=409))['error']['message'])

    async def chat(self, model):
        transport = httpx.ASGITransport(app=s.app, client=('192.0.2.77', 1))
        async with httpx.AsyncClient(transport=transport, base_url=f"http://192.0.2.10:{s.SETTINGS['gateway']['port']}") as client:
            return await client.post('/v1/chat/completions', json={'model': model, 'messages': [{'role': 'user', 'content': 'x'}], 'stream': False})

    async def spin(self, seconds, stop=lambda: False):
        end = time.time() + seconds
        while time.time() < end and not stop():
            self.settle(); self.jobs.tick(); await asyncio.sleep(.05)
        return bool(stop())

    async def gone_quiet(self, command, **values):
        """A job whose machine stops answering for longer than its job may be out of sight."""
        job = await self.send(command, **values)
        await self.until(job['id'], 'running')
        await self.spin(5, lambda: self.jobs.rows[job['id']]['begun'])
        self.away.add('mini')
        with patch.object(queue, 'SILENT_SECONDS', {'blender': 1, 'command': 1}):
            await self.until(job['id'], 'failed')
        return job

    def there(self, job, machine='mini'):
        return self.root / 'machines' / machine / 'jobs' / job['id']

    async def test_a_program_that_runs_on_after_its_job_was_given_up_keeps_the_card(self):
        self.only('mini')
        job = await self.gone_quiet('sleep 60', needs={'card': 'nvidia'})
        self.assertEqual(self.jobs.holder('mini')['name'], 'Tower')
        await self.owner('DELETE', 'jobs/' + job['id'])
        await self.deck.close()
        s.RT.requests.clear()
        self.open()
        with patch.object(self.jobs, 'clear', AsyncMock()):
            with patch.object(s, 'reachable', lambda machine: False):  # Asleep, it holds up its own models only.
                self.assertIsNone(self.jobs.holder(''))
                self.assertEqual(self.jobs.holder('mini')['name'], 'Tower')
            self.away.discard('mini')
            self.settle()
            await support.read_fleet()
            reply = await self.chat(QWEN)
            self.assertEqual((reply.status_code, self.loads), (409, []), reply.text)
            self.assertIn('may still be running Tower', reply.text)
            second = await self.send('true', needs={'card': 'nvidia'}, name='Second')
            await self.spin(1)
            self.assertEqual(self.jobs.rows[second['id']]['reason'], 'Mini is running Tower.')
        self.jobs.left['mini'][job['id']]['next'] = 0
        self.assertEqual((await self.until(second['id'], 'done', 'failed'))['status'], 'done')
        self.assertFalse(self.there(job).exists())
        await self.spin(5, lambda: not self.jobs.left)
        self.assertEqual((self.jobs.left, self.jobs.holder('')), ({}, None))
        self.assertEqual((await self.chat(QWEN)).status_code, 200)

    async def test_a_command_goes_on_while_its_machine_is_out_of_sight_for_an_hour(self):
        self.assertGreater(queue.SILENT_SECONDS['command'], 3600)
        self.assertLess(queue.SILENT_SECONDS['blender'], 600)

    async def test_a_model_that_ended_beside_a_job_is_not_loaded_there_again_without_resident_models(self):
        with patch.dict(s.SETTINGS, {'residentModels': False}):
            await self.test_a_model_that_ended_beside_a_job_is_not_loaded_there_again()

    async def test_a_model_that_ended_beside_a_job_is_not_loaded_there_again(self):
        self.only('mini')
        self.sizes[QWEN] = 12
        self.loaded['mini'] = {QWEN}
        job = await self.send('sleep 60', needs={'card': 'nvidia', 'cardMemoryGiB': 8})
        await self.until(job['id'], 'running')
        await support.read_fleet()
        self.loaded['mini'].clear()  # The last listing, a moment old, still has it.
        reply = await self.chat(QWEN)
        self.assertEqual((reply.status_code, self.loads), (409, []), reply.text)
        self.assertIn('Mini is running a job', reply.text)

    async def test_ollama_loads_nothing_beside_a_job_on_the_head(self):
        job = await self.send('true', files={'a': b'1'}, needs={'card': 'nvidia', 'machine': 'head'})
        self.jobs.rows[job['id']].update(status='running', machine='head', slot='graphics')
        self.jobs.tasks[job['id']] = asyncio.get_running_loop().create_future()
        with self.assertRaisesRegex(Conflict, 'running a job'):
            await s.enter_request('llama3:latest', domain='ollama')
        with patch.object(s, 'ollama_holds', AsyncMock(return_value=True)):
            ident, _ = await s.enter_request('llama3:latest', domain='ollama')
            await s.finish_request(ident)
        self.jobs.tasks.clear()
        self.jobs.rows[job['id']].update(status='stopped', machine=None)

    async def test_a_command_whose_start_was_not_answered_runs_once(self):
        self.only('mini')
        real, lost = self.jobs.ask, []
        async def ask(machine, command, *args, **kwargs):
            answer = await real(machine, command, *args, **kwargs)
            if command == 'start' and not lost:
                lost.append(answer)
                raise queue.Unreachable('Mini is not answering.')
            return answer
        self.jobs.ask = ask
        job = await self.send(f'echo ran >> {self.root}/count')
        self.assertEqual((await self.until(job['id'], 'done', 'failed'))['status'], 'done')
        self.assertEqual((self.root / 'count').read_text(), 'ran\n')

    async def test_a_name_nobody_else_can_store_costs_only_its_own_file(self):
        self.only('mini')
        job = await self.send('echo good > good.txt; echo x > "a\\\\b.txt"')
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], list(self.jobs.files.results(job['id']))), ('done', ['good.txt']), done)
        self.assertRegex(done['reason'], r'One file could not be brought back from Mini: a.*b\.txt\.')
        self.assertIn('could not be brought back', self.jobs.files.log(job['id']))

    async def test_a_picture_that_is_gone_when_it_is_fetched_is_let_go(self):
        self.only('mini')
        real = self.jobs.stream
        async def stream(args, work):
            if 'send' in args: (self.there(job) / 'work/tmp.png').unlink(missing_ok=True)
            return await real(args, work)
        self.jobs.stream = stream
        job = await self.send('echo x > tmp.png; sleep 9; echo result > out.txt')
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['reason'], list(self.jobs.files.results(job['id']))), ('done', None, ['out.txt']))

    async def test_names_a_machine_cannot_store_are_not_sent_there_again(self):
        self.only('mini')
        real = self.jobs.copy_in
        async def copy_in(job):
            if job['name'] != 'Twins': return await real(job)
            with patch.object(self.jobs, 'stream', AsyncMock(return_value=(1, json.dumps({'error': 'Two files are called a.txt.', 'never': True}).encode()))):
                await real(job)
        self.jobs.copy_in = copy_in
        job = await self.send('true', files={'A.txt': b'1', 'a.txt': b'2'}, name='Twins')
        await self.spin(8, lambda: self.jobs.rows[job['id']].get('refused'))
        later = await self.send('true', name='Later')
        await self.until(later['id'], 'done')
        self.jobs.rows[job['id']]['excluded'] = {}
        await self.spin(.5)
        self.assertEqual((self.jobs.rows[job['id']]['status'], self.jobs.rows[job['id']]['reason']), ('waiting', 'Mini could not take the files: Two files are called a.txt.'))

    async def test_only_whole_frames_of_a_render_come_back(self):
        rows = [{'path': '0001.png', 'size': 1, 'mtime': 1, 'final': True}, {'path': '0002.png', 'size': 1, 'mtime': 1, 'final': False}]
        self.assertEqual([r['path'] for r in self.jobs.whole({'status': 'stopped', 'results': rows})], ['0001.png'])

    async def test_a_job_that_does_not_fit_after_two_unloads_stops_asking(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 30})
        with patch.object(self.jobs, 'card_free', AsyncMock(return_value=30.5)), patch.object(queue, 'SETTLE_SECONDS', .2):
            for turn in range(2):
                self.jobs.used.clear()
                self.deck.db.put('settings', 'resident:' + QWEN, {'lastUsed': 0})
                self.jobs.rows[job['id']]['excluded'] = {}
                await self.spin(10, lambda: len(self.unloads) > turn and self.jobs.rows[job['id']]['status'] == 'waiting')
                await self.spin(10, lambda: self.loaded['mini'] and not self.jobs.displaced)
        self.jobs.rows[job['id']]['excluded'] = {}
        self.assertEqual((len(self.unloads), self.jobs.rows[job['id']]['refused']),
                         (2, {'mini': "Mini's card has only 30 GiB free even without its models, and this job needs 30 GiB and 1 GiB to spare."}))
        await self.spin(.5)
        self.assertEqual((len(self.unloads), self.jobs.rows[job['id']]['status']), (2, 'waiting'))

    async def test_half_a_character_is_refused_and_the_list_goes_on(self):
        for body in (b'{"name":"Render \\ud83d","kind":"command","command":"true"}', b'{"name":"A","kind":"command","command":"true","files":[{"path":"a\\ud83d","size":1}]}'):
            self.assertIn('error', await self.owner('POST', 'jobs', content=body, status=409))
        self.assertEqual((await self.owner('GET', 'jobs'))['jobs'], [])

    async def test_stop_ends_a_program_whose_results_wait_for_disk(self):
        self.only('mini')
        job = await self.send('echo x > a.png; sleep 100', needs={'card': 'nvidia'})
        await self.until(job['id'], 'running')
        with patch.object(self.jobs.files, 'free_gib', lambda: 10):
            await self.spin(20, lambda: 'short of disk' in (self.jobs.rows[job['id']]['reason'] or ''))
            await self.owner('POST', f"jobs/{job['id']}/stop")
            self.assertEqual((await self.until(job['id'], 'stopped', 'done', 'failed'))['status'], 'stopped')

    async def awake(self, since):
        """The PC as the queue woke it that long ago."""
        self.only('dual-5090')
        self.away.discard('dual-5090')
        s.RT.power['dual-5090'] = {'state': 'awake', 'since': 0}
        self.jobs.woken['dual-5090'] = time.time() - since
        self.jobs.known['dual-5090'] = {'programs': {}, 'cores': 8, 'sought': [p.lower() for p in PROGRAMS]}
        self.settle()

    async def test_a_pc_somebody_sat_down_at_is_not_put_to_sleep(self):
        await self.awake(7200)
        real, idle, slept = self.jobs.ask, [7000], []
        async def ask(machine, command, *args, **kwargs):
            answer = await real(machine, command, *args, **kwargs)
            return {**answer, 'idleSeconds': idle[0]} if command == 'look' else answer
        async def sleep(machine): slept.append(machine)
        self.jobs.ask = ask
        await self.jobs.renew('dual-5090')
        with patch.object(self.deck, 'sleep_machine', sleep), patch.object(queue, 'SLEEP_AFTER', 1):
            idle[0] = 4
            await self.spin(8, lambda: slept or not self.jobs.woken)
            self.assertEqual((slept, self.jobs.woken), ([], {}))
            await self.awake(7200)
            idle[0] = 7300
            self.jobs.looks.clear()
            await self.spin(8, lambda: slept)
        self.assertEqual((slept, self.jobs.woken), (['dual-5090'], {}))

    async def test_a_card_too_small_is_not_woken_a_second_time(self):
        await self.awake(0)
        await self.jobs.facts()  # Awake, it says how large its card is.
        self.assertEqual(self.jobs.known['dual-5090']['cardTotal'], 31.8)
        self.away.add('dual-5090')
        s.RT.power['dual-5090'] = {'state': 'asleep', 'since': 0}
        with patch.object(self.deck, 'wake_machine', AsyncMock()) as wake:
            job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 48, 'system': 'windows'})
            await self.spin(1)
        self.assertEqual(wake.await_count, 0)
        self.assertIn('has 32 GiB, and this job needs 48 GiB', self.jobs.rows[job['id']]['reason'])

    async def test_no_job_starts_on_a_pc_that_is_going_to_sleep(self):
        await self.awake(0)
        going = asyncio.Event()
        async def helper(machine, command, *args, **kwargs):
            if command != 'sleep': return self.reading(machine)
            await going.wait()
            raise Conflict('It did not answer.')
        with patch.object(self.deck, 'machine_helper', helper):
            task = asyncio.create_task(self.deck.sleep_machine('dual-5090'))
            await asyncio.sleep(.1)
            job = await self.send('true', needs={'system': 'windows'})
            await self.spin(1)
            self.assertEqual((self.jobs.rows[job['id']]['status'], self.jobs.rows[job['id']]['reason']), ('waiting', 'Dual 5090 is going to sleep.'))
            self.assertEqual(await self.jobs.claim(self.jobs.rows[job['id']], 'dual-5090', 'beside'), 'Dual 5090 is going to sleep.')
            self.assertEqual({m['id']: m['line'] for m in (await self.owner('GET', 'jobs'))['machines']}['dual-5090'], 'Going to sleep')
            going.set()
            with self.assertRaises(Conflict): await task
        self.assertEqual(s.RT.power['dual-5090']['state'], 'awake')
        await self.until(job['id'], 'done')

    async def test_a_missed_reading_does_not_forget_who_woke_the_pc(self):
        await self.awake(600)
        self.away.add('dual-5090')
        await self.spin(1)
        self.assertIn('dual-5090', self.jobs.woken)
        with patch.object(queue, 'GONE_SECONDS', 0): await self.spin(3, lambda: not self.jobs.woken)
        self.assertEqual(self.jobs.woken, {})

    async def test_a_model_the_owner_unloads_does_not_come_back(self):
        self.only('mini')
        gate, real = asyncio.Event(), self.upstream
        async def upstream(req):
            if req.url.path == '/v1/chat/completions': await gate.wait()
            return real(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.jobs.displaced['mini'] = {'models': [QWEN], 'tries': 0, 'since': 0, 'next': 0}
        await self.spin(5, lambda: self.deck.unanswered)
        self.assertEqual(self.loads, [QWEN])
        self.assertEqual({m['id']: m['line'] for m in (await self.owner('GET', 'jobs'))['machines']}['mini'], 'Loading Qwen again')
        await self.deck.start_control('unload', {'model': QWEN})
        gate.set()
        await self.spin(1.5)
        self.assertEqual((self.loads, self.loaded['mini'], self.jobs.displaced), ([QWEN], set(), {}))

    async def test_a_load_that_another_operation_holds_up_uses_no_try(self):
        self.only('mini')
        s.RT.requests['other'] = {'model': 'x', 'machine': 'head', 'task': None, 'deadline': time.time() + 999, 'cold': False, 'deckControl': True}
        self.jobs.displaced['mini'] = {'models': [QWEN], 'tries': 0, 'since': time.time(), 'next': 0}
        self.settle()
        self.assertEqual({m['id']: m['line'] for m in (await self.owner('GET', 'jobs'))['machines']}['mini'], 'Qwen is loaded again when no job needs the card')
        self.jobs.displaced['mini']['since'] = 0
        with patch.object(queue, 'RELOAD_WAITS', (0, 0)):
            await self.spin(1)
            self.assertEqual((self.jobs.displaced['mini']['models'], self.jobs.displaced['mini']['tries']), ([QWEN], 0))
            s.RT.requests.clear()
            await self.spin(5, lambda: not self.jobs.displaced)
        self.assertEqual(self.loaded['mini'], {QWEN})

    async def test_an_upload_goes_on_after_a_restart(self):
        job = await self.owner('POST', 'jobs', {'name': 'Big', 'kind': 'command', 'command': 'true', 'files': [{'path': 'a', 'size': 1}]})
        self.jobs.change(self.jobs.rows[job['id']], touched=time.time() - 7200)
        await self.deck.close()
        self.open()
        await self.spin(.5)
        self.assertEqual(self.jobs.rows[job['id']]['status'], 'sending')

    async def test_a_machine_has_this_versions_runner_before_its_first_job(self):
        self.only('mini')
        old = Path(self.script('mini'))
        old.parent.mkdir(parents=True)
        old.write_text(self.jobs.runner.decode() + '\n# older\n')
        self.jobs.known['mini'] = {'programs': {}, 'cores': 8, 'sought': [p.lower() for p in PROGRAMS]}
        self.jobs.looks['mini'] = {'at': time.time() + 999, 'task': None}  # No look is due before the job.
        job = await self.send('true')
        await self.until(job['id'], 'done')
        self.assertEqual(old.read_bytes(), self.jobs.runner)

    async def test_a_model_runtime_that_does_not_answer_sends_the_job_back_to_the_queue(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 24})
        real = s.swap_entries
        async def entries(base):
            if '192.0.2.40' in base: raise httpx.ConnectTimeout('')
            return await real(base)
        with patch.object(s, 'swap_entries', entries):
            await self.spin(5, lambda: self.jobs.rows[job['id']].get('excluded'))
        self.assertEqual((self.jobs.rows[job['id']]['status'], self.jobs.rows[job['id']]['reason']), ('waiting', 'Mini did not say which models it runs.'))

    async def test_the_end_of_a_long_output_is_kept(self):
        self.only('mini')
        job = await self.send('seq 1 60000; echo THE REASON; exit 3')
        await self.until(job['id'], 'failed')
        self.assertTrue(self.jobs.files.log(job['id']).endswith('60000\nTHE REASON\n'))
        with patch.object(job_files, 'MAX_LOG', 1000):
            for line in range(300): self.jobs.files.add_log(job['id'], f'line {line}\n')
        self.assertTrue(self.jobs.files.log(job['id']).endswith('line 299\n'))
        self.assertLess((self.jobs.files.folder(job['id']) / 'log.txt').stat().st_size, 1100)

    async def test_stop_while_the_files_are_looked_over_stays_stopped(self):
        job = await self.owner('POST', 'jobs', {'name': 'Race', 'kind': 'command', 'command': 'true', 'files': [{'path': 'a', 'size': 1}]})
        await self.owner('PUT', f"jobs/{job['id']}/files/a", content=b'1')
        real = self.jobs.files.missing
        def missing(ident):
            found = real(ident)
            time.sleep(.5)
            return found
        with patch.object(self.jobs.files, 'missing', missing):
            sending = asyncio.create_task(self.owner('POST', f"jobs/{job['id']}/send"))
            await asyncio.sleep(.2)
            await self.owner('POST', f"jobs/{job['id']}/stop")
            self.assertEqual((await sending)['status'], 'stopped')

    async def test_results_nobody_collected_outlast_two_hundred_newer_jobs(self):
        self.only('mini')
        jobs = [await self.send('echo x > x', name=f'Clip {i}') for i in range(3)]
        for job in jobs: await self.until(job['id'], 'done')
        with patch.object(queue, 'KEPT', 1):
            await self.jobs.prune()
            self.assertEqual(len(self.jobs.rows), 3)
            await self.owner('POST', f"jobs/{jobs[0]['id']}/received", {'count': 1})
            await self.jobs.prune()
        self.assertEqual(set(self.jobs.rows), {j['id'] for j in jobs[1:]})

    # ---------- What a second reader found ----------

    async def test_a_result_outlasts_copies_that_are_cut(self):
        self.only('mini')
        real, cuts = self.jobs.stream, []
        async def stream(args, work):
            if 'send' in args and len(cuts) <= queue.FETCHES:
                cuts.append(1)
                return 255, None
            return await real(args, work)
        self.jobs.stream = stream
        with patch.object(queue, 'RETRY_SECONDS', .1):
            job = await self.send('echo hours of work > film.mov')
            done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], done['reason'], done['resultFiles']['count']), ('done', None, 1), done)

    async def test_what_a_render_finished_is_waited_for_longer_than_its_machine_while_it_renders(self):
        job = {'id': 'a' * 24, 'kind': 'blender', 'machine': 'mini', 'status': 'returning'}
        tries = []
        async def work():
            tries.append(1)
            if len(tries) > 12: return 'back'
            raise queue.Unreachable('Mini is not answering.')
        with patch.object(queue, 'RETRY_SECONDS', .1), patch.object(queue, 'SILENT_SECONDS', {'blender': .5, 'command': 1}):
            self.assertEqual(await self.jobs.patient(job, work), 'back')
            tries.clear()
            with self.assertRaises(queue.Moved): await self.jobs.patient({**job, 'status': 'running'}, work)
            tries.clear()
            async def slow():  # Each try brings something, so the machine is not silent.
                tries.append(1)
                if len(tries) > 12: return 'all'
                raise queue.Unreachable('The copy was cut off.', heard=True)
            self.assertEqual(await self.jobs.patient({**job, 'status': 'running'}, slow), 'all')

    async def test_a_folder_that_cannot_be_removed_gives_the_card_free(self):
        self.only('mini')
        job = await self.gone_quiet('sleep 3', needs={'card': 'nvidia'})
        real, removed = self.jobs.ask, []
        async def ask(machine, command, *args, **kwargs):
            if command == 'remove' and args[0] == job['id']:
                removed.append(1)
                raise Conflict('The job runner could not complete this on its machine (Operation not permitted).')
            return await real(machine, command, *args, **kwargs)
        self.jobs.ask = ask
        self.away.discard('mini')
        self.jobs.left['mini'][job['id']]['next'] = 0
        second = await self.send('true', needs={'card': 'nvidia'}, name='Second')
        self.assertEqual((await self.until(second['id'], 'done', 'failed'))['status'], 'done')
        self.assertGreater(self.jobs.left['mini'][job['id']]['next'], time.time() + 600)
        self.assertTrue(removed)

    async def test_a_pc_that_went_by_itself_is_not_woken_at_once(self):
        await self.awake(0)
        self.jobs.woken.clear()
        job = await self.send('true', needs={'card': 'nvidia', 'system': 'windows'})
        with patch.object(self.deck, 'wake_machine', AsyncMock()) as wake:
            self.away.add('dual-5090')  # Somebody restarts it.
            self.settle()
            s.settle_power('dual-5090', False)
            await self.spin(1)
            self.assertEqual((wake.await_count, self.jobs.rows[job['id']]['reason']), (0, 'Dual 5090 is not answering.'))
            s.RT.power['dual-5090']['since'] -= queue.MISSED_SECONDS
            await self.spin(1, lambda: wake.await_count)
            self.assertEqual(wake.await_count, 1)
            s.RT.power['dual-5090'] = {'state': 'sleeping', 'since': time.time()}
            s.settle_power('dual-5090', False)  # Asked to sleep, it does.
            self.assertEqual({m['id']: m['power'] for m in await self.jobs.facts()}['dual-5090'], 'asleep')

    async def test_a_model_stays_away_while_the_next_job_waits_for_results_to_come_back(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        real, seen = self.jobs.fetch, []
        async def fetch(job, state):
            if job['status'] == 'returning' and job['name'] == 'First': await asyncio.sleep(2)
            return await real(job, state)
        self.jobs.fetch = fetch
        first = await self.send('echo x > x', needs={'card': 'nvidia', 'cardMemoryGiB': 24}, name='First')
        second = await self.send(f'sleep 1; echo y > y', needs={'card': 'nvidia', 'cardMemoryGiB': 24}, name='Second')
        await self.spin(30, lambda: seen.append((self.jobs.rows[second['id']]['status'], len(self.loads))) or self.jobs.rows[second['id']]['status'] == 'done')
        self.assertEqual({loads for status, loads in seen if status in ('waiting', 'copying', 'running')}, {0}, seen)
        await self.spin(10, lambda: self.loaded['mini'])
        self.assertEqual((self.unloads, self.loads), ([QWEN], [QWEN]))

    async def test_refusals_from_before_a_long_job_do_not_count_after_it(self):
        self.jobs.displaced['mini'] = {'models': [QWEN], 'tries': 0, 'since': 0, 'next': 0, 'asked': time.time() - 2 * queue.REFUSED_SECONDS}
        self.jobs.free('mini')
        with patch.object(self.deck, 'start_control', AsyncMock(side_effect=Conflict('Another model operation is already running.'))):
            await self.jobs.load_again('mini')
        self.assertEqual(self.jobs.displaced['mini']['models'], [QWEN])

    async def test_the_second_model_waits_for_memory_and_is_not_forgotten(self):
        self.jobs.displaced['m3-ultra'] = {'models': [GEMMA], 'tries': 0, 'since': 0, 'next': 0, 'back': ['deck-' + 'c' * 16]}
        choice = lambda *models: AsyncMock(side_effect=queue.MemoryChoice({'models': [{'id': m} for m in models]}))
        with patch.object(self.deck, 'start_control', choice('deck-' + 'c' * 16)): await self.jobs.load_again('m3-ultra')
        self.assertEqual(self.jobs.displaced['m3-ultra']['models'], [GEMMA])
        with patch.object(self.deck, 'start_control', choice('deck-' + 'c' * 16, 'deck-' + 'd' * 16)): await self.jobs.load_again('m3-ultra')
        self.assertEqual(self.jobs.displaced, {})

    async def test_one_missed_reading_after_an_unload_costs_nothing(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        missed, real = [], self.helper
        async def helper(machine, *args, **kwargs):
            if self.unloads and not missed:
                missed.append(args)
                raise Conflict('The Mini did not answer in time.')
            return await real(machine, *args, **kwargs)
        with patch.object(self.deck, 'machine_helper', helper):
            job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 24})
            self.assertEqual((await self.until(job['id'], 'done', 'failed'))['status'], 'done')
        self.assertTrue(missed)

    async def test_a_model_is_unloaded_only_for_a_job_whose_files_are_there(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        real = self.jobs.stream
        async def stream(args, work): return (255, b'') if 'receive' in args else await real(args, work)
        self.jobs.stream = stream
        job = await self.send('true', files={'big': b'1'}, needs={'card': 'nvidia', 'cardMemoryGiB': 24})
        await self.spin(5, lambda: self.jobs.rows[job['id']].get('cuts'))
        self.assertEqual((self.jobs.rows[job['id']]['status'], self.unloads), ('waiting', []))

    async def test_a_model_asked_during_the_copy_is_waited_for(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        await support.read_fleet()
        real, asked = self.jobs.copy_in, []
        async def copy_in(job):
            await real(job)
            asked.append((await s.enter_request(QWEN))[0])
        self.jobs.copy_in = copy_in
        job = await self.send('true', files={'big': b'1'}, needs={'card': 'nvidia', 'cardMemoryGiB': 24})
        await self.spin(5, lambda: 'answering' in (self.jobs.rows[job['id']]['reason'] or ''))
        shown = await self.owner('GET', 'jobs')
        self.assertEqual((shown['jobs'][0]['status'], shown['jobs'][0]['progress'], self.unloads), ('copying', None, []))
        self.assertEqual({m['id']: m['line'] for m in shown['machines']}['mini'], 'Tower waits for the card')
        await s.finish_request(asked[0])
        await self.spin(3)
        self.assertEqual(self.unloads, [])
        self.jobs.used.clear()
        self.deck.db.put('settings', 'resident:' + QWEN, {'lastUsed': 0})
        with patch.object(self.jobs, 'tick', self.jobs.soon): done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], self.unloads), ('done', [QWEN]))

    async def test_no_model_is_unloaded_beside_one_that_can_not_be(self):
        self.only('mini')
        self.sizes['stray'] = 5
        self.loaded['mini'] = {QWEN, 'stray'}
        job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 28})
        await self.spin(8, lambda: "can't unload" in (self.jobs.rows[job['id']]['reason'] or ''))
        self.assertIn("Mini also runs stray, which Model Deck can't unload", self.jobs.rows[job['id']]['reason'])
        self.assertEqual(self.unloads, [])

    async def test_a_command_whose_record_a_power_cut_took_is_not_run_again(self):
        self.only('mini')
        count = self.root / 'count'
        job = await self.send(f'echo ran >> {count}; sleep 60')
        await self.spin(10, lambda: self.jobs.rows[job['id']].get('begun') and count.exists())
        real = self.jobs.ask
        async def ask(machine, command, *args, **kwargs):
            return {'status': 'none', 'log': '', 'results': []} if command == 'state' else await real(machine, command, *args, **kwargs)
        self.jobs.ask = ask
        done = await self.until(job['id'], 'failed', 'waiting')
        self.assertEqual((done['status'], count.read_text()), ('failed', 'ran\n'))
        self.assertIn('Run it again.', done['reason'])

    async def test_results_that_were_lost_are_said_to_be(self):
        self.only('mini')
        real, back = self.jobs.ask, self.jobs.bring_back
        async def ask(machine, command, *args, **kwargs):
            return {'status': 'none', 'log': '', 'results': []} if command == 'state' else await real(machine, command, *args, **kwargs)
        async def bring_back(job):
            self.jobs.ask = ask
            await back(job)
        self.jobs.bring_back = bring_back
        job = await self.send('echo x > film.mov')
        done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual(done['status'], 'failed')
        self.assertIn('lost its notes about this job', done['reason'])

    async def test_one_error_of_the_runner_ends_no_job(self):
        self.only('mini')
        real, once = queue.call, []
        async def call(args, stdin=None, timeout=30):
            if 'state' in args and not once:
                once.append(1)
                return 1, b'{"error": "The job runner could not complete this on its machine ([Errno 5] Input/output error)."}\n'
            return await real(args, stdin, timeout)
        with patch.object(queue, 'call', call), patch.object(queue, 'RETRY_SECONDS', .1):
            job = await self.send('sleep 1; echo x > x')
            done = await self.until(job['id'], 'done', 'failed')
        self.assertEqual((done['status'], len(once)), ('done', 1), done)

    async def test_a_woken_pc_sleeps_again_beside_a_job_it_cannot_take(self):
        await self.awake(7200)
        self.sizes['deck-' + 'd' * 16] = 8
        self.loaded['dual-5090'] = {'deck-' + 'd' * 16}  # Loaded when the PC went to sleep, and not asked since.
        slept = []
        async def sleep(machine):
            slept.append(machine)
            self.away.add(machine)
            s.RT.power[machine] = {'state': 'asleep', 'since': time.time()}
        job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 30, 'system': 'windows'})
        self.jobs.choices['dual-5090'].update(unload=False)
        with patch.object(self.deck, 'sleep_machine', sleep), patch.object(self.deck, 'wake_machine', AsyncMock()) as wake, patch.object(queue, 'SLEEP_AFTER', 1):
            await self.spin(10, lambda: slept)
            self.assertEqual(slept, ['dual-5090'])
            await self.spin(1.5)
            self.assertEqual(wake.await_count, 0)  # Else it would wake and sleep all night.
        self.assertIn('fills Dual 5090', self.jobs.rows[job['id']]['reason'])

    async def test_a_woken_pc_stays_up_for_a_model_somebody_asks(self):
        await self.awake(7200)
        self.loaded['dual-5090'] = {'deck-' + 'd' * 16}
        self.deck.db.put('settings', 'resident:deck-' + 'd' * 16, {'lastUsed': time.time() - 3600})
        with patch.object(self.deck, 'sleep_machine', AsyncMock()) as sleep, patch.object(queue, 'SLEEP_AFTER', 1):
            await self.spin(3)
        self.assertEqual(sleep.await_count, 0)

    async def test_every_job_is_there_after_a_restart(self):
        self.jobs.paused = True
        first = await self.send('true')
        with self.deck.db.connect('jobs') as db:
            for i in range(1100):
                row = {**self.jobs.rows[first['id']], 'id': f'{i:024x}', 'order': time.time() + i}
                db.execute('INSERT INTO jobs VALUES(?,?,?)', (row['id'], json.dumps(row), time.time() + .001 * i))
        await self.deck.close()
        self.open()
        self.assertEqual(len(self.jobs.rows), 1101)

    async def test_stop_as_the_upload_ends_starts_nothing(self):
        self.only('mini')
        job = await self.owner('POST', 'jobs', {'name': 'Race', 'kind': 'command', 'command': f'echo ran >> {self.root}/count', 'files': [{'path': 'a', 'size': 1}]})
        await self.owner('PUT', f"jobs/{job['id']}/files/a", content=b'1')
        real = self.jobs.files.drop_files
        def drop_files(ident):
            time.sleep(.5)
            return real(ident)
        with patch.object(self.jobs.files, 'drop_files', drop_files):
            stopping = asyncio.create_task(self.owner('POST', f"jobs/{job['id']}/stop"))
            await asyncio.sleep(.2)
            self.assertEqual((await self.owner('POST', f"jobs/{job['id']}/send"))['status'], 'stopped')
            await stopping
        await self.spin(1)
        self.assertEqual((self.jobs.rows[job['id']]['status'], (self.root / 'count').exists()), ('stopped', False))

    async def test_a_job_gets_the_memory_that_is_free_once_the_model_is_gone(self):
        self.only('mini')
        self.loaded['mini'] = {QWEN}
        real = self.reading
        def reading(machine):  # The model holds 30 GiB of the PC's own memory too.
            found = real(machine)
            if machine == 'mini' and QWEN in self.loaded['mini']: found['systemMemoryAvailableGiB'] = 10.0
            return found
        self.reading = reading
        limits, spec = [], self.jobs.spec
        async def noted(job):
            stale = s.RT.standalone['mini']
            s.RT.standalone['mini'] = {**stale, 'reading': {**stale['reading'], 'systemMemoryAvailableGiB': 10.0}}
            limits.append(await spec(job))
            return limits[-1]
        self.jobs.spec = noted
        job = await self.send('true', needs={'card': 'nvidia', 'cardMemoryGiB': 24})
        await self.until(job['id'], 'done', 'failed')
        self.assertEqual([x['memoryLimitGiB'] for x in limits], [36.0])

    async def test_a_copy_that_a_restart_cut_leaves_nothing_behind(self):
        self.only('mini')
        real = self.jobs.stream
        async def stream(args, work):
            answer = await real(args, work)
            if 'receive' in args: await asyncio.sleep(60)
            return answer
        self.jobs.stream = stream
        job = await self.send('true', files={'big': b'x' * 1000})
        await self.until(job['id'], 'copying')
        await self.spin(5, lambda: (self.there(job) / 'received.json').exists())
        await self.deck.close()
        self.open()
        self.only('m3-ultra')
        await self.until(job['id'], 'done')
        await self.spin(12, lambda: not self.there(job).exists())
        self.assertFalse(self.there(job).exists())

    async def test_the_lan_gateway_does_not_know_jobs(self):
        transport = httpx.ASGITransport(app=s.app, client=('192.0.2.77', 1))
        async with httpx.AsyncClient(transport=transport, base_url=f"http://192.0.2.10:{s.SETTINGS['gateway']['port']}") as client:
            for path in ('/bridge/ownlight/jobs', '/bridge/model-deck/jobs'):
                self.assertEqual((await client.get(path)).status_code, 404)


def machine(ident='mini', **values):
    return {'id': ident, 'label': ident.title(), 'system': 'linux', 'now': 0, 'enabled': True, 'unload': True, 'online': True, 'power': None, 'recovering': False,
            'personal': False, 'programs': {'ffmpeg': '7', 'blender': '5'}, 'sought': [p.lower() for p in PROGRAMS], 'cores': 16, 'load': 0, 'problem': None,
            'card': 'nvidia', 'cardFree': 30, 'cardTotal': 32, 'ramFree': 40, 'ramTotal': 60, 'diskFree': 500, 'diskTotal': 1000, 'busy': {'graphics': None, 'processor': None},
            'models': [], 'answering': False, 'changing': False, 'quiet': 9999, 'other': None, **values}


def job(ident='a', card='any', kind='command', **needs):
    return {'id': ident, 'name': ident, 'kind': kind, 'files': {'bytes': 0}, 'needs': {'card': card, 'cardMemoryGiB': 8, 'memoryGiB': 0, 'programs': [], 'machine': None, 'system': None, **needs}}


class PlacementTests(unittest.TestCase):
    def test_what_a_machine_says(self):
        for wanted, there, kind, words in (
                (job(), machine(), 'beside', ''), (job(), machine(enabled=False), 'never', 'switched off'), (job(card='apple'), machine(), 'never', 'no Apple card'),
                (job(cardMemoryGiB=48), machine(), 'never', "card has 32 GiB, and this job needs 48 GiB"), (job(cardMemoryGiB=31.5), machine(), 'never', '1 GiB to spare'),
                (job(memoryGiB=500), machine(), 'never', 'has 60 GiB of memory'), ({**job(), 'files': {'bytes': 990 * 2**30}}, machine(), 'never', 'disk has 1000 GiB'),
                ({**job(), 'refused': {'mini': 'Two files are called a.'}}, machine(), 'never', 'Two files'), (job(memoryGiB=50), machine(), 'blocked', '40 GiB of memory free'),
                (job(card='none', memoryGiB=50), machine(busy={'graphics': 'Tower', 'processor': None}), 'later', '40 GiB of memory free'),
                (job(), machine(power='asleep'), 'blocked', 'going to sleep'), (job(programs=['ffmpeg']), machine(), 'beside', ''),
                (job(programs=['node']), machine(), 'never', 'no Node.js'), (job(programs=['colmap']), machine(), 'blocked', 'being checked'),
                (job(), machine(online=False, power='asleep'), 'wake', ''), (job(), machine(online=False, power='waking'), 'later', 'waking'),
                (job(), machine(online=False), 'blocked', 'not answering'), (job(), machine(personal=True), 'blocked', 'somebody'),
                (job(machine='mini'), machine(personal=True), 'beside', ''), (job(), machine(diskFree=10), 'blocked', '10 GiB of disk'),
                (job(), machine(cardFree=2, models=['Qwen']), 'unload', ''), (job(), machine(cardFree=2, models=['Qwen'], unload=False), 'blocked', 'fills'),
                (job(), machine(cardFree=2), 'blocked', '2 GiB free'), (job(), machine(other='ComfyUI is making images on Mini.'), 'later', 'ComfyUI'),
                (job(), machine(changing=True), 'later', 'loading'), (job(card='none'), machine(changing=True, cardFree=0), 'beside', ''),
                (job(card='none'), machine(system='windows'), 'never', 'Windows'), (job(card='none', system='windows'), machine(system='windows'), 'beside', '')):
            with self.subTest(words=words, kind=kind):
                found = placement.verdict(wanted, there)
                self.assertEqual(found[0], kind, found)
                self.assertIn(words, found[1])

    def test_the_owners_order_for_the_card_and_the_idlest_processor_for_the_rest(self):
        fleet = [machine('mini', cores=16), machine('studio', cores=32, card='apple')]
        start, _, _ = placement.choose([job('a'), job('b', card='none'), job('c')], fleet)
        self.assertEqual([(j['id'], m) for j, m, _ in start], [('a', 'mini'), ('b', 'studio'), ('c', 'studio')])

    def test_a_sleeping_machine_is_woken_only_when_no_other_can_start_now(self):
        asleep = machine('desk', online=False, power='asleep')
        self.assertEqual(placement.choose([job('a')], [asleep, machine('mini')])[1], [])
        busy = machine('mini', busy={'graphics': 'x', 'processor': None})
        _, wake, reasons = placement.choose([job('a'), job('b')], [busy, asleep])
        self.assertEqual(([(j['id'], m) for j, m in wake], reasons['a']), ([('a', 'desk')], 'Desk is waking for this job.'))

    def test_a_job_only_one_machine_can_run_is_not_overtaken_there_for_good(self):
        big = job('big', cardMemoryGiB=30)
        there = machine('mini', cardFree=4, models=['Qwen'], quiet=30, cardTotal=32)
        small = machine('tiny', cardTotal=8, cardFree=8)
        start, _, reasons = placement.choose([big, job('small', cardMemoryGiB=2)], [there, small])
        self.assertEqual([(j['id'], m) for j, m, _ in start], [('small', 'tiny')])
        start, _, reasons = placement.choose([big, job('small', cardMemoryGiB=2)], [machine('mini', cardFree=4, models=['Qwen'], quiet=30)])
        self.assertEqual((start, reasons['small']), ([], 'Mini is kept for a job ahead of this one.'))
        # A model may be in use for hours, and the first job can't start before that ends.
        start, _, reasons = placement.choose([big, job('small', cardMemoryGiB=2)], [machine('mini', cardFree=4, models=['Qwen'], answering=True)])
        self.assertEqual(([j['id'] for j, *_ in start], reasons['big']), (['small'], 'Qwen is answering on Mini.'))

    def test_a_macs_model_makes_room_in_its_memory_too(self):
        mac = lambda **values: machine('studio', system='mac', card='apple', cardTotal=256, ramTotal=256, cardFree=120, ramFree=120, **values)
        self.assertEqual(placement.verdict(job(memoryGiB=150), mac(models=['Qwen']))[0], 'unload')
        self.assertEqual(placement.verdict(job(memoryGiB=150), mac())[0], 'blocked')
        self.assertEqual(placement.verdict(job(card='none', memoryGiB=150), mac(models=['Qwen']))[0], 'blocked')
        self.assertEqual(placement.verdict(job(memoryGiB=100), mac(models=['Qwen']))[0], 'beside')

    def test_a_job_that_cannot_start_soon_keeps_no_machine_from_the_others(self):
        small = job('small', cardMemoryGiB=2)
        for name, big, there in (('more memory than there is', job('big', memoryGiB=500), machine()), ('files larger than the disk', {**job('big'), 'files': {'bytes': 990 * 2**30}}, machine()),
                                 ('refused there for a while', {**job('big'), 'excluded': {'mini': [900, 'Mini could not take the files.']}}, machine()),
                                 ('card taken by something else', job('big', cardMemoryGiB=30), machine(cardFree=8))):
            with self.subTest(name):
                self.assertEqual([j['id'] for j, *_ in placement.choose([big, small], [there])[0]], ['small'])
        self.assertEqual([j['id'] for j, *_ in placement.choose([job('any'), job('named', machine='desk')], [machine('desk', personal=True)])[0]], ['named'])

    def test_a_reason_names_what_may_change_first(self):
        fleet = [machine('mini', busy={'graphics': 'Tower', 'processor': None}), machine('spark', enabled=False)]
        self.assertEqual(placement.choose([job()], fleet)[2]['a'], 'Mini is running Tower.')
        self.assertEqual(placement.choose([job()], [machine('a', enabled=False), machine('b', enabled=False)])[2]['a'], 'Every machine is switched off for jobs.')


if __name__ == '__main__':
    unittest.main()
