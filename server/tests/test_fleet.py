import asyncio
import base64
import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, Conflict
from test_mac import CONFIG, TEMPLATE
from model_deck_server import fleet, fleetview, residency

# Every SSH host here is under .invalid, so nothing a test builds can reach a real machine.
WORKER = 'owner@spark-2.invalid'
HEAD = {'id': 'head', 'name': 'DGX Spark 1', 'label': 'Spark 1', 'kind': 'dgx-spark', 'role': 'head'}
PARTNER = {'id': 'worker', 'name': 'DGX Spark 2', 'label': 'Spark 2', 'kind': 'dgx-spark', 'role': 'partner', 'ssh': WORKER}
THIRD = {**PARTNER, 'id': 'spark-3', 'name': 'DGX Spark 3', 'label': 'Spark 3', 'ssh': 'owner@spark-3.invalid'}
PAIR = {'id': 'spark-pair', 'name': 'DGX Spark pair', 'label': 'Spark pair', 'members': ['head', 'worker']}
ULTRA = {'id': 'm3-ultra', 'name': 'Mac Studio M3 Ultra', 'label': 'M3 Ultra', 'kind': 'mac-studio', 'role': 'standalone',
         'ssh': 'owner@mac-one.invalid', 'swapUrl': 'http://mac-one:9293', 'python': '/Users/owner/mlx-env/bin/python3',
         'home': '/Users/owner', 'models': '/Users/owner/models/model-deck'}
STUDIO = {'id': 'mac-studio-2', 'name': 'Mac Studio 2', 'label': 'Studio 2', 'kind': 'mac-studio', 'role': 'standalone',
          'ssh': 'studio@mac-two.invalid', 'swapUrl': 'http://mac-two:9293', 'python': '/opt/mlx/bin/python3', 'home': '/Users/studio',
          'models': '/Users/studio/models/model-deck'}
PC = {'id': 'dual-5090', 'name': 'Dual RTX 5090 desktop', 'label': 'Dual 5090', 'kind': 'windows-pc', 'role': 'standalone',
      'ssh': 'owner@pc-one.invalid', 'swapUrl': 'http://pc-one:9293', 'python': 'C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe',
      'home': 'C:/Users/owner', 'models': 'D:/model-deck/models', 'power': {'mac': '00:00:5e:00:53:01', 'broadcast': '192.0.2.255'}}
LINUX = {'id': 'mini-5090', 'name': 'Mini RTX 5090 (Ubuntu)', 'label': 'Mini 5090', 'kind': 'linux-pc', 'role': 'standalone',
         'ssh': 'owner@linux-one.invalid', 'swapUrl': 'http://linux-one:9293', 'python': '/usr/bin/python3', 'home': '/home/owner',
         'models': '/home/owner/model-deck/models', 'power': {'mac': '00:00:5e:00:53:02', 'broadcast': '192.0.2.255'}}
ARTIFACT = 'a' * 24


def document(*macs, groups=(PAIR,)):
    return copy.deepcopy({'machines': [HEAD, PARTNER, *macs], 'groups': list(groups)})


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_fleet_is_the_head_its_partner_and_the_standalone_machines(self):
        loaded = fleet.parse(document(ULTRA, STUDIO), '/home/owner')
        self.assertEqual((loaded.source, [m['id'] for m in loaded.standalone]), ('file', ['m3-ultra', 'mac-studio-2']))
        self.assertEqual((loaded.partner, loaded.pair), ({**PARTNER, 'folder': 'model-deck'}, PAIR))
        self.assertEqual((loaded.group_of('worker'), loaded.group_of('mac-studio-2')), ('spark-pair', None))
        self.assertEqual(loaded.by_id['m3-ultra'], {**ULTRA, 'folder': 'model-deck', 'memory': {'budgetGiB': 240}})
        self.assertEqual(loaded.head['models'], '/home/owner/models/model-deck')
        self.assertEqual(fleet.parse(document({**ULTRA, 'memory': {'budgetGiB': 480}}), '/home/owner').by_id['m3-ultra']['memory'], {'budgetGiB': 480})

    def test_a_third_spark_joins_outside_the_pair(self):
        # Listed before the pair's own partner, so the pair is read from the group and not from the order.
        loaded = fleet.parse({'machines': [HEAD, THIRD, PARTNER], 'groups': [PAIR]}, '/home/owner')
        self.assertEqual((loaded.partner['id'], [m['id'] for m in loaded.partners]), ('worker', ['spark-3', 'worker']))
        self.assertEqual((loaded.group_of('spark-3'), loaded.standalone), (None, []))

    def test_a_linux_pc_takes_posix_paths_and_power_control(self):
        loaded = fleet.parse(document(PC, LINUX), '/home/owner')
        self.assertEqual(loaded.by_id['mini-5090'], {**LINUX, 'folder': 'model-deck', 'memory': {}})
        self.assertEqual((fleet.helper(loaded.by_id['mini-5090']), fleet.worker(loaded.by_id['mini-5090'])),
                         ('/home/owner/model-deck/deck_pc.py', '/home/owner/model-deck/deck_transfer.py'))
        self.assertEqual(fleet.ENGINES['linux-pc'], ['llama.cpp'])
        self.assertEqual(fleet.parse(document({k: v for k, v in LINUX.items() if k != 'models'}), '/home/owner').by_id['mini-5090']['models'],
                         '/home/owner/models/model-deck')
        with self.assertRaisesRegex(fleet.RegistryError, r'machines\[2\] \(mini-5090\)\.models must be an absolute path'):
            fleet.parse(document({**LINUX, 'models': 'D:/model-deck/models'}), '/home/owner')

    def test_the_example_configuration_is_a_valid_registry(self):
        example = json.loads((support.ROOT / 'config.fleet.example.json').read_text())
        loaded = fleet.parse(example, '/home/owner')
        self.assertEqual([m['id'] for m in loaded.machines], ['head', 'worker', 'mac-studio', 'gpu-pc'])
        self.assertEqual((loaded.by_id['gpu-pc']['kind'], loaded.by_id['gpu-pc']['models'], loaded.by_id['gpu-pc']['power']),
                         ('windows-pc', 'D:/model-deck/models', {'mac': '00:00:5e:00:53:01', 'broadcast': '192.0.2.255'}))

    def test_native_mlx_is_optional_and_only_accepts_a_mac_binary_and_mtp_switch(self):
        native = {'binary': '/opt/mlx-serve/v26.9.6/mlx-serve', 'mtp': True}
        loaded = fleet.parse(document({**STUDIO, 'mlxServe': native}), '/home/owner')
        self.assertEqual(loaded.by_id[STUDIO['id']]['mlxServe'], native)
        self.assertEqual(loaded.by_id[STUDIO['id']]['python'], STUDIO['python'])
        self.assertNotIn('mlxServe', fleet.parse(document(STUDIO), '/home/owner').by_id[STUDIO['id']])
        loaded = fleet.parse(document({**STUDIO, 'mlxServe': {'binary': native['binary']}}), '/home/owner')
        self.assertFalse(loaded.by_id[STUDIO['id']]['mlxServe']['mtp'])
        for invalid in (None, {}, {'binary': 'mlx-serve'}, {'binary': '/opt/mlx;id'},
                        {'binary': '/opt/../mlx-serve'}, {**native, 'mtp': 1}, {**native, 'args': '--host 0.0.0.0'}):
            with self.subTest(invalid=invalid), self.assertRaises(fleet.RegistryError):
                fleet.parse(document({**STUDIO, 'mlxServe': invalid}), '/home/owner')
        for other in (HEAD, PARTNER, PC):
            with self.subTest(kind=other['kind'], role=other['role']), self.assertRaisesRegex(fleet.RegistryError, 'only set on a standalone mac-studio'):
                fleet.machine({**other, 'mlxServe': native}, 'machine', '/home/owner')

    def test_rejections_name_the_field(self):
        def change(index, **fields):
            doc = document(ULTRA)
            doc['machines'][index].update(fields)
            return doc

        def without(index, key):
            doc = document(ULTRA)
            del doc['machines'][index][key]
            return doc

        cases = [
            (document(ULTRA, ULTRA), r'machines\[3\] \(m3-ultra\)\.id is used twice'),
            (change(2, id='both'), r"machines\[2\] \(both\)\.id 'both' is reserved"),
            (change(2, id='spark-pair'), r'groups\[0\] \(spark-pair\)\.id is already a machine or group id'),
            (change(2, id='Mac'), r'machines\[2\]\.id must be'),
            ({'machines': [PARTNER, ULTRA], 'groups': []}, 'exactly one head'),
            (change(0, id='spark-1'), r'machines\[0\] \(spark-1\): the head is the one machine with id head'),
            (change(0, ssh='owner@head.invalid'), r'machines\[0\] \(head\)\.ssh is not allowed'),
            (change(1, swapUrl='http://spark-2:9293'), r'machines\[1\] \(worker\)\.swapUrl is not allowed'),
            (change(2, gpu='none'), r"machines\[2\] \(m3-ultra\) has unknown key 'gpu'"),
            (document(THIRD, groups=({**PAIR, 'members': ['head', 'worker', 'spark-3']},)), 'groups must hold one pair'),
            (document(THIRD, groups=({**PAIR, 'members': ['worker', 'spark-3']},)), 'groups must hold one pair'),
            (without(2, 'home'), r'machines\[2\] \(m3-ultra\)\.home is required'),
            (change(2, swapUrl='http://mac-one'), r'machines\[2\] \(m3-ultra\)\.swapUrl must'),
            (change(2, python='python3'), r'machines\[2\] \(m3-ultra\)\.python must be an absolute path'),
            (change(2, home='/Users/owner m3'), r'machines\[2\] \(m3-ultra\)\.home must be an absolute path'),
            (change(2, ssh='owner@mac;reboot'), r'machines\[2\] \(m3-ultra\)\.ssh must look like user@host'),
            (change(1, llamaServer='/opt/llama-server'), r'machines\[1\] \(worker\)\.llamaServer is only set on the head'),
            (change(1, memory={'budgetGiB': 100}), r'machines\[1\] \(worker\)\.memory is not allowed'),
            (change(2, memory={'totalGiB': 256}), r'machines\[2\] \(m3-ultra\)\.memory must be an object with budgetGiB'),
            (change(0, llamaServer='relative/llama-server'), r'machines\[0\] \(head\)\.llamaServer must be an absolute path'),
            (change(2, kind='dgx-spark'), r'machines\[2\] \(m3-ultra\)\.kind: only a mac-studio, a windows-pc or a linux-pc can be standalone'),
            (change(2, power=PC['power']), r'machines\[2\] \(m3-ultra\)\.power is not allowed: only a windows-pc or linux-pc'),
            (change(1, models='/models'), r'machines\[1\] \(worker\)\.models is not allowed'),
            (document({**PC, 'python': 'C:\\Python312\\python.exe'}), r'machines\[2\] \(dual-5090\)\.python must be an absolute Windows path'),
            (document({**PC, 'models': 'D:/model deck/models'}), r'machines\[2\] \(dual-5090\)\.models must be an absolute Windows path'),
            (document({**PC, 'home': 'C:/Users/../owner'}), r'machines\[2\] \(dual-5090\)\.home must be an absolute Windows path'),
            (document({**PC, 'power': {'mac': '00:00:5e'}}), r'machines\[2\] \(dual-5090\)\.power\.mac must be'),
            (document({**PC, 'power': {'mac': PC['power']['mac'], 'broadcast': '192.0.2'}}), r'machines\[2\] \(dual-5090\)\.power\.broadcast must be'),
            (document({**PC, 'power': {'mac': PC['power']['mac'], 'port': 9}}), r'machines\[2\] \(dual-5090\)\.power must be an object with mac'),
            (document(ULTRA, {**STUDIO, 'swapUrl': ULTRA['swapUrl'] + '/'}), r'machines\[3\] \(mac-studio-2\)\.swapUrl is already the llama-swap of m3-ultra'),
            (document(ULTRA, groups=()), 'groups needs the pair'),
            (document(ULTRA, groups=({**PAIR, 'members': ['head', 'm3-ultra']},)), r'groups\[0\] \(spark-pair\)\.members: only DGX Sparks'),
            (document(groups=({**PAIR, 'members': ['head', 'spark-9']},)), r"groups\[0\] \(spark-pair\)\.members names 'spark-9'"),
        ]
        for doc, message in cases:
            with self.subTest(message), self.assertRaisesRegex(fleet.RegistryError, message):
                fleet.parse(doc, '/home/owner')


class RegistryRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.key = support.API_KEY
        support.configure(self.root, machines=document(ULTRA, STUDIO)['machines'], resident=True)
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.listed = {'mac-one': [], 'mac-two': []}
        self.loaded = {'mac-one': [], 'mac-two': []}
        self.offline = set()
        self.unloaded = []

        def upstream(req):
            host = req.url.host
            if req.method == 'POST' and req.url.path == '/api/models/unload':
                self.unloaded.append(host)
                return httpx.Response(200)
            if host in self.listed:
                if host in self.offline: raise httpx.ConnectError('The Mac is asleep.')
                if req.url.path == '/v1/models': return httpx.Response(200, json={'data': self.listed[host]})
                if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in self.loaded[host]]})
            elif 'head' in self.offline: raise httpx.ConnectError('llama-swap is down.')
            elif req.url.path == '/v1/models': return httpx.Response(200, json={'data': [{'id': MODEL, 'name': MODEL}]})
            elif req.url.path == '/running': return httpx.Response(200, json={'running': []})
            elif req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            raise AssertionError((req.method, str(req.url)))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.deck = s.deck_runtime()

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def client(self, key):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9410', headers={'Authorization': 'Bearer ' + key})

    def profile(self, ident, machine):
        row = {'id': ident, 'name': 'MLX on ' + machine, 'artifactId': ARTIFACT, 'engine': 'mlx', 'machine': machine, 'parallel': 1,
               'profile': {'context': 8192, 'nodes': 1, 'concurrency': 1, 'format': 'MLX', 'ttl': 0, 'memoryGiB': 40, 'diagnostic': True, 'machine': machine}}
        self.deck.db.put('profiles', ident, row)
        return row

    def mlx_artifact(self, destinations):
        artifact = {'id': ARTIFACT, 'repo': 'orcarouter/Qwen3.8-Flash-Next-MLX', 'revision': 'b' * 40, 'name': 'MLX weights, tokenizer and configuration',
                    'format': 'mlx', 'files': [{'name': 'config.json', 'size': 100, 'sha256': None, 'oid': 'c' * 40}],
                    'total': 20 * 1024**3, 'destinations': list(destinations), 'completedAt': 1.0}
        self.deck.db.put('artifacts', ARTIFACT, artifact)
        folder = self.deck.metadata_root(artifact) / ARTIFACT
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'config.json').write_text(json.dumps(CONFIG))
        (folder / 'chat_template.jinja').write_text(TEMPLATE)
        return artifact

    async def test_a_silent_head_runtime_leaves_the_other_machines_working(self):
        row = self.profile('deck-' + '1' * 16, 'm3-ultra')
        self.listed['mac-one'] = [{'id': row['id'], 'name': 'MLX', 'status': {'value': 'loaded'}}]
        self.loaded['mac-one'] = [row['id']]
        self.offline = {'head'}
        await support.read_fleet()
        self.assertEqual(await s.running(lane='m3-ultra'), [row['id']])
        async with self.client(self.key) as client:
            state = (await client.get('/bridge/model-deck/state')).json()
        self.assertEqual(state['running'], [row['id']])
        self.assertEqual([m['id'] for m in state['models'] if m['available']], [row['id']])
        self.assertIn('is not answering', s.unavailable_reason('head'))
        with self.assertRaisesRegex(Conflict, 'llama-swap on .* is not answering'):
            with patch.object(self.deck, 'profiles', lambda: {MODEL: {'machine': 'head'}}):
                await s.require_model(MODEL)
        with self.assertRaises(httpx.ConnectError):
            await s.running(lane='head')
        self.offline, s.RT.catalog_at = set(), 0
        await s.catalog()
        self.assertIsNone(s.unavailable_reason('head'))

    async def test_gateway_lists_only_qualified_profiles_and_preserves_runtime_metadata(self):
        row = self.profile('deck-' + '1' * 16, 'm3-ultra')
        offered = {'id': row['id'], 'name': 'MLX', 'status': {'value': 'loaded'}, 'owned_by': 'llama-swap'}
        self.listed['mac-one'] = [offered, {'id': 'old-alias'}, {'id': 'deck-' + '2' * 16}]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            rows = (await lan.get('/v1/models')).json()['data']
        self.assertEqual(rows, [{'id': MODEL, 'name': MODEL}, offered])
        self.assertEqual([r['id'] for r in rows], [m['id'] for m in await s.catalog()])

    async def test_each_mac_serves_its_own_models_through_its_own_swap(self):
        one, two = self.profile('deck-' + '1' * 16, 'm3-ultra'), self.profile('deck-' + '2' * 16, 'mac-studio-2')
        self.listed = {'mac-one': [{'id': one['id'], 'name': one['id']}], 'mac-two': [{'id': two['id'], 'name': two['id']}]}
        self.loaded = {'mac-one': [one['id']], 'mac-two': [two['id']]}
        self.assertEqual({m['id']: m['machine'] for m in await s.catalog()}, {MODEL: 'head', one['id']: 'm3-ultra', two['id']: 'mac-studio-2'})
        self.assertEqual((s.swap_base(MODEL), s.swap_base(one['id']), s.swap_base(two['id'])), (s.LLAMA, ULTRA['swapUrl'], STUDIO['swapUrl']))
        self.assertEqual(await s.running(), [one['id'], two['id']])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            self.assertEqual([m['id'] for m in (await lan.get('/v1/models')).json()['data']], [MODEL, one['id'], two['id']])
        self.offline = {'mac-one'}
        await support.read_fleet()  # The Mac's next background read finds its llama-swap gone.
        s.RT.catalog_at = 0
        self.assertEqual([m['id'] for m in await s.catalog()], [MODEL, two['id']])
        self.assertEqual(await s.running(), [two['id']])
        self.assertTrue(await s.unload())
        self.assertEqual(sorted(self.unloaded), ['127.0.0.1', 'mac-one', 'mac-two'])
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value={'online': True, 'memoryTotalGiB': 192.0, 'memoryAvailableGiB': 150.0})) as helper:
            self.assertEqual(await self.deck.machine_memory(two['profile']), [(150.0, 192.0)])
        helper.assert_awaited_once_with('mac-studio-2', 'telemetry', timeout=10)
        self.assertEqual((self.deck.machine_names(one['profile']), self.deck.machine_names(two['profile'])), (['M3 Ultra'], ['Studio 2']))

    async def test_an_unload_reads_its_own_machine_while_admission_reads_the_fleet_view(self):
        one = self.profile('deck-' + '1' * 16, 'm3-ultra')
        self.listed['mac-one'], self.loaded['mac-one'] = [{'id': one['id'], 'name': one['id']}], [one['id']]
        self.assertEqual(await s.running(), [one['id']])
        self.loaded['mac-one'] = []  # llama-swap has just stopped it,
        self.assertEqual(await s.running(), [one['id']])  # the fleet view still lists it until its next background read,
        self.assertFalse(await self.deck.still_loaded(one['id']))  # and residency asks the Mac itself.
        self.loaded['mac-one'] = [one['id']]
        self.assertTrue(await self.deck.still_loaded(one['id']))
        self.assertFalse(await self.deck.still_loaded(MODEL))
        self.offline = {'mac-one'}
        # A machine that stops answering may still run it: that is never read as unloaded.
        with patch.object(residency, 'UNLOAD_READ_SECONDS', .3), self.assertRaisesRegex(Conflict, 'did not answer after its unload'):
            await self.deck.still_loaded(one['id'], time.time() + 30)

    async def test_helpers_run_on_the_mac_they_name(self):
        self.assertEqual(s.helper_argv('mac-studio-2', 'telemetry'),
                         ['ssh', '-T', '-oBatchMode=yes', '-oConnectTimeout=8', STUDIO['ssh'], STUDIO['python'], 'model-deck/deck_mac.py', 'telemetry'])
        commands, replies = [], [b'{"total": 1, "free": 1}', b'']

        class Process:
            returncode = 0
            async def communicate(self, data=None): return replies.pop(0), b''

        async def spawn(*argv, **kwargs):
            commands.append(argv)
            return Process()
        with patch('model_deck_server.deck.asyncio.create_subprocess_exec', side_effect=spawn):
            self.assertEqual(await self.deck.machine_helper('mac-studio-2', 'disk'), {'total': 1, 'free': 1})
            with self.assertRaisesRegex(Conflict, 'The Studio 2 did not answer'):
                await self.deck.machine_helper('mac-studio-2', 'metadata', ARTIFACT)
        self.assertEqual([c[4:6] for c in commands], [(STUDIO['ssh'], STUDIO['python'])] * 2)

    async def test_mlx_profiles_run_on_the_mac_that_holds_the_copy(self):
        self.mlx_artifact(['mac-studio-2'])
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192})
        self.assertEqual((row['machine'], row['profile']['machine']), ('mac-studio-2', 'mac-studio-2'))
        cmd = self.deck.config_entry(row)['models'][row['id']]['cmd']
        self.assertTrue(cmd.startswith(STUDIO['python'] + ' -m mlx_vlm.server --model /Users/studio/models/model-deck/' + ARTIFACT + ' '), cmd)
        with self.assertRaisesRegex(Conflict, 'This model is not on that Mac Studio. Choose the Studio 2.'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192, 'machine': 'm3-ultra'})
        self.mlx_artifact(['m3-ultra', 'mac-studio-2'])
        first = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192})
        chosen = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192, 'machine': 'mac-studio-2'})
        self.assertEqual((first['machine'], chosen['machine']), ('m3-ultra', 'mac-studio-2'))
        self.assertEqual(chosen['id'], row['id'])
        self.assertNotEqual(first['id'], chosen['id'])
        with self.assertRaisesRegex(Conflict, 'not on that Mac Studio'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192, 'machine': 'head'})
        gguf = 'c' * 24
        self.deck.db.put('artifacts', gguf, {'id': gguf, 'repo': 'a/b', 'format': 'gguf', 'total': 1000, 'files': [], 'destinations': ['head', 'm3-ultra']})
        self.assertEqual(self.deck.profile_spec({'artifactId': gguf, 'engine': 'llama.cpp', 'context': 8192, 'machine': 'm3-ultra'})['machine'], 'm3-ultra')
        with self.assertRaisesRegex(Conflict, 'This model is not on that machine. Choose Spark 1 or M3 Ultra.'):
            self.deck.profile_spec({'artifactId': gguf, 'engine': 'llama.cpp', 'context': 8192, 'machine': 'mac-studio-2'})
        calls = []

        async def helper(machine, *args, stdin=None, timeout=30):
            calls.append((machine, *args))
            return {'previous': None}
        self.listed['mac-two'] = [{'id': chosen['id'], 'name': 'Qwen3.8-Flash-Next-MLX · 8192 ctx'}]
        with patch.object(self.deck, 'machine_helper', side_effect=helper):
            await self.deck.install_profile({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192, 'machine': 'mac-studio-2'})
            self.assertEqual(calls, [('mac-studio-2', 'profile', chosen['id'])])
            self.assertEqual(self.deck.db.get('profiles', chosen['id'])['machine'], 'mac-studio-2')
            self.listed['mac-two'] = []
            await self.deck.remove_profile(chosen['id'])
        self.assertEqual(calls[-1], ('mac-studio-2', 'profile', chosen['id']))
        self.assertIsNone(self.deck.db.get('profiles', chosen['id']))

    async def test_transfers_downloads_and_disks_follow_the_registry(self):
        self.assertEqual(self.deck.transfer_command('mac-studio-2', '--delete', ARTIFACT)[-7:],
                         [STUDIO['ssh'], STUDIO['python'], 'model-deck/deck_transfer.py', '--root', STUDIO['models'], '--delete', ARTIFACT])
        self.assertEqual(self.deck.transfer_command('worker')[-3:], [WORKER, 'python3', 'model-deck/deck_transfer.py'])
        with self.assertRaisesRegex(Conflict, 'retired-mac is not in the machine registry'):
            self.deck.transfer_command('retired-mac', '--delete', ARTIFACT)
        repo = {'repo': 'a/b', 'revision': 'c' * 40, 'options': [{'id': 'snapshot', 'label': 'x', 'format': 'mlx', 'size': 10, 'fileCount': 1, 'files': ['config.json']}],
                'files': [{'name': 'config.json', 'size': 10, 'sha256': None, 'oid': 'd' * 40}]}
        disks = [{'id': m, 'name': m, 'online': True, 'total': 10**12, 'free': 10**12, 'reserved': 0} for m in ('head', 'worker', 'm3-ultra', 'mac-studio-2')]
        with patch.object(self.deck, 'repository', AsyncMock(return_value=repo)), patch.object(self.deck, 'disk_state', AsyncMock(return_value=disks)), \
             patch.object(self.deck, 'tick', AsyncMock()):
            self.assertEqual((await self.deck.download({'repo': 'a/b', 'option': 'snapshot', 'destination': 'mac-studio-2'}))['destinations'], ['mac-studio-2'])
            self.assertEqual((await self.deck.download({'repo': 'a/b', 'option': 'snapshot', 'destination': 'both'}))['destinations'], ['head', 'worker'])
            with self.assertRaisesRegex(Conflict, 'Choose Spark 1, Spark 2, M3 Ultra, Studio 2 or the Spark pair.'):
                await self.deck.download({'repo': 'a/b', 'option': 'snapshot', 'destination': 'retired-mac'})
        probes = []

        async def probe(*argv, timeout=30):
            probes.append(argv)
            return json.dumps({'total': 10**12, 'free': 5 * 10**11})
        with patch.object(self.deck, 'command', side_effect=probe):
            listed = await self.deck.disk_state(fresh=True)
        self.assertEqual([(d['id'], d['name'], d['online']) for d in listed],
                         [('head', 'DGX Spark 1', True), ('worker', 'DGX Spark 2', True), ('m3-ultra', 'Mac Studio M3 Ultra', True), ('mac-studio-2', 'Mac Studio 2', True)])
        self.assertEqual([next(a for a in p if '@' in a) for p in probes], [WORKER, ULTRA['ssh'], STUDIO['ssh']])
        self.assertEqual(probes[2][-2:], ('model-deck/deck_mac.py', 'disk'))

    async def test_state_lists_each_registry_machine_without_addresses_or_paths(self):
        self.offline = {'mac-two'}
        self.deck.vllm_image = 'sha256:' + 'a' * 64
        self.deck.llama_binary = str(self.root / 'no-llama-server')

        async def reading(cmd):
            if 'model-deck/deck_mac.py' in cmd:
                return {'online': True, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 230.5} if ULTRA['ssh'] in cmd else {'online': False}
            return {'online': True, 'memoryTotalGiB': 121.0, 'memoryAvailableGiB': 100.0 if cmd[0] == 'python3' else 110.0, 'gpuUtilization': 2.0}

        async def probe(*argv, timeout=30):
            return json.dumps({'total': 10**12, 'free': 5 * 10**11})
        async with self.client(self.key) as deck:
            with patch.object(s, 'read_machine', side_effect=reading), patch.object(self.deck, 'command', side_effect=probe):
                response = await deck.get('/bridge/model-deck/state')
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()
        self.assertEqual((state['machineRegistry'], state['groups']), ('file', [PAIR]))
        machines = {m['id']: m for m in state['machines']}
        self.assertEqual(list(machines), ['head', 'worker', 'm3-ultra', 'mac-studio-2'])
        self.assertEqual(machines['head'], {'id': 'head', 'name': 'DGX Spark 1', 'label': 'Spark 1', 'kind': 'dgx-spark', 'role': 'head', 'group': 'spark-pair',
                                            'standalone': True, 'engines': ['vllm'], 'online': True, 'memoryTotalGiB': 121.0, 'memoryAvailableGiB': 100.0,
                                            'gpuUtilization': 2.0})
        self.assertEqual({k: machines['worker'][k] for k in ('role', 'group', 'standalone', 'engines', 'memoryAvailableGiB')},
                         {'role': 'partner', 'group': 'spark-pair', 'standalone': False, 'engines': [], 'memoryAvailableGiB': 110.0})
        self.assertEqual({k: machines['m3-ultra'][k] for k in ('label', 'kind', 'group', 'standalone', 'engines', 'online', 'memoryTotalGiB')},
                         {'label': 'M3 Ultra', 'kind': 'mac-studio', 'group': None, 'standalone': True, 'engines': ['mlx', 'llama.cpp'], 'online': True, 'memoryTotalGiB': 256.0})
        self.assertEqual((machines['mac-studio-2']['label'], machines['mac-studio-2']['online']), ('Studio 2', False))
        self.assertEqual({e['id']: e['available'] for e in state['engines']}, {'llama.cpp': False, 'ninfer': False, 'vllm': True, 'mlx': True,
                                                                            'sglang': False, 'sglang-omni': False, 'ds4': False, 'tensorfold': False})
        self.assertFalse({'ssh', 'swapUrl', 'python', 'home'} & {key for m in state['machines'] for key in m})
        for private in (WORKER, ULTRA['ssh'], STUDIO['ssh'], 'mac-one', 'mac-two', ULTRA['python'], STUDIO['python'], STUDIO['home']):
            self.assertNotIn(private, response.text)

    async def test_pair_telemetry_reads_only_the_head_and_its_partner(self):
        commands = []

        async def reading(cmd):
            commands.append(cmd)
            return {'online': True, 'memoryTotalGiB': 121.0, 'memoryAvailableGiB': 110.0}
        with patch.object(s, 'read_machine', side_effect=reading):
            machines = await s.telemetry()
        self.assertEqual([(m['id'], m['name']) for m in machines], [('head', 'DGX Spark 1'), ('worker', 'DGX Spark 2')])
        self.assertEqual(len(commands), 2)
        self.assertIn(WORKER, commands[1])
        self.assertFalse(any('model-deck/deck_mac.py' in c for c in commands))

    async def test_a_third_spark_is_read_and_shares_the_heads_lane(self):
        async def reading(cmd):
            return {'online': True, 'memoryAvailableGiB': next((n for host, n in ((WORKER, 20.0), (THIRD['ssh'], 30.0)) if host in cmd), 10.0)}
        with patch.object(s, 'FLEET', fleet.parse(document(THIRD), '/home/owner')), patch.object(s, 'read_machine', side_effect=reading):
            readings = s.fleet_readings(await s.telemetry(), {})
            self.assertEqual({k: v['memoryAvailableGiB'] for k, v in readings.items()}, {'head': 10.0, 'worker': 20.0, 'spark-3': 30.0})
            self.assertEqual(s.lane_of('spark-3'), 'head')

    async def test_rows_naming_machines_outside_the_registry_pause_model_deck_only(self):
        self.profile('deck-' + '3' * 16, 'retired-mac')
        self.deck.db.put('artifacts', ARTIFACT, {'id': ARTIFACT, 'destinations': ['head', 'retired-mac']})
        self.deck.db.put('downloads', 'b' * 24, {'id': 'b' * 24, 'status': 'paused', 'destinations': ['worker'], 'targets': {'old-spark': {'status': 'completed'}}})
        async with self.client(self.key) as deck:
            response = await deck.get('/bridge/model-deck/state')
        self.assertEqual(response.status_code, 503)
        error = response.json()['error']
        self.assertEqual(error['code'], 'machine_registry_mismatch')
        for row in ('profile deck-' + '3' * 16 + ' on retired-mac', 'artifact ' + ARTIFACT + ' on retired-mac', 'download ' + 'b' * 24 + ' on old-spark'):
            self.assertIn(row, error['message'])

    async def test_a_retired_machine_is_cleaned_up_without_answering_and_the_pause_lifts(self):
        profile = self.profile('deck-' + '3' * 16, 'retired-mac')
        self.deck.db.put('artifacts', ARTIFACT, {'id': ARTIFACT, 'repo': 'a/b', 'format': 'mlx', 'total': 1000, 'files': [], 'destinations': ['retired-mac']})
        partial = 'b' * 24
        self.deck.db.put('downloads', partial, {'id': partial, 'status': 'failed', 'destinations': ['retired-mac'], 'targets': {'retired-mac': {'status': 'failed'}}})
        mirror = self.deck.root / '.metadata' / ARTIFACT
        mirror.mkdir(parents=True)
        (mirror / 'config.json').write_text(json.dumps(CONFIG))
        async with self.client(self.key) as deck:
            paused = await deck.get('/bridge/model-deck/sessions')
            self.assertEqual(paused.status_code, 503)
            self.assertEqual(paused.json()['error']['rows'], [{'kind': 'profile', 'id': profile['id'], 'machines': ['retired-mac']},
                                                              {'kind': 'artifact', 'id': ARTIFACT, 'machines': ['retired-mac']},
                                                              {'kind': 'download', 'id': partial, 'machines': ['retired-mac']}])
            self.assertIn('A machine that is gone for good can have its profiles and copies removed without answering', paused.json()['error']['message'])
            self.assertEqual((await deck.post('/bridge/model-deck/models/unload', json={})).status_code, 503)
            with patch.object(self.deck, 'command', AsyncMock()) as command, patch.object(self.deck, 'machine_helper', AsyncMock()) as helper:
                for method, path, body in (('POST', 'models/remove-profile', {'model': profile['id']}), ('DELETE', 'artifacts/' + ARTIFACT, None),
                                           ('DELETE', 'downloads/' + partial, None)):
                    response = await deck.request(method, '/bridge/model-deck/' + path, json=body)
                    self.assertEqual(response.status_code, 200, response.text)
                    operation = response.json()['id']
                    task = s.RT.requests.get(operation, {}).get('task')
                    if task: await task
                    self.assertEqual((self.deck.operations[operation]['status'], self.deck.operations[operation]['error']), ('completed', None), path)
            command.assert_not_awaited()
            helper.assert_not_awaited()
            resumed = await deck.get('/bridge/model-deck/sessions')
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual((self.deck.db.get('profiles', profile['id']), self.deck.db.get('artifacts', ARTIFACT), self.deck.db.get('downloads', partial)), (None, None, None))
        self.assertFalse(mirror.exists())
        forgotten = s.DB.query("SELECT action, subject, detail FROM audit WHERE action LIKE 'deck.forget-%' ORDER BY rowid")
        self.assertEqual([(r['action'], r['subject'], r['detail']) for r in forgotten],
                         [('deck.forget-profile', profile['id'], 'retired-mac is no longer in the machine registry'),
                          ('deck.forget-copy', ARTIFACT, 'retired-mac is no longer in the machine registry'),
                          ('deck.forget-copy', partial, 'retired-mac is no longer in the machine registry')])


if __name__ == '__main__':
    unittest.main()


class WindowsPcTests(unittest.IsolatedAsyncioTestCase):
    """A Windows PC with NVIDIA GPUs is a standalone machine driven by its own helper and llama-swap, with Wake-on-LAN and sleep."""

    async def asyncSetUp(self):
        from test_pc import gguf_folder, gguf_artifact
        self.gguf_folder, self.gguf_artifact = gguf_folder, gguf_artifact
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.key = support.API_KEY
        support.configure(self.root, machines=document(ULTRA, PC)['machines'], resident=True)
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.listed, self.asked = {'mac-one': [], 'pc-one': []}, []

        def upstream(req):
            host = req.url.host
            if host in self.listed:
                self.asked.append(host)
                if host == 'pc-one' and not self.pc_online and not self.pc_busy: raise httpx.ConnectTimeout('asleep')
                if req.url.path == '/v1/models': return httpx.Response(200, json={'data': self.listed[host]})
                if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': m['id'], 'state': 'ready'} for m in self.listed[host]]})
            elif req.url.path == '/v1/models': return httpx.Response(200, json={'data': [{'id': MODEL, 'name': MODEL}]})
            elif req.url.path == '/running': return httpx.Response(200, json={'running': []})
            elif req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            raise AssertionError((req.method, str(req.url)))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.deck = s.deck_runtime()
        self.pc_online = True  # Whether its helper answers over SSH.
        self.pc_busy = False  # Too loaded for that, while its llama-swap still answers.
        self.pc_reading = {'online': True, 'memoryTotalGiB': 127.6, 'memoryAvailableGiB': 103.8, 'gpuMemoryTotalGiB': 63.6, 'gpuMemoryUsedGiB': 9.8,
                           'systemMemoryTotalGiB': 64.0, 'systemMemoryAvailableGiB': 50.0, 'gpuUtilization': 52.0, 'temperature': 50.0, 'powerWatts': 60.9,
                           'gpus': [{'index': 0}], 'disk': {'total': 2 * 10**12, 'free': 10**12}}

        async def reading(cmd):
            if any(a.endswith('/deck_pc.py') for a in cmd): return dict(self.pc_reading) if self.pc_online else {'online': False}
            if 'model-deck/deck_mac.py' in cmd: return {'online': True, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 230.5}
            return {'online': True, 'memoryTotalGiB': 121.0, 'memoryAvailableGiB': 100.0}
        self.reading = reading

    async def asyncTearDown(self):
        await self.deck.close()
        await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def client(self, key):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9410', headers={'Authorization': 'Bearer ' + key})

    def mirrored_gguf(self, destinations=('dual-5090',)):
        """A GGUF copy that lives on the PC: the head holds only the mirror its helper sent."""
        artifact = self.gguf_artifact(destinations)
        self.deck.db.put('artifacts', ARTIFACT, artifact)
        folder, header = self.gguf_folder(self.deck.metadata_root(artifact))
        for name in artifact['files'][1:]:
            (folder / name['name']).write_bytes(b'')
        return artifact

    async def probe(self):
        with patch.object(s, 'read_machine', side_effect=self.reading):
            s.RT.standalone.get('dual-5090', {})['due'] = 0
            await s.standalone_telemetry()
            await asyncio.gather(*(e['task'] for e in s.RT.standalone.values() if e['task']))

    def test_the_helper_and_the_worker_are_reached_by_absolute_windows_paths(self):
        self.assertEqual(s.helper_argv('dual-5090', 'telemetry'),
                         ['ssh', '-T', '-oBatchMode=yes', '-oConnectTimeout=8', PC['ssh'], PC['python'], 'C:/Users/owner/model-deck/deck_pc.py',
                          '--models', 'D:/model-deck/models', 'telemetry'])
        self.assertEqual(self.deck.transfer_command('dual-5090', '--delete', ARTIFACT)[-7:],
                         [PC['ssh'], PC['python'], 'C:/Users/owner/model-deck/deck_transfer.py', '--root', 'D:/model-deck/models', '--delete', ARTIFACT])
        self.assertEqual((s.machine_name('dual-5090'), s.machine_name('head'), [lane['id'] for lane in s.lane_state()]),
                         ('Dual RTX 5090 desktop', 'the DGX Spark pair', ['head', 'm3-ultra', 'dual-5090']))

    async def test_gguf_profiles_run_on_the_pc_that_holds_the_copy(self):
        self.mirrored_gguf()
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 131072, 'parallel': 4, 'name': 'Qwen on the PC'})
        self.assertEqual((row['machine'], row['profile']['machine'], row['profile']['format'], row['vision'], row['toolParser']), ('dual-5090', 'dual-5090', 'GGUF', True, None))
        self.assertAlmostEqual(row['profile']['memoryGiB'], 88 * 1.05 + 4)
        self.assertEqual(self.deck.machine_names(row['profile']), ['Dual 5090'])
        cmd = self.deck.config_entry(row)['models'][row['id']]['cmd']
        self.assertEqual(cmd, 'C:/Users/owner/llama.cpp/llama-server.exe -m D:/model-deck/models/' + ARTIFACT + '/UD-IQ4_XS/Qwen-UD-IQ4_XS-00001-of-00003.gguf'
                         ' --host 127.0.0.1 --port ${PORT} -c 131072 -np 4 --fit on --jinja --metrics -kvu --mmproj D:/model-deck/models/' + ARTIFACT
                         + '/mmproj-F16.gguf --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0')
        with self.assertRaisesRegex(Conflict, 'This model is not on that machine. Choose Dual 5090.'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 8192, 'machine': 'head'})
        self.deck.db.put('artifacts', 'b' * 24, {**self.gguf_artifact(), 'id': 'b' * 24, 'format': 'safetensors'})
        with self.assertRaisesRegex(Conflict, 'Download this model to Spark 1 before creating a profile.'):
            self.deck.profile_spec({'artifactId': 'b' * 24, 'engine': 'vllm', 'context': 8192})
        with self.assertRaisesRegex(Conflict, 'computed for Spark 1'):
            await self.deck.tune_profile({'artifactId': ARTIFACT})
        self.mirrored_gguf(('head', 'dual-5090'))
        self.assertEqual(self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 8192})['machine'], 'head')
        chosen = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 8192, 'machine': 'dual-5090'})
        self.assertEqual((chosen['machine'], chosen['id'] == row['id']), ('dual-5090', False))
        self.deck.db.put('artifacts', ARTIFACT, {**self.gguf_artifact(('worker',)), 'destinations': ['worker']})
        with self.assertRaisesRegex(Conflict, 'Download this model to Spark 1 or the M3 Ultra or the Dual 5090 before creating a profile.'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 8192})

    async def test_the_mirror_of_a_pc_copy_comes_from_its_helper(self):
        artifact = self.gguf_artifact()
        self.deck.db.put('artifacts', ARTIFACT, artifact)
        source = self.root / 'pc-models'
        folder, header = self.gguf_folder(source)
        files = {'UD-IQ4_XS/Qwen-UD-IQ4_XS-00001-of-00003.gguf': {'base64': base64.b64encode(header[:-64]).decode()}, 'mmproj-F16.gguf': {'base64': ''}}
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value=files)) as helper:
            await self.deck.ensure_metadata(artifact)
        helper.assert_awaited_once_with('dual-5090', 'metadata', ARTIFACT)
        from model_deck_server.capabilities import artifact_capabilities
        capabilities = artifact_capabilities(self.deck.metadata_root(artifact), artifact)
        self.assertEqual((capabilities['contextMax'], capabilities['vision'], capabilities['thinking']), (262144, True, True))
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value={'x.gguf': {'base64': '!!'}})):
            (self.root / 'models' / '.metadata' / ARTIFACT / '.revision').unlink()
            with self.assertRaisesRegex(Conflict, 'Dual 5090 returned unreadable model metadata'):
                await self.deck.ensure_metadata(artifact)

    async def test_state_reports_the_pc_readings_disk_and_power(self):
        async def probe(*argv, timeout=30):
            return json.dumps({'total': 10**12, 'free': 5 * 10**11})
        async with self.client(self.key) as deck:
            with patch.object(s, 'read_machine', side_effect=self.reading), patch.object(self.deck, 'command', side_effect=probe):
                response = await deck.get('/bridge/model-deck/state')
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()
        machines = {m['id']: m for m in state['machines']}
        pc = machines['dual-5090']
        self.assertEqual({k: pc[k] for k in ('label', 'kind', 'engines', 'online', 'memoryTotalGiB', 'gpuMemoryTotalGiB', 'gpuMemoryUsedGiB', 'systemMemoryAvailableGiB')},
                         {'label': 'Dual 5090', 'kind': 'windows-pc', 'engines': ['llama.cpp'], 'online': True, 'memoryTotalGiB': 127.6, 'gpuMemoryTotalGiB': 63.6,
                          'gpuMemoryUsedGiB': 9.8, 'systemMemoryAvailableGiB': 50.0})
        self.assertEqual((pc['power']['control'], pc['power']['state']), (True, 'awake'))
        self.assertNotIn('power', machines['m3-ultra'])
        self.assertEqual(pc['gpus'], [{'index': 0}])
        disks = {d['id']: d for d in state['disks']}
        self.assertEqual((disks['dual-5090']['online'], disks['dual-5090']['total'], disks['dual-5090']['free']), (True, 2 * 10**12, 10**12))
        self.assertEqual({e['id']: e['available'] for e in state['engines']}['llama.cpp'], True)
        for private in (PC['ssh'], PC['python'], PC['home'], PC['models'], 'pc-one', PC['power']['mac']):
            self.assertNotIn(private, response.text)

    async def test_one_missed_probe_leaves_an_awake_pc_awake_and_asked(self):
        await self.probe()
        steady, missed = self.reading, [{'online': False}]
        async def blip(cmd):
            if missed and any(a.endswith('/deck_pc.py') for a in cmd): return missed.pop()
            return await steady(cmd)
        self.reading = blip
        await self.probe()
        self.assertFalse(missed)
        self.assertTrue(s.reachable('dual-5090'))
        self.assertEqual(s.RT.power['dual-5090']['state'], 'awake')
        self.assertTrue(s.RT.standalone['dual-5090']['reading']['online'])
        self.asked.clear()
        s.RT.catalog_at = 0
        await s.catalog()
        self.assertIn('pc-one', self.asked)

    async def test_a_machine_too_busy_for_its_probe_is_not_gone_while_its_models_answer(self):
        self.listed['pc-one'] = [{'id': 'deck-' + '5' * 16, 'name': 'x'}]
        await self.probe()
        self.pc_online, self.pc_busy = False, True
        for _ in range(3):
            await self.probe()
            self.assertTrue(s.reachable('dual-5090'))
        self.assertIsNone(s.unavailable_reason('dual-5090'))
        self.assertEqual((s.RT.power['dual-5090']['state'], s.RT.standalone['dual-5090']['reading']), ('awake', {'online': True}))
        s.RT.catalog_at = 0
        self.assertEqual([r['model'] for r in await s.running_entries()], ['deck-' + '5' * 16])
        self.pc_busy = False
        await self.probe()
        self.assertFalse(s.reachable('dual-5090'))
        self.assertEqual(s.RT.power['dual-5090']['state'], 'asleep')

    async def test_a_sleeping_pc_is_left_alone_until_it_answers_again(self):
        await self.probe()
        self.assertTrue(s.reachable('dual-5090'))
        self.pc_online = False
        await self.probe()
        self.assertFalse(s.reachable('dual-5090'))
        self.assertEqual((s.RT.power['dual-5090']['state'], s.probe_interval('dual-5090')), ('asleep', 30))
        self.listed['pc-one'] = [{'id': 'deck-' + '5' * 16, 'name': 'x'}]
        s.RT.catalog_at = 0
        self.asked.clear()
        await s.catalog()
        self.assertEqual(set(self.asked), {'mac-one'})  # One read asks the Mac for both of its lists; the sleeping PC is not asked.
        async def probe(*argv, timeout=30):
            return json.dumps({'total': 10**12, 'free': 5 * 10**11})
        with patch.object(self.deck, 'command', side_effect=probe):
            disks = {d['id']: d for d in await self.deck.disk_state(fresh=True)}
        self.assertEqual((disks['dual-5090']['online'], disks['m3-ultra']['online']), (False, True))
        self.pc_online = True
        await self.probe()
        self.assertTrue(s.reachable('dual-5090'))
        self.assertEqual(s.RT.power['dual-5090']['state'], 'awake')

    async def test_an_awake_pc_with_its_llama_swap_stopped_never_delays_a_head_request(self):
        """Local Mode on the PC: its helper still answers over SSH, but its llama-swap is stopped and the connection is
        dropped. The fleet reads used to wait out an 8-second timeout for it, three times over, before every LAN request."""
        await self.probe()
        self.assertTrue(s.reachable('dual-5090'))
        dropped, pc_reads = asyncio.Event(), []
        stream = b'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

        async def upstream(req):
            host = req.url.host
            if host == 'pc-one':
                pc_reads.append(req.url.path)
                await dropped.wait()
                raise httpx.ConnectTimeout('The connection was dropped.')
            if req.url.path == '/v1/chat/completions': return httpx.Response(200, content=stream, headers={'content-type': 'text/event-stream'})
            if req.url.path == '/v1/models': return httpx.Response(200, json={'data': [{'id': MODEL, 'name': MODEL}] if host == '127.0.0.1' else self.listed[host]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': MODEL, 'state': 'ready'}] if host == '127.0.0.1' else []})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            return httpx.Response(404)
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        chat = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}], 'max_tokens': 8, 'stream': True}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan, \
                   self.client(self.key) as deck:
            with patch.object(fleetview, 'FIRST', 0.05):
                for _ in range(3):
                    began = time.monotonic()
                    models = await asyncio.wait_for(lan.get('/v1/models'), 5)
                    running = await asyncio.wait_for(lan.get('/running'), 5)
                    reply = await asyncio.wait_for(lan.post('/v1/chat/completions', json=chat), 5)
                    self.assertLess(time.monotonic() - began, 1)
                    self.assertEqual((models.status_code, running.status_code, reply.status_code), (200, 200, 200), reply.text)
                    self.assertEqual(([m['id'] for m in models.json()['data']], [r['model'] for r in running.json()['running']]), ([MODEL], [MODEL]))
                    self.assertIn(b'"ok"', reply.content)
            self.assertEqual(sorted(pc_reads), ['/running', '/v1/models'])  # One read of the PC hangs beside the requests.
            dropped.set()
            await asyncio.wait([s.RT.views['dual-5090'].task], timeout=1)

            async def probe(*argv, timeout=30):
                return json.dumps({'total': 10**12, 'free': 5 * 10**11})
            with patch.object(s, 'read_machine', side_effect=self.reading), patch.object(self.deck, 'command', side_effect=probe):
                response = await deck.get('/bridge/model-deck/state')
        self.assertEqual(response.status_code, 200, response.text)
        machines = {m['id']: m for m in response.json()['machines']}
        self.assertEqual((machines['dual-5090']['online'], machines['dual-5090']['serving'], machines['m3-ultra']['serving']), (True, False, True))
        self.assertNotIn('serving', machines['head'])

    async def test_power_and_download_actions_take_an_empty_body(self):
        ident = 'c' * 24
        self.deck.db.put('downloads', ident, {'id': ident, 'status': 'paused', 'createdAt': 1.0, 'generation': 0, 'destinations': ['dual-5090'], 'targets': {}})
        async with self.client(self.key) as deck:  # The setup guide's curl sends no body at all.
            with patch.object(self.deck, 'machine_helper', AsyncMock(return_value={'sleeping': True})):
                response = await deck.post('/bridge/model-deck/machines/dual-5090/sleep', headers={'Content-Type': 'application/json'})
            self.assertEqual((response.status_code, response.json()['power']['state']), (200, 'sleeping'), response.text)
            response = await deck.post(f'/bridge/model-deck/downloads/{ident}/cancel')
            self.assertEqual((response.status_code, self.deck.db.get('downloads', ident)['status']), (200, 'cancelled'), response.text)
            self.assertEqual((await deck.post('/bridge/model-deck/models/tune')).json()['error']['message'], 'Send valid JSON.')

    async def test_wake_sends_magic_packets_and_sleep_goes_through_the_helper(self):
        sent = []
        with patch('model_deck_server.power.send_magic_packets', side_effect=lambda mac, broadcast, count=3: sent.append((mac, broadcast))):
            await self.probe()
            self.pc_online = False
            await self.probe()
            async with self.client(self.key) as deck:
                response = await deck.post('/bridge/model-deck/machines/dual-5090/wake', json={})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual((response.json()['power']['state'], sent), ('waking', [('00:00:5e:00:53:01', '192.0.2.255')]))
                self.assertEqual((s.probe_interval('dual-5090'), s.RT.standalone['dual-5090']['due']), (4, 0))
                self.assertEqual((await deck.post('/bridge/model-deck/machines/m3-ultra/wake', json={})).status_code, 409)
                self.assertEqual((await deck.post('/bridge/model-deck/machines/dual-5090/sleep', json={})).status_code, 409)  # not answering
                self.pc_online = True
                await self.probe()
                self.assertEqual(s.RT.power['dual-5090']['state'], 'awake')
                s.RT.requests['req'] = {'lease': None, 'model': 'x', 'machine': 'dual-5090', 'task': None, 'deadline': 0, 'cold': False}
                refused = await deck.post('/bridge/model-deck/machines/dual-5090/sleep', json={})
                self.assertEqual((refused.status_code, 'serving a request' in refused.json()['error']['message']), (409, True))
                del s.RT.requests['req']
                self.deck.db.put('downloads', 'c' * 24, {'id': 'c' * 24, 'status': 'downloading', 'destinations': ['dual-5090'], 'targets': {}})
                refused = await deck.post('/bridge/model-deck/machines/dual-5090/sleep', json={})
                self.assertEqual((refused.status_code, 'Pause it' in refused.json()['error']['message']), (409, True))
                self.deck.db.delete('downloads', 'c' * 24)
                with patch.object(self.deck, 'machine_helper', AsyncMock(return_value={'sleeping': True})) as helper:
                    response = await deck.post('/bridge/model-deck/machines/dual-5090/sleep', json={})
                self.assertEqual((response.status_code, response.json()['power']['state']), (200, 'sleeping'))
                helper.assert_awaited_once_with('dual-5090', 'sleep', timeout=12, lenient=True)
                self.pc_online = False
                await self.probe()
                self.assertEqual(s.RT.power['dual-5090']['state'], 'asleep')
                s.RT.power['dual-5090'] = {'state': 'waking', 'since': time.time() - 200}
                await self.probe()
                self.assertEqual((s.RT.power['dual-5090']['state'], 'did not answer' in s.RT.power['dual-5090']['note']), ('asleep', True))
        audits = [r['action'] for r in s.DB.query("SELECT action FROM audit WHERE action LIKE 'deck.machine-%' ORDER BY rowid")]
        self.assertEqual(audits, ['deck.machine-wake', 'deck.machine-sleep'])

    async def test_wake_retries_without_browser_polling_until_the_helper_answers(self):
        self.pc_online = False
        await self.probe()
        sent = []

        def send(*args):
            sent.append(args)
            if len(sent) == 2:
                raise OSError('temporary network failure')
            if len(sent) == 3:
                self.pc_online = True

        with patch('model_deck_server.power.WAKE_INTERVAL', 0.01), patch('model_deck_server.power.send_magic_packets', side_effect=send), \
                patch.object(s, 'read_machine', side_effect=self.reading):
            await self.deck.wake_machine('dual-5090')
            await asyncio.wait_for(self.deck.wake_tasks['dual-5090'], 1)
        self.assertEqual(sent, [(PC['power']['mac'], PC['power']['broadcast'])] * 3)
        self.assertEqual(s.RT.power['dual-5090']['state'], 'awake')
        self.assertEqual(self.deck.wake_tasks, {})

    async def test_repeated_wake_clicks_share_one_attempt_and_deadline(self):
        self.pc_online = False
        await self.probe()
        with patch('model_deck_server.power.send_magic_packets') as send:
            first = await self.deck.wake_machine('dual-5090')
            task = self.deck.wake_tasks['dual-5090']
            second = await self.deck.wake_machine('dual-5090')
            self.assertEqual(first, second)
            self.assertIs(self.deck.wake_tasks['dual-5090'], task)
            send.assert_called_once()
            await self.deck.close()
        self.assertTrue(task.cancelled())

    async def test_wake_retries_expire_without_a_browser_or_an_answer(self):
        self.pc_online = False
        await self.probe()
        with patch('model_deck_server.power.WAKE_INTERVAL', 0.01), patch.object(s, 'WAKE_LIMIT', 0.04), \
                patch('model_deck_server.power.send_magic_packets') as send, patch.object(s, 'read_machine', side_effect=self.reading):
            await self.deck.wake_machine('dual-5090')
            await asyncio.wait_for(self.deck.wake_tasks['dual-5090'], 1)
        self.assertGreater(send.call_count, 1)
        self.assertEqual(s.RT.power['dual-5090']['state'], 'asleep')
        self.assertIn('did not answer', s.RT.power['dual-5090']['note'])
        self.assertEqual(self.deck.wake_tasks, {})

    async def test_sleep_cancels_wake_retries_before_calling_the_helper(self):
        self.pc_online = False
        await self.probe()
        with patch('model_deck_server.power.WAKE_INTERVAL', 0.01), patch('model_deck_server.power.send_magic_packets') as send:
            await self.deck.wake_machine('dual-5090')
            task = self.deck.wake_tasks['dual-5090']
            self.pc_online = True
            await self.probe()

            async def sleeping(*args, **kwargs):
                await asyncio.sleep(0.03)
                self.assertTrue(task.cancelled())
                send.assert_called_once()
                return {'sleeping': True}

            with patch.object(self.deck, 'machine_helper', side_effect=sleeping):
                await self.deck.sleep_machine('dual-5090')
        self.assertEqual(s.RT.power['dual-5090']['state'], 'sleeping')
        self.assertEqual(self.deck.wake_tasks, {})

    async def test_a_lenient_helper_call_keeps_the_answer_of_a_connection_the_sleep_ended(self):
        class Stdout:
            async def readline(self): return b'{"sleeping": true}\n'

        class Process:
            returncode = 255
            stdout = Stdout()
            async def communicate(self, data=None):
                await asyncio.sleep(3600)  # The connection to a sleeping machine never closes on its own.

        class Answering(Process):
            async def communicate(self, data=None): return b'{"sleeping": true}\n', b''
        procs = [Process(), Answering(), Process()]
        async def spawn(*argv, **kwargs): return procs.pop(0)
        with patch('model_deck_server.deck.asyncio.create_subprocess_exec', side_effect=spawn):
            self.assertEqual(await self.deck.machine_helper('dual-5090', 'sleep', timeout=12, lenient=True), {'sleeping': True})
            with self.assertRaisesRegex(Conflict, 'The Dual 5090 operation failed. Check the machine and retry.'):
                await self.deck.machine_helper('dual-5090', 'telemetry')
            with self.assertRaisesRegex(Conflict, 'The Dual 5090 did not answer in time'):
                await self.deck.machine_helper('dual-5090', 'telemetry', timeout=0.05)
