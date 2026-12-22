"""Duet Studio through the owner API, against a fake studio listening on loopback."""
import json
import re
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, API_KEY, Conflict, PARTNER, PAIR, PC
from model_deck_server import config

VIDEO = bytes(range(16))
PROJECTS = {'projects': [{'name': 'duo', 'edited': 1790210000, 'seconds': 21.6, 'shots': 3,
                          'steps': {'stems': True, 'split': True, 'voices': True, 'keyframes': True, 'render': False, 'upscale': False,
                                    'assemble': False},
                          'rendered': 1, 'upscaled': 0, 'status': 'Rendered 1 of 3 shots',
                          'thumb': '/thumb/duo/keyframes/shot01.png?w=480', 'final': '/f/duo/duo_final.mp4'}], 'job': None}
ROWS = [
    {'name': '5090 GPU0', 'where': 'PC, RTX 5090', 'online': True, 'load': 99, 'mem_used': 25.4, 'mem_total': 31.8, 'problem': '',
     'activity': ['Duet Studio job: render shots 1,2 on duo, step render', 'ComfyUI :8188: 1 running, 0 queued']},
    {'name': '5090 GPU1', 'where': 'PC, RTX 5090', 'online': True, 'load': 97, 'mem_used': 24.0, 'mem_total': 31.8, 'problem': '',
     'activity': ['Duet Studio job: render shots 1,2 on duo, step render', 'ComfyUI :8189: 1 running, 0 queued']},
    {'name': 'head Spark', 'where': 'DGX Spark, 192.0.2.10', 'online': True, 'load': 3, 'mem_used': 12.1, 'mem_total': 119.7, 'problem': '',
     'activity': ['DeepSeek not running']},
    {'name': 'spark2', 'where': 'DGX Spark, 192.0.2.12, through the head', 'online': True, 'load': 0, 'mem_used': 8.0, 'mem_total': 119.7,
     'problem': '', 'activity': ['SeedVR2 upscale duo shot 3 (Duet Studio), Phase 2: upscaling, 14 min']},
]
DEEPSEEK = {'state': 'stopped', 'can_start': True, 'can_stop': False, 'blocked': '', 'action': None}


class FakeStudio(BaseHTTPRequestHandler):
    """Answers the Duet Studio routes the bridge uses from the test's `studio` dictionary."""
    studio = None

    def log_message(self, *args):
        pass

    def reply(self, status, value=None, body=None, kind='application/json', headers=()):
        payload = json.dumps(value).encode() if body is None else body
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(payload)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        studio = self.studio
        studio['asked'].append(self.path)
        path = self.path.split('?')[0]
        if studio['hang']:
            time.sleep(5)
        if path == '/api/projects':
            return self.reply(200, PROJECTS)
        if path == '/api/p/duo':
            return self.reply(200, {'name': 'duo', 'project': {'shots': [{'start': 0, 'end': 7.2, 'camera': 'Two-shot'}]},
                                    'keyframes': [{'shot': 1, 'url': '/f/duo/keyframes/shot01.png', 'seed': 7}], 'final': None})
        if path == '/api/job':
            job = studio['job']
            return self.reply(200, {'job': job, 'running': [job] if job and job['state'] == 'running' else [], 'log': 'line\n',
                                    'offset': 5 if job else 0, 'upscale': [], 'now': time.time()})
        if path == '/api/machines':
            return self.reply(200, {'rows': ROWS, 'deepseek': DEEPSEEK, 'updated': time.time(), 'now': time.time()})
        if path == '/f/duo/shots/shot01.mp4':
            wanted = re.fullmatch(r'bytes=(\d+)-(\d+)', self.headers.get('Range', ''))
            if wanted:
                start, end = int(wanted[1]), int(wanted[2])
                return self.reply(206, body=VIDEO[start:end + 1], kind='video/mp4',
                                  headers=[('Content-Range', f'bytes {start}-{end}/{len(VIDEO)}'), ('Accept-Ranges', 'bytes')])
            return self.reply(200, body=VIDEO, kind='video/mp4', headers=[('Accept-Ranges', 'bytes')])
        if path == '/f/duo/project.json':
            return self.reply(200, body=b'{}', kind='text/plain')
        if path in ('/thumb/duo/keyframes/shot01.png', '/poster/duo'):
            return self.reply(200, body=b'\xff\xd8jpeg', kind='image/jpeg')
        self.reply(404, body=b'<h1>Not Found</h1>', kind='text/html')

    def do_POST(self):
        studio = self.studio
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        studio['posted'].append((self.path, body))
        if self.path == '/api/p/duo/run':
            if studio['job'] and studio['job']['state'] == 'running':
                return self.reply(409, {'ok': False, 'error': 'duet.py is already running outside Duet Studio (duo render).',
                                        'outside': True})
            studio['job'] = job('render')
            return self.reply(200, {'ok': True, 'job': studio['job']})
        if self.path == '/api/job/stop':
            if not studio['job'] or studio['job']['id'] != body.get('job') or studio['job']['state'] != 'running':
                return self.reply(400, {'ok': False, 'error': 'That job is not running any more.'})
            studio['job'] = {**studio['job'], 'state': 'stopped'}
            return self.reply(200, {'ok': True})
        if self.path == '/api/deepseek/start':
            return self.reply(200, {'ok': True, 'message': 'Start sent.'})
        self.reply(404, body=b'', kind='text/html')


def job(step, groups=('5090s',)):
    return {'id': '20260923-101500', 'project': 'duo', 'label': 'render shots 1,2', 'state': 'running', 'current': step,
            'started': 1790219700.0, 'ended': None, 'exit_code': None, 'note': '', 'steps': ['keyframes', 'render'], 'groups': list(groups)}


class StudioConfigTests(unittest.TestCase):
    def test_the_studio_names_a_windows_pc(self):
        with tempfile.TemporaryDirectory() as root:
            loaded = support.configure(root, machines=[PARTNER, PC], groups=[PAIR], studio={'url': 'http://192.0.2.30:8190/', 'machine': 'dual-5090'})
            self.assertEqual(loaded.studio, {'url': 'http://192.0.2.30:8190', 'machine': 'dual-5090'})
            for studio, words in (({'url': 'http://192.0.2.30:8190', 'machine': 'worker'}, 'windows-pc'),
                                  ({'url': 'http://192.0.2.30:8190', 'machine': 'gone'}, 'windows-pc'),
                                  ({'url': 'http://192.0.2.30:8190/api', 'machine': 'dual-5090'}, 'without a path'),
                                  ({'url': 'http://192.0.2.30:8190'}, 'url and machine')):
                with self.assertRaisesRegex(config.ConfigError, words):
                    support.configure(root, machines=[PARTNER, PC], groups=[PAIR], studio=studio)
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(support.configure(root).studio)


class StudioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.studio = {'job': job('render'), 'hang': False, 'asked': [], 'posted': []}
        handler = type('Handler', (FakeStudio,), {'studio': self.studio})
        self.fake = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.fake.daemon_threads = True
        threading.Thread(target=self.fake.serve_forever, args=(0.05,), daemon=True).start()
        self.base = f'http://127.0.0.1:{self.fake.server_address[1]}'
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.configure({'url': self.base, 'machine': 'dual-5090'})

    def configure(self, studio):
        support.configure(self.root, machines=[PARTNER, PC], groups=[PAIR], resident=True, studio=studio)
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()

        def fleet(req):
            if req.url.path == '/v1/models': return httpx.Response(200, json={'data': [{'id': MODEL, 'name': MODEL}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            raise AssertionError((req.method, str(req.url)))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(fleet), mounts={self.base: httpx.AsyncHTTPTransport()}, trust_env=False)
        self.deck = s.deck_runtime()

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.fake.shutdown()
        self.fake.server_close()
        self.tmp.cleanup()

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9410',
                                 headers={'Authorization': 'Bearer ' + API_KEY})

    async def state(self):
        async def reading(cmd):
            return {'online': True, 'memoryTotalGiB': 121.0, 'memoryAvailableGiB': 100.0}

        async def disk(*argv, timeout=30):
            return json.dumps({'total': 10**12, 'free': 5 * 10**11})
        async with self.client() as deck:
            with patch.object(s, 'read_machine', side_effect=reading), patch.object(self.deck, 'command', side_effect=disk):
                response = await deck.get('/bridge/model-deck/state')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_a_render_holds_the_pc_lane_and_its_activity_reaches_each_machine(self):
        state = await self.state()
        lanes = {lane['id']: lane for lane in state['lanes']}
        self.assertEqual({k: lanes['dual-5090'][k] for k in ('held', 'operation', 'model', 'label', 'project')},
                         {'held': True, 'operation': 'render', 'model': None, 'label': 'render shots 1,2', 'project': 'duo'})
        self.assertFalse(lanes['head']['held'])
        self.assertNotIn('label', lanes['head'])
        machines = {m['id']: m for m in state['machines']}
        self.assertEqual(machines['dual-5090']['activity'], ['Duet Studio job: render shots 1,2 on duo, step render',
                                                              '5090 GPU0: ComfyUI :8188: 1 running, 0 queued',
                                                              '5090 GPU1: ComfyUI :8189: 1 running, 0 queued'])
        self.assertEqual(machines['head']['activity'], ['DeepSeek not running'])
        self.assertEqual(machines['worker']['activity'], ['SeedVR2 upscale duo shot 3 (Duet Studio), Phase 2: upscaling, 14 min'])
        studio = state['studio']
        self.assertEqual((studio['online'], studio['problem'], studio['machine'], studio['deepseek']), (True, '', 'dual-5090', DEEPSEEK))
        self.assertEqual(studio['jobs'], [{'id': '20260923-101500', 'project': 'duo', 'label': 'render shots 1,2', 'step': 'render',
                                           'steps': ['keyframes', 'render'], 'groups': ['5090s'], 'started': 1790219700.0,
                                           'machines': ['dual-5090']}])
        # The next read asks only for log text after the offset the last one returned.
        self.deck.studio.due = 0
        await self.deck.studio.read()
        self.assertIn('/api/job?job=20260923-101500&offset=5', self.studio['asked'])

    async def test_an_upscale_is_named_and_loads_on_the_pc_wait_for_it(self):
        self.studio['job'] = job('upscale', ('5090s', 'sparks'))
        state = await self.state()
        self.assertEqual(next(l for l in state['lanes'] if l['id'] == 'dual-5090')['operation'], 'upscale')
        self.assertEqual(state['studio']['jobs'][0]['machines'], ['dual-5090', 'head', 'worker'])
        with patch.object(s, 'require_model', AsyncMock()), patch.object(self.deck, 'control_lane', return_value='dual-5090'):
            with self.assertRaisesRegex(Conflict, 'Duet Studio is rendering on Dual 5090 \\(render shots 1,2 on duo\\)'):
                await self.deck.start_control('load', {'model': 'pc-model'})
        self.deck.studio.refuse('head')
        self.studio['job'] = None
        self.deck.studio.due = 0
        await self.deck.studio.read()
        self.deck.studio.refuse('dual-5090')
        self.assertFalse(next(l for l in s.lane_state() if l['id'] == 'dual-5090')['held'])

    async def test_an_outage_never_breaks_or_delays_the_state(self):
        await self.state()
        self.studio['hang'] = True
        self.deck.studio.due = 0
        await self.deck.studio.read()
        self.assertFalse(self.deck.studio.online)
        self.assertIn('did not answer within 2 s', self.deck.studio.problem)
        # Through a short outage the last report still holds the lane; a stale one does not.
        self.assertTrue(next(l for l in s.lane_state() if l['id'] == 'dual-5090')['held'])
        self.deck.studio.updated -= 60
        started = time.monotonic()
        state = await self.state()
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse(next(l for l in state['lanes'] if l['id'] == 'dual-5090')['held'])
        self.assertNotIn('activity', {m['id']: m for m in state['machines']}['dual-5090'])
        self.assertFalse(state['studio']['online'])
        self.assertEqual(state['studio']['jobs'][0]['label'], 'render shots 1,2')

    async def test_a_studio_that_never_answered_costs_the_first_state_at_most_its_timeout(self):
        self.studio['hang'] = True
        started = time.monotonic()
        state = await self.state()
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual((state['studio']['online'], state['studio']['updated'], state['studio']['jobs']), (False, None, []))
        self.assertIn('Dual 5090', state['studio']['problem'])

    async def test_studio_links_point_at_the_bridge(self):
        async with self.client() as deck:
            listed = (await deck.get('/bridge/model-deck/studio/projects')).json()
            project = (await deck.get('/bridge/model-deck/studio/projects/duo')).json()
            missing = await deck.get('/bridge/model-deck/studio/projects/gone')
        self.assertEqual((listed['projects'][0]['thumb'], listed['projects'][0]['final']),
                         ('studio/thumb/duo/keyframes/shot01.png?w=480', 'studio/file/duo/duo_final.mp4'))
        self.assertEqual(project['keyframes'][0]['url'], 'studio/file/duo/keyframes/shot01.png')
        self.assertEqual(project['project']['shots'][0]['camera'], 'Two-shot')
        self.assertEqual((missing.status_code, missing.json()['error']['code']), (404, 'not_found'))

    async def test_names_paths_and_run_bodies_are_checked_before_the_studio_hears_of_them(self):
        async with self.client() as deck:
            for path in ('studio/projects/bad.name', 'studio/file/duo/%2E%2E/secret.png', 'studio/file/duo/keyframes//x.png',
                         'studio/thumb/duo/keyframes/shot01.png?w=10', 'studio/job?job=../x', 'studio/job?offset=-1'):
                response = await deck.get('/bridge/model-deck/' + path)
                self.assertEqual(response.status_code, 400, path)
            for body in ({'steps': ['paint']}, {'steps': []}, {'steps': ['render', 'render']}, {'steps': ['render'], 'shots': [0]},
                         {'steps': ['render'], 'shots': [True]}, {'steps': ['render'], 'force': 'yes'},
                         {'steps': ['upscale'], 'where': 'cloud'}, {'steps': ['render'], 'shell': 'rm'}, {'steps': ['remaining', 'render']}):
                response = await deck.post('/bridge/model-deck/studio/projects/duo/run', json=body)
                self.assertEqual(response.status_code, 400, body)
            self.assertEqual((await deck.post('/bridge/model-deck/studio/job/stop', json={'job': '../x'})).status_code, 400)
            self.assertEqual((await deck.get('/bridge/model-deck/studio/elsewhere')).status_code, 404)
        self.assertEqual(self.studio['posted'], [])
        self.assertFalse([p for p in self.studio['asked'] if not p.startswith(('/api/job', '/api/machines'))])

    async def test_run_and_stop_reach_the_studio_and_refusals_keep_its_words(self):
        self.studio['job'] = None
        async with self.client() as deck:
            started = await deck.post('/bridge/model-deck/studio/projects/duo/run', json={'steps': ['keyframes', 'render'], 'shots': [2, 1]})
            refused = await deck.post('/bridge/model-deck/studio/projects/duo/run', json={'steps': ['render']})
            stopped = await deck.post('/bridge/model-deck/studio/job/stop', json={'job': '20260923-101500'})
            again = await deck.post('/bridge/model-deck/studio/job/stop', json={'job': '20260923-101500'})
            polled = (await deck.get('/bridge/model-deck/studio/job?job=20260923-101500&project=duo&offset=5')).json()
        self.assertEqual((started.status_code, started.json()['job']['label']), (200, 'render shots 1,2'))
        self.assertEqual(self.studio['posted'][0], ('/api/p/duo/run', {'steps': ['keyframes', 'render'], 'shots': [1, 2], 'force': False}))
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()['error'], {'message': 'duet.py is already running outside Duet Studio (duo render).',
                                                   'type': 'studio_refused', 'code': 'studio_refused', 'outside': True})
        self.assertEqual((stopped.status_code, stopped.json()), (200, {'ok': True}))
        self.assertEqual((again.status_code, again.json()['error']['message']), (400, 'That job is not running any more.'))
        self.assertEqual(polled['job']['state'], 'stopped')
        self.assertIn('/api/job?job=20260923-101500&project=duo&offset=5', self.studio['asked'])

    async def test_machine_rows_name_their_deck_machine_and_deepseek_is_forwarded(self):
        async with self.client() as deck:
            machines = (await deck.get('/bridge/model-deck/studio/machines')).json()
            started = await deck.post('/bridge/model-deck/studio/deepseek/start', json={})
        self.assertEqual([(r['name'], r['machine']) for r in machines['rows']],
                         [('5090 GPU0', 'dual-5090'), ('5090 GPU1', 'dual-5090'), ('head Spark', 'head'), ('spark2', 'worker')])
        self.assertEqual(machines['deepseek'], DEEPSEEK)
        self.assertEqual(started.json(), {'ok': True, 'message': 'Start sent.'})

    async def test_videos_stream_with_ranges_and_only_media_passes(self):
        async with self.client() as deck:
            part = await deck.get('/bridge/model-deck/studio/file/duo/shots/shot01.mp4', headers={'Range': 'bytes=2-5'})
            whole = await deck.get('/bridge/model-deck/studio/file/duo/shots/shot01.mp4')
            text = await deck.get('/bridge/model-deck/studio/file/duo/project.json')
            thumb = await deck.get('/bridge/model-deck/studio/thumb/duo/keyframes/shot01.png?w=320')
            poster = await deck.get('/bridge/model-deck/studio/poster/duo')
        self.assertEqual((part.status_code, part.content, part.headers['content-range'], part.headers['accept-ranges']),
                         (206, VIDEO[2:6], 'bytes 2-5/16', 'bytes'))
        self.assertEqual((whole.status_code, whole.content, whole.headers['content-type']), (200, VIDEO, 'video/mp4'))
        self.assertEqual(text.status_code, 404)
        self.assertEqual((thumb.status_code, thumb.headers['content-type'], thumb.headers['cache-control']), (200, 'image/jpeg', 'private, max-age=3600'))
        self.assertIn('/thumb/duo/keyframes/shot01.png?w=320', self.studio['asked'])
        self.assertEqual(poster.content, b'\xff\xd8jpeg')

    async def test_without_a_studio_nothing_is_contacted(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.configure(None)
        state = await self.state()
        self.assertIsNone(state['studio'])
        self.assertFalse(any('activity' in m for m in state['machines']))
        async with self.client() as deck:
            response = await deck.get('/bridge/model-deck/studio/projects')
        self.assertEqual((response.status_code, response.json()['error']['code']), (503, 'studio_not_configured'))
        self.assertEqual(self.studio['asked'], [])


if __name__ == '__main__':
    unittest.main()
