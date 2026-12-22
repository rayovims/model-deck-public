import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import support
from model_deck_server import ninfer as deck_ninfer
import deck_ninfer_launcher
import test_mac as fixture
from support import s, Conflict
from model_deck_server.fleet import parse

PC = {'id': 'test-pc', 'name': 'Test GPU PC', 'label': 'Test PC', 'kind': 'windows-pc', 'role': 'standalone',
      'ssh': 'owner@pc', 'swapUrl': 'http://pc:9293', 'python': 'C:/Python/python.exe', 'home': 'C:/Users/owner', 'models': 'D:/models'}
LINUX = {'id': 'test-linux', 'name': 'Test Linux GPU PC', 'label': 'Test Linux', 'kind': 'linux-pc', 'role': 'standalone',
         'ssh': 'owner@linux', 'swapUrl': 'http://linux:9293', 'python': '/usr/bin/python3', 'home': '/home/owner',
         'models': '/home/owner/model-deck/models'}
FLEET = parse({'machines': fixture.SPARKS + [PC, LINUX], 'groups': fixture.PAIR}, '/home/owner')
SHA = '74d2c57145e6ff11d1d2faa79594477f9bc903a611af1fb20218189fbbb77d82'


class LauncherTests(unittest.TestCase):
    def test_selected_physical_gpu_is_isolated_as_logical_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            binary = root / 'ninfer-serve'
            binary.write_bytes(b'verified binary')
            (root / 'ninfer-runtime.json').write_text(json.dumps({
                'binary': str(binary), 'sha256': hashlib.sha256(binary.read_bytes()).hexdigest()}))
            model = root / ('c' * 24) / 'model.ninfer'
            model.parent.mkdir()
            model.touch()
            (model.parent / '.model-deck.json').write_text('{}')
            ident = 'deck-' + 'd' * 16
            settings = {'device': 1, 'kvCapacity': 'auto', 'kvDtype': 'fp8', 'prefillChunk': 1024,
                        'hostKvMiB': 8192, 'deviceStateSlots': 1, 'hostStateSlots': 8, 'speculation': 'none',
                        'vision': True, 'preserveThinking': True, 'cudaGraphs': True, 'prefixReuse': True}
            spec = base64.urlsafe_b64encode(json.dumps({'model': ident, 'path': str(model),
                'context': 131072, 'parallel': 2, 'settings': settings}).encode()).decode()
            child = Mock(pid=321)
            child.wait.return_value = 0
            with patch.object(deck_ninfer_launcher, 'ROOT', root), patch.object(deck_ninfer_launcher, 'STATE', root / 'state'), \
                    patch.object(deck_ninfer_launcher, 'process_start', return_value='123'), \
                    patch.object(deck_ninfer_launcher.subprocess, 'Popen', return_value=child) as launch:
                self.assertEqual(deck_ninfer_launcher.start(ident, 5800, spec), 0)
            args = launch.call_args.args[0]
            self.assertEqual(args[args.index('--device') + 1], '0')
            self.assertEqual(launch.call_args.kwargs['env']['CUDA_VISIBLE_DEVICES'], '1')
            self.assertEqual(launch.call_args.kwargs['env']['CUDA_DEVICE_ORDER'], 'PCI_BUS_ID')
            self.assertTrue(launch.call_args.kwargs['start_new_session'])
            self.assertFalse((root / 'state' / (ident + '.json')).exists())


class NInferTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.MacFleetTests.asyncSetUp
    asyncTearDown = fixture.MacFleetTests.asyncTearDown

    def artifact(self):
        artifact = {'id': 'c' * 24, 'repo': 'neroued/Qwen3.8-27B-nvfp4-NInfer', 'revision': 'b' * 40,
                    'format': 'ninfer', 'name': 'Qwen3.8-27B NVFP4', 'destinations': ['test-pc'],
                    'total': 23719715844, 'files': [{'name': 'qwen3_8_27b_nvfp4.ninfer', 'size': 23719715844, 'sha256': SHA}]}
        self.deck.db.put('artifacts', artifact['id'], artifact)
        return artifact

    def profile(self, **changes):
        artifact = self.artifact()
        with patch.object(s, 'FLEET', FLEET):
            return self.deck.profile_spec({'artifactId': artifact['id'], 'engine': 'ninfer', 'context': 131072,
                                           'parallel': 2, 'ninfer': {'device': 1}, **changes})

    async def test_profile_preserves_identity_settings_and_stops_its_own_process(self):
        row = self.profile()
        self.deck.db.put('profiles', row['id'], row)
        with patch.object(s, 'FLEET', FLEET):
            changed = self.deck.profile_spec({'model': row['id'], 'context': 262144, 'parallel': 4,
                                             'ninfer': {**row['ninfer'], 'kvDtype': 'nvfp4'}})
            entry = self.deck.config_entry(changed)['models'][row['id']]
        self.assertEqual(changed['id'], row['id'])
        self.assertEqual(changed['ninfer']['device'], 1)
        self.assertEqual(changed['profile']['ninferDevice'], 1)
        self.assertTrue(changed['profile']['diagnostic'])
        self.assertEqual(entry['checkEndpoint'], '/health')
        self.assertIn('stop ' + row['id'], entry['cmdStop'])
        payload = json.loads(base64.urlsafe_b64decode(entry['cmd'].split()[-1]))
        self.assertEqual(payload['settings']['speculation'], 'dflash2')
        self.assertEqual(payload['path'], '/mnt/d/models/' + row['artifactId'] + '/qwen3_8_27b_nvfp4.ninfer')
        self.assertEqual(payload['context'], 262144)
        other = self.profile(ninfer={'device': 0})
        self.assertNotEqual(other['id'], row['id'])

    async def test_a_linux_pc_runs_the_launcher_natively_from_its_own_copy(self):
        artifact = self.artifact()
        artifact['destinations'] = ['test-pc', 'test-linux']
        self.deck.db.put('artifacts', artifact['id'], artifact)
        with patch.object(s, 'FLEET', FLEET):
            row = self.deck.profile_spec({'artifactId': artifact['id'], 'engine': 'ninfer', 'context': 131072, 'parallel': 2,
                                          'machine': 'test-linux'})
            entry = self.deck.config_entry(row)['models'][row['id']]
            self.assertEqual(s.helper_argv('test-linux', 'telemetry')[-5:],
                             ['/usr/bin/python3', '/home/owner/model-deck/deck_pc.py', '--models', '/home/owner/model-deck/models', 'telemetry'])
            self.assertEqual(self.deck.transfer_command('test-linux')[-4:],
                             ['/usr/bin/python3', '/home/owner/model-deck/deck_transfer.py', '--root', '/home/owner/model-deck/models'])
            windows = self.deck.profile_spec({'artifactId': artifact['id'], 'engine': 'ninfer', 'context': 131072, 'parallel': 2})
            with self.assertRaisesRegex(Conflict, 'Windows or Linux PC'):
                self.deck.profile_spec({'artifactId': artifact['id'], 'engine': 'ninfer', 'context': 131072, 'machine': 'head'})
        self.assertEqual((row['machine'], windows['machine']), ('test-linux', 'test-pc'))
        self.assertNotEqual(row['id'], windows['id'])
        self.assertEqual(entry['cmd'].split()[:4], ['/usr/bin/python3', '/home/owner/model-deck/deck_ninfer_launcher.py', 'start', row['id']])
        self.assertEqual(entry['cmdStop'], '/usr/bin/python3 /home/owner/model-deck/deck_ninfer_launcher.py stop ' + row['id'])
        payload = json.loads(base64.urlsafe_b64decode(entry['cmd'].split()[-1]))
        self.assertEqual(payload['path'], '/home/owner/model-deck/models/' + artifact['id'] + '/qwen3_8_27b_nvfp4.ninfer')
        self.assertEqual(self.deck.machine_state(FLEET.by_id['test-linux'], {'ninferAvailable': True}, [])['engines'], ['llama.cpp', 'ninfer'])

    async def test_capabilities_and_wire_translation(self):
        row = self.profile()
        self.deck.db.put('profiles', row['id'], row)
        caps = self.deck.capabilities(row['id'])
        self.assertEqual(caps['parallelMax'], 8)
        self.assertTrue(caps['vision'] and caps['tools'])
        self.assertEqual(caps['reasoningFormat'], 'top-level')
        self.assertEqual(self.deck.reasoning_payload(row['id'], {'thinking': False}), {'enable_thinking': False})
        wire, fields = self.deck.live_fields(row['id'], {'stream': True})
        self.assertTrue(wire['return_progress'] and wire['timings_per_token'])
        self.assertNotIn('continuous_usage_stats', wire)
        self.assertEqual(set(fields), {'return_progress', 'timings_per_token'})

    async def test_only_selected_gpu_memory_counts(self):
        row = self.profile()
        reading = {'ninferAvailable': True, 'memoryAvailableGiB': 130, 'memoryTotalGiB': 160,
                   'systemMemoryAvailableGiB': 60, 'gpus': [
                       {'index': 0, 'name': 'RTX 5090', 'memoryTotalGiB': 31.8, 'memoryUsedGiB': 0},
                       {'index': 1, 'name': 'RTX 5090', 'memoryTotalGiB': 31.8, 'memoryUsedGiB': 28}]}
        with patch.object(s, 'FLEET', FLEET), patch.object(self.deck, 'machine_helper', AsyncMock(return_value=reading)):
            memory = await self.deck.machine_memory(row['profile'])
            self.assertAlmostEqual(memory[0][0], 3.8)
            self.assertEqual(memory[0][1], 31.8)
            await self.deck.prepare_metadata({'artifactId': row['artifactId'], 'engine': 'ninfer', 'ninfer': {'device': 1}})
            reading['gpus'][1]['name'] = 'RTX 4090'
            with self.assertRaisesRegex(Conflict, '5090'):
                await self.deck.machine_memory(row['profile'])

    async def test_rejects_unsupported_artifacts_and_settings(self):
        artifact = self.artifact()
        for options in ({'speculation': 'dflash'}, {'speculation': 'mtp', 'draftTokens': 6}, {'kvDtype': 'bad'},
                        {'device': True}, {'vision': 'true'}, {'kvCapacity': 300000}, {'command': 'arbitrary'}):
            with self.subTest(options=options), self.assertRaises(Conflict):
                deck_ninfer.settings(options, artifact)
        with self.assertRaisesRegex(Conflict, '1 to 8'):
            self.profile(parallel=9)
        artifact['files'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(Conflict, 'not qualified'):
            deck_ninfer.identity(artifact)

    async def test_repository_discovers_pinned_native_file(self):
        manifest = {'id': 'neroued/Qwen3.8-27B-nvfp4-NInfer', 'sha': 'b' * 40, 'tags': ['ninfer'], 'siblings': [
            {'rfilename': 'qwen3_8_27b_nvfp4.ninfer', 'size': 23719715844,
             'lfs': {'size': 23719715844, 'sha256': SHA}, 'blobId': 'a' * 40}]}
        with patch.object(self.deck, 'hub_json', AsyncMock(return_value=manifest)):
            result = await self.deck.repository(manifest['id'])
        self.assertEqual(result['options'][0]['format'], 'ninfer')
        self.assertEqual(result['files'][0]['sha256'], SHA)
        self.assertEqual(result['summary']['formats'], ['ninfer'])
