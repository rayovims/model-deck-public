import asyncio
import base64
import hashlib
import http.server
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, Conflict
from test_pc import gguf_bytes
import deck_mac
from model_deck_server.capabilities import artifact_capabilities
from model_deck_server.insights import runtime_metrics
from model_deck_server.fleet import parse

MAC_SWAP = 'http://mac:9293'
WORKER = 'owner@192.0.2.12'
SPARKS = [{'id': 'head', 'name': 'DGX Spark 1', 'label': 'Spark 1', 'kind': 'dgx-spark', 'role': 'head'},
          {'id': 'worker', 'name': 'DGX Spark 2', 'label': 'Spark 2', 'kind': 'dgx-spark', 'role': 'partner', 'ssh': WORKER}]
PAIR = [{'id': 'spark-pair', 'name': 'DGX Spark pair', 'label': 'Spark pair', 'members': ['head', 'worker']}]
MAC = {'id': 'm3-ultra', 'name': 'Mac Studio M3 Ultra', 'label': 'M3 Ultra', 'kind': 'mac-studio', 'role': 'standalone',
       'ssh': 'owner@mac', 'swapUrl': MAC_SWAP, 'python': '/Users/owner/mlx-env/bin/python3', 'home': '/Users/owner'}
WITH_MAC = parse({'machines': SPARKS + [MAC], 'groups': PAIR}, '/home/owner')
WITHOUT_MAC = parse({'machines': SPARKS, 'groups': PAIR}, '/home/owner')
ARTIFACT = 'a' * 24
CONFIG = {'architectures': ['Qwen4ExpForConditionalGeneration'], 'model_type': 'qwen4_exp', 'vision_config': {'depth': 2},
          'text_config': {'model_type': 'qwen4_exp', 'max_position_embeddings': 262144}}
TEMPLATE = '{% if tools %}{{ tools }}{% endif %}{% if enable_thinking %}<think>{% endif %}'
DEEPSEEK_TEMPLATE = ('{% if not thinking is defined %}{% set thinking = enable_thinking is defined and enable_thinking %}{% endif %}'
                     '{% if tools %}{{ tools }}{% endif %}{% if thinking and reasoning_effort == "max" %}Reasoning Effort: max{% endif %}')
SHARDS = ['UD-IQ4_XS/DeepSeek-V4-Flash-UD-IQ4_XS-00001-of-00004.gguf'] + [f'UD-IQ4_XS/DeepSeek-V4-Flash-UD-IQ4_XS-0000{n}-of-00004.gguf' for n in (2, 3, 4)]
DEEPSEEK_HEADER = gguf_bytes({'general.architecture': 'deepseek4', 'deepseek4.context_length': 1048576, 'tokenizer.chat_template': DEEPSEEK_TEMPLATE})


class MacFleetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.key = 'deck-test-' + 'd' * 40
        support.configure(self.root, machines=SPARKS + [MAC], groups=PAIR, resident=True)
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.mac_online = True
        self.mac_models = []
        self.mac_running = []
        self.chat_hosts = []
        self.mac_unloads = []

        def upstream(req):
            if req.url.path == '/v1/chat/completions':
                self.chat_hosts.append(req.url.host)
                if req.url.host != 'mac': return httpx.Response(404, json={'error': 'unknown model'})
                body = b'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":null}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                return httpx.Response(200, content=body, headers={'content-type': 'text/event-stream'})
            if req.url.host == 'mac':
                if not self.mac_online: raise httpx.ConnectError('The Mac is asleep.')
                if req.url.path == '/v1/models': return httpx.Response(200, json={'data': self.mac_models})
                if req.url.path == '/running': return httpx.Response(200, json={'running': self.mac_running})
                if req.method == 'POST' and req.url.path.startswith('/api/models/unload/'):
                    self.mac_unloads.append(req.url.path.rpartition('/')[2])
                    return httpx.Response(200, text='OK')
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

    def mlx_artifact(self, destinations=('m3-ultra',)):
        artifact = {'id': ARTIFACT, 'repo': 'orcarouter/Qwen3.8-Flash-Next-MLX', 'revision': 'b' * 40, 'name': 'MLX weights, tokenizer and configuration',
                    'format': 'mlx', 'files': [{'name': 'config.json', 'size': 100, 'sha256': None, 'oid': 'c' * 40},
                                               {'name': 'chat_template.jinja', 'size': 100, 'sha256': None, 'oid': 'c' * 40},
                                               {'name': 'model-00001-of-00002.safetensors', 'size': 87 * 1024**3, 'sha256': 'e' * 64, 'oid': 'c' * 40},
                                               {'name': 'model-00002-of-00002.safetensors', 'size': 75 * 1024**3, 'sha256': 'e' * 64, 'oid': 'c' * 40}],
                    'total': 162 * 1024**3, 'destinations': list(destinations), 'completedAt': 1.0}
        self.deck.db.put('artifacts', ARTIFACT, artifact)
        folder = self.deck.metadata_root(artifact) / ARTIFACT
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'config.json').write_text(json.dumps(CONFIG))
        (folder / 'chat_template.jinja').write_text(TEMPLATE)
        return artifact

    def gguf_artifact(self, destinations=('m3-ultra',)):
        """A DeepSeek V4 GGUF the way the head sees a Mac-only copy: its first shard mirrored up to the end of its header."""
        artifact = {'id': ARTIFACT, 'repo': 'unsloth/DeepSeek-V4-Flash-0731-GGUF', 'revision': 'b' * 40, 'name': 'UD-IQ4_XS', 'format': 'gguf',
                    'files': [{'name': n, 'size': 10, 'sha256': 'e' * 64, 'oid': None} for n in SHARDS],
                    'total': 127 * 1024**3, 'destinations': list(destinations), 'completedAt': 1.0}
        self.deck.db.put('artifacts', ARTIFACT, artifact)
        first = self.deck.metadata_root(artifact) / ARTIFACT / SHARDS[0]
        first.parent.mkdir(parents=True, exist_ok=True)
        first.write_bytes(DEEPSEEK_HEADER[:-64])
        return artifact

    def mac_profile(self, ident='deck-' + 'f' * 16):
        row = {'id': ident, 'name': 'Qwen MLX', 'artifactId': ARTIFACT, 'engine': 'mlx', 'machine': 'm3-ultra', 'parallel': 4,
               'profile': {'context': 262144, 'nodes': 1, 'concurrency': 4, 'format': 'MLX', 'ttl': 0, 'memoryGiB': 178.1, 'diagnostic': True, 'machine': 'm3-ultra'}}
        self.deck.db.put('profiles', ident, row)
        return row

    async def test_catalog_and_running_include_the_mac_and_survive_it_offline(self):
        row = self.mac_profile()
        self.mac_models = [{'id': row['id'], 'name': 'Qwen MLX · 262144 ctx'}]
        self.mac_running = [{'model': row['id'], 'state': 'ready'}]
        catalog = {m['id']: m for m in await s.catalog()}
        self.assertEqual(catalog[MODEL]['machine'], 'head')
        self.assertEqual(catalog[row['id']]['machine'], 'm3-ultra')
        self.assertEqual(await s.running(), [row['id']])
        self.assertEqual(s.swap_base(row['id']), MAC_SWAP)
        self.assertEqual(s.swap_base(MODEL), s.LLAMA)
        with patch.object(s, 'read_machine', AsyncMock(return_value={'online': True})):
            self.assertEqual((await s.status())['running'], [row['id']])
        self.mac_online = False
        await support.read_fleet()  # The Mac's next background read finds it asleep.
        s.RT.catalog_at = 0
        self.assertEqual([m['id'] for m in await s.catalog()], [MODEL])
        self.assertEqual(await s.running(), [])
        self.assertEqual(s.helper_argv('m3-ultra', 'telemetry')[-4:], ['owner@mac', '/Users/owner/mlx-env/bin/python3', 'model-deck/deck_mac.py', 'telemetry'])

    async def state_while(self, helper):
        """deck.state() while the Mac's helper answers with helper and its llama-swap refuses connections."""
        row = self.mac_profile()
        self.mac_online = False
        with patch.object(s, 'read_machine', AsyncMock(return_value=helper)), patch.object(self.deck, 'disk_state', AsyncMock(return_value=[])):
            state = await self.deck.state()
        return row, {m['id']: m for m in state['models']}, {m['id']: m for m in state['machines']}

    async def test_a_mac_that_does_not_answer_still_lists_its_profiles_as_unavailable(self):
        row, models, machines = await self.state_while({'online': False})
        self.assertFalse(machines['m3-ultra']['online'])
        mac = models[row['id']]
        self.assertEqual((mac['machine'], mac['name'], mac['engine'], mac['managed'], mac['status'], mac['available']),
                         ('m3-ultra', 'Qwen MLX', 'mlx', True, 'unloaded', False))
        self.assertEqual(mac['unavailableReason'], 'Mac Studio M3 Ultra is not answering. Check that it is on and connected, or choose a model on another machine.')
        self.assertTrue(models[MODEL]['available'])
        with patch.dict(s.RT.power, {'m3-ultra': {'state': 'asleep', 'since': 0}}):
            self.assertEqual(s.unavailable_reason('m3-ultra'), 'Mac Studio M3 Ultra is asleep. Wake it in Machines, or choose a model on another machine.')

    async def test_an_awake_mac_whose_runtime_is_down_lists_its_profiles_as_unavailable(self):
        row, models, machines = await self.state_while({'online': True})
        self.assertEqual((machines['m3-ultra']['online'], machines['m3-ultra']['serving']), (True, False))
        mac = models[row['id']]
        self.assertEqual((mac['machine'], mac['status'], mac['available']), ('m3-ultra', 'unloaded', False))
        self.assertEqual(mac['unavailableReason'], "Mac Studio M3 Ultra is on, but its model runtime is not answering, so its models can't load until it does.")

    async def test_a_model_on_a_mac_that_does_not_answer_is_refused_with_the_mac_named(self):
        row = self.mac_profile()
        with patch.object(s, 'read_machine', AsyncMock(return_value={'online': False})):
            await s.standalone_telemetry()
        with self.assertRaisesRegex(Conflict, '^Mac Studio M3 Ultra is not answering'):
            await s.require_model(row['id'])
        with self.assertRaisesRegex(Conflict, 'not in the qualified live catalog'):
            await s.require_model('deck-' + '0' * 16)

    async def test_mlx_profile_targets_the_mac_and_launches_mlx_vlm_there(self):
        self.mlx_artifact()
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 262144, 'name': 'Qwen MLX'})
        self.assertEqual((row['machine'], row['profile']['machine'], row['profile']['format'], row['profile']['nodes']), ('m3-ultra', 'm3-ultra', 'MLX', 1))
        self.assertAlmostEqual(row['profile']['memoryGiB'], 162 * 1.05 + 8)
        self.assertTrue(row['vision'])
        self.assertEqual(row['toolParser'], 'qwen3_xml')
        entry = self.deck.config_entry(row)['models'][row['id']]
        self.assertEqual(entry['cmd'], '/Users/owner/mlx-env/bin/python3 -m mlx_vlm.server --model /Users/owner/models/model-deck/' + ARTIFACT
                         + ' --host 127.0.0.1 --port ${PORT} --max-num-seqs 4 --max-tokens 32768')
        self.assertEqual((entry['env'], entry['checkEndpoint'], entry['ttl']), (['HF_HUB_OFFLINE=1'], '/health', 0))
        self.assertEqual(entry['useModelName'], '/Users/owner/models/model-deck/' + ARTIFACT)
        smaller = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 8192, 'parallel': 2})
        self.assertIn('--max-num-seqs 2 --max-tokens 32768 --max-kv-size 8192', self.deck.config_entry(smaller)['models'][smaller['id']]['cmd'])
        self.assertEqual(self.deck.profiles()[row['id']]['machine'], 'm3-ultra') if self.deck.db.put('profiles', row['id'], row) is None else None
        with self.assertRaisesRegex(Conflict, 'MLX for an MLX snapshot'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'vllm', 'context': 4096})
        self.mlx_artifact(destinations=('head',))
        with self.assertRaisesRegex(Conflict, 'to the M3 Ultra'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 4096})
        with patch.object(s, 'FLEET', WITHOUT_MAC), self.assertRaisesRegex(Conflict, 'No Mac Studio is connected'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 4096})
        with self.assertRaisesRegex(Conflict, 'Automatic settings are not available for MLX'):
            await self.deck.tune_profile({'artifactId': ARTIFACT})

    async def test_native_mlx_uses_model_deck_context_parallelism_and_residency(self):
        self.mlx_artifact()
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 32768, 'parallel': 3})
        native = {'binary': '/opt/mlx-serve/v26.9.6/mlx-serve', 'mtp': True}
        registry = parse({'machines': SPARKS + [{**MAC, 'mlxServe': native}], 'groups': PAIR}, '/home/owner')
        with self.assertRaisesRegex(Conflict, 'Install mlx-serve'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 32768, 'mlxRuntime': 'mlx-serve'})
        with patch.object(s, 'FLEET', registry):
            legacy = row
            row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 32768, 'parallel': 3, 'mlxRuntime': 'mlx-serve'})
            self.assertNotEqual(row['id'], legacy['id'])
            self.assertIn('-m mlx_vlm.server', self.deck.config_entry(legacy)['models'][legacy['id']]['cmd'])
            config = self.deck.config_entry(row)
            entry = config['models'][row['id']]
            self.assertEqual(entry['cmd'], native['binary'] + ' --model /Users/owner/models/model-deck/' + ARTIFACT
                             + ' --serve --host 127.0.0.1 --port ${PORT} --ctx-size 32768 --max-concurrent 3'
                             + ' --max-tokens 32768 --max-resident-models 1 --metrics --mtp')
            self.assertEqual((entry['checkEndpoint'], entry['useModelName'], entry['ttl']), ('/health', 'mlx-serve', 0))
            self.assertEqual(config['groups'][row['id']], {'swap': True, 'exclusive': False, 'members': [row['id']]})
            registry.by_id[MAC['id']]['mlxServe']['mtp'] = False
            self.assertTrue(self.deck.config_entry(row)['models'][row['id']]['cmd'].endswith('--no-mtp'))
            self.deck.db.put('profiles', row['id'], row)
            self.assertEqual(self.deck.reasoning_payload(row['id'], {'thinking': False}), {'enable_thinking': False})
            edited = self.deck.profile_spec({'model': row['id'], 'context': 16384, 'parallel': 2})
            self.assertEqual((edited['id'], edited['mlxRuntime']), (row['id'], 'mlx-serve'))
            artifact = self.deck.db.get('artifacts', ARTIFACT)
            artifact['files'].append({'name': 'ngram_table.bin', 'size': 100, 'sha256': 'e' * 64, 'oid': 'c' * 40})
            self.deck.db.put('artifacts', ARTIFACT, artifact)
            chosen = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 32768})
            self.assertEqual(chosen['mlxRuntime'], 'mlx-serve')
            with self.assertRaisesRegex(Conflict, 'needs mlx-serve'):
                self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 32768, 'mlxRuntime': 'mlx-vlm'})
            with self.assertRaisesRegex(Conflict, 'Choose mlx-vlm or mlx-serve'):
                self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 32768, 'mlxRuntime': 'unknown'})

    async def test_gguf_profile_targets_the_mac_and_launches_llama_server_there(self):
        self.gguf_artifact()
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 262144, 'name': 'DeepSeek V4 Flash'})
        self.assertEqual((row['machine'], row['profile']['machine'], row['profile']['format'], row['parallel']), ('m3-ultra', 'm3-ultra', 'GGUF', 4))
        self.assertAlmostEqual(row['profile']['memoryGiB'], 127 * 1.05 + 4)
        # Unlike the MLX profiles that predate the registry, a GGUF on the M3 Ultra carries its machine in its ID.
        self.assertEqual(row['id'], 'deck-' + hashlib.sha256((ARTIFACT + ':llama.cpp:262144:False:0.8:False:m3-ultra').encode()).hexdigest()[:16])
        entry = self.deck.config_entry(row)['models'][row['id']]
        self.assertEqual(entry['cmd'], '/Users/owner/llama.cpp/llama-server -m /Users/owner/models/model-deck/' + ARTIFACT + '/' + SHARDS[0]
                         + ' --host 127.0.0.1 --port ${PORT} -c 262144 -np 4 --fit on --jinja --metrics -kvu'
                         + ' --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0')
        self.assertEqual((entry['ttl'], entry['name']), (0, 'DeepSeek V4 Flash · 262144 ctx'))
        self.deck.db.put('profiles', row['id'], row)
        capabilities = self.deck.capabilities(row['id'])
        self.assertEqual((capabilities['thinking'], capabilities['effortLevels'], capabilities['tools'], capabilities['contextMax'], capabilities['thinkingKey']),
                         (True, ['high', 'max'], True, 262144, 'enable_thinking'))
        self.assertEqual(self.deck.reasoning_payload(row['id'], {'reasoning_effort': 'max', 'thinking': True}),
                         {'chat_template_kwargs': {'reasoning_effort': 'max', 'enable_thinking': True}})
        self.assertEqual(self.deck.machine_state(WITH_MAC.by_id['m3-ultra'], {}, [])['engines'], ['mlx', 'llama.cpp'])
        self.gguf_artifact(destinations=('worker',))
        with self.assertRaisesRegex(Conflict, 'to Spark 1 or the M3 Ultra before creating a profile'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 4096})

    async def test_transfers_reach_the_mac_over_ssh_and_deletion_respects_each_machines_profiles(self):
        self.assertEqual(self.deck.transfer_command('m3-ultra', '--delete', ARTIFACT)[-7:],
                         ['owner@mac', '/Users/owner/mlx-env/bin/python3', 'model-deck/deck_transfer.py', '--root', '/Users/owner/models/model-deck', '--delete', ARTIFACT])
        self.assertEqual(self.deck.transfer_command('worker')[-3:], ['owner@192.0.2.12', 'python3', 'model-deck/deck_transfer.py'])
        repo = {'repo': 'a/b', 'revision': 'c' * 40, 'options': [{'id': 'snapshot', 'label': 'x', 'format': 'mlx', 'size': 10, 'fileCount': 1, 'files': ['config.json']}],
                'files': [{'name': 'config.json', 'size': 10, 'sha256': None, 'oid': 'd' * 40}]}
        disks = [{'id': 'head', 'name': 'DGX Spark 1', 'online': True, 'total': 10**12, 'free': 10**12, 'reserved': 0},
                 {'id': 'm3-ultra', 'name': 'Mac Studio M3 Ultra', 'online': True, 'total': 10**12, 'free': 10**12, 'reserved': 0}]
        with patch.object(self.deck, 'repository', AsyncMock(return_value=repo)), patch.object(self.deck, 'disk_state', AsyncMock(return_value=disks)), \
             patch.object(self.deck, 'tick', AsyncMock()):
            row = await self.deck.download({'repo': 'a/b', 'option': 'snapshot', 'destination': 'm3-ultra'})
            self.assertEqual(row['destinations'], ['m3-ultra'])
            with self.assertRaisesRegex(Conflict, 'Choose Spark 1, Spark 2, M3 Ultra or the Spark pair.'):
                await self.deck.download({'repo': 'a/b', 'option': 'snapshot', 'destination': 'elsewhere'})
            with patch.object(s, 'FLEET', WITHOUT_MAC), self.assertRaisesRegex(Conflict, 'Choose Spark 1, Spark 2 or the Spark pair.'):
                await self.deck.download({'repo': 'a/b', 'option': 'snapshot', 'destination': 'm3-ultra'})
        self.mlx_artifact(destinations=('head', 'm3-ultra'))
        self.mac_profile()
        with self.assertRaisesRegex(Conflict, 'Remove runtime profiles'):
            await self.deck.delete_artifact(ARTIFACT, destination='m3-ultra')
        with self.assertRaisesRegex(Conflict, 'Remove runtime profiles'):
            await self.deck.delete_artifact(ARTIFACT)
        with patch.object(self.deck, 'command', AsyncMock(return_value='{}')) as command:
            await self.deck.delete_artifact(ARTIFACT, destination='head')
        self.assertEqual(command.call_args.args[-2:], ('--delete', ARTIFACT))
        self.assertNotIn('ssh', command.call_args.args)
        self.assertEqual(self.deck.db.get('artifacts', ARTIFACT)['destinations'], ['m3-ultra'])
        rows = {r['id']: r for r in await self.deck.storage_rows()}
        self.assertEqual(rows['managed-' + ARTIFACT + '-m3-ultra']['profiles'], ['deck-' + 'f' * 16])

    async def test_mac_profiles_install_through_the_helper_and_roll_back_when_the_mac_never_lists_them(self):
        self.mlx_artifact()
        calls = []
        async def helper(machine, *args, stdin=None, timeout=30):
            calls.append(((machine, *args), stdin))
            if args[0] == 'metadata': return {}
            return {'previous': None}
        data = {'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 262144, 'name': 'Qwen MLX'}
        row = self.deck.profile_spec(data)
        with patch.object(self.deck, 'machine_helper', side_effect=helper):
            with self.assertRaisesRegex(Conflict, 'did not discover'):
                await self.deck.install_profile(data)
            self.assertIsNone(self.deck.db.get('profiles', row['id']))
            self.assertEqual([c[0][:3] for c in calls], [('m3-ultra', 'profile', row['id'])] * 2)
            self.assertIn('mlx_vlm.server', calls[0][1]['content'])
            self.assertEqual(calls[1][1], {'content': None})
            calls.clear()
            self.mac_models = [{'id': row['id'], 'name': 'Qwen MLX · 262144 ctx'}]
            await self.deck.install_profile(data)
            self.assertEqual(self.deck.db.get('profiles', row['id'])['machine'], 'm3-ultra')
            self.assertFalse((self.root / 'profiles' / (row['id'] + '.yaml')).exists())
            self.mac_models = []
            await self.deck.remove_profile(row['id'])
            self.assertIsNone(self.deck.db.get('profiles', row['id']))
            self.assertEqual(calls[-1], (('m3-ultra', 'profile', row['id']), {'content': None}))

    async def test_overlapping_disk_polls_list_each_machine_once(self):
        async def probe(*args, timeout=30):
            await asyncio.sleep(0.02)
            return json.dumps({'total': 10**12, 'free': 5 * 10**11})
        with patch.object(self.deck, 'command', side_effect=probe):
            first, second = await asyncio.gather(self.deck.disk_state(fresh=True), self.deck.disk_state(fresh=True))
        self.assertEqual([d['id'] for d in first], ['head', 'worker', 'm3-ultra'])
        self.assertEqual([d['id'] for d in second], ['head', 'worker', 'm3-ultra'])
        self.assertEqual([d['id'] for d in await self.deck.disk_state()], ['head', 'worker', 'm3-ultra'])

    async def test_chats_stream_from_the_machine_that_serves_the_model(self):
        row = self.mac_profile()
        self.mlx_artifact()
        self.mac_models = [{'id': row['id'], 'name': 'Qwen MLX · 262144 ctx'}]
        self.mac_running = [{'model': row['id'], 'state': 'ready'}]
        chat = self.deck.new_chat(row['id'])['id']
        await asyncio.wait_for(self.deck.send_chat(chat, {'content': 'Say OK'}), 5)
        task = self.deck.chat_tasks.get(chat)
        if task: await asyncio.wait_for(asyncio.shield(task), 5)
        reply = self.deck.chat_public(self.deck.db.get('chats', chat))['messages'][-1]
        self.assertEqual((reply['status'], reply['content'], reply.get('error'), self.chat_hosts), ('completed', 'OK', None, ['mac']))
        self.assertEqual(self.chat_hosts, ['mac'])
        self.assertFalse(s.RT.requests)

    async def test_a_runtime_found_stopped_twice_in_a_row_is_cleared_from_the_macs_llama_swap(self):
        dead = self.mac_profile()['id']
        readings = iter([{'online': True, 'stoppedRuntimes': [dead]}, {'online': True, 'stoppedRuntimes': []},
                         {'online': True, 'stoppedRuntimes': [dead]}, {'online': True, 'stoppedRuntimes': [dead]},
                         {'online': True, 'stoppedRuntimes': [dead]}])

        async def probe():
            with patch.object(s, 'read_machine', AsyncMock(side_effect=lambda argv: next(readings))):
                s.RT.standalone.get('m3-ultra', {})['due'] = 0
                await s.standalone_telemetry()
                await asyncio.gather(*(e['task'] for e in s.RT.standalone.values() if e['task']))

        await probe()
        await probe()
        await probe()
        self.assertEqual(self.mac_unloads, [], 'one reading, or two apart, may be a runtime that was restarting')
        await probe()
        self.assertEqual(self.mac_unloads, [dead])
        self.assertFalse(s.RT.requests)
        self.assertTrue(s.RT.views['m3-ultra'].serving)

    async def test_the_list_knows_a_load_and_an_unload_on_a_mac_as_soon_as_it_is_done(self):
        """The lists show a Mac's last answer. One from before the change stood for five seconds after it."""
        model = self.mac_profile()['id']
        def stand(state):
            self.mac_running = [{'model': model, 'state': 'ready'}] if state == 'loaded' else []
            self.mac_models = [{'id': model, 'name': 'Mac model', 'status': {'value': state}}]
        stand('unloaded')
        served = s.RT.http._transport.handler
        def upstream(req):
            if req.url.path.startswith('/upstream/'):
                stand('loaded')
                return httpx.Response(200, json={'data': [{'id': model}]})
            if req.url.path.startswith('/api/models/unload/'): stand('unloaded')
            return served(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async def reading(*args, **kwargs): return {'online': True, 'memoryAvailableGiB': 300.0, 'memoryTotalGiB': 512.0}
        with patch.object(self.deck, 'machine_helper', side_effect=reading):
            for kind, state in (('load', 'loaded'), ('unload', 'unloaded')):
                await s.launch_models()
                operation = await self.deck.start_control(kind, {'model': model})
                while operation['status'] == 'running': await asyncio.sleep(.01)
                self.assertEqual((operation['status'], operation['error']), ('completed', None))
                self.assertEqual({m['id']: m['status'] for m in await s.launch_models()}[model], state)

    async def test_an_unload_is_done_though_the_mac_falls_asleep_after_it(self):
        model = self.mac_profile()['id']
        self.mac_running = [{'model': model, 'state': 'ready'}]
        self.mac_models = [{'id': model, 'name': 'Mac model', 'status': {'value': 'loaded'}}]
        await support.read_fleet()
        served, after = s.RT.http._transport.handler, []
        async def upstream(req):
            if req.url.host == 'mac' and not self.mac_running:
                after.append(req.url.path)
                if len(after) > 1: await asyncio.sleep(8)  # It answered the unload's own check, and then nothing more.
            if req.url.path.startswith('/api/models/unload/'): self.mac_running = []
            return served(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        operation = await self.deck.start_control('unload', {'model': model})
        began = time.monotonic()
        while operation['status'] == 'running': await asyncio.sleep(.01)
        self.assertEqual(operation['status'], 'completed')
        self.assertGreater(len(after), 1)
        self.assertLess(time.monotonic() - began, 5)

    async def test_the_list_shows_a_failed_load_on_a_mac_as_failed(self):
        model = self.mac_profile()['id']
        def stand(state):
            self.mac_running = [] if state == 'unloaded' else [{'model': model, 'state': 'starting'}]
            self.mac_models = [{'id': model, 'name': 'Mac model', 'status': {'value': state}}]
        stand('unloaded')
        served = s.RT.http._transport.handler
        async def upstream(req):
            if req.url.path.startswith('/upstream/'):
                stand('loading')
                await support.read_fleet()  # Someone watches the list while it loads.
                return httpx.Response(500, text='upstream command exited prematurely')
            if req.url.path.startswith('/api/models/unload/'): stand('unloaded')
            return served(req)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async def reading(*args, **kwargs): return {'online': True, 'memoryAvailableGiB': 300.0, 'memoryTotalGiB': 512.0}
        with patch.object(self.deck, 'machine_helper', side_effect=reading):
            operation = await self.deck.start_control('load', {'model': model})
            while operation['status'] == 'running': await asyncio.sleep(.01)
        self.assertEqual({m['id']: m['status'] for m in await s.launch_models()}[model], 'failed')

    async def test_a_serving_mac_is_checked_with_nobody_watching(self):
        self.mac_running = [{'model': self.mac_profile()['id'], 'state': 'ready'}]
        with patch.object(s, 'read_machine', AsyncMock(return_value={'online': True})) as probe:
            await self.deck.poll_runtime_metrics(counters=False)
            await s.RT.standalone['m3-ultra']['task']
            await self.deck.poll_runtime_metrics(counters=False)
            probe.assert_awaited_once()

    async def test_stopped_runtime_cleanup_avoids_busy_macs_and_rechecks_under_reservation(self):
        machine = 'm3-ultra'
        dead = self.mac_profile()['id']
        value = {'online': True, 'stoppedRuntimes': [dead, 'deck-' + '1' * 16, '', None]}
        async def recovered(argv):
            self.assertTrue(any(v.get('deckControl') for v in s.lane_entries(machine).values()))
            return {'online': True, 'stoppedRuntimes': ['deck-' + '1' * 16]}

        with patch.object(s, 'read_machine', AsyncMock(side_effect=recovered)) as check:
            s.RT.requests['busy'] = {'machine': machine}
            await s.clear_stopped_runtimes(machine, value, value)
            check.assert_not_awaited()
            del s.RT.requests['busy']
            await s.clear_stopped_runtimes(machine, value, value)
            check.assert_awaited_once()
        self.assertEqual(self.mac_unloads, [])
        self.assertFalse(s.RT.requests)

    async def test_residency_reads_the_mac_memory_and_names_the_machine(self):
        row = self.mac_profile()
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value={'online': True, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 230.5})) as helper:
            self.assertEqual(await self.deck.machine_memory(row['profile']), [(230.5, 256.0)])
        helper.assert_awaited_once_with('m3-ultra', 'telemetry', timeout=10)
        with patch.object(self.deck, 'machine_helper', AsyncMock(return_value={'online': False})), self.assertRaisesRegex(Conflict, 'could not be verified'):
            await self.deck.machine_memory(row['profile'])
        self.assertEqual(self.deck.machine_names(row['profile']), ['M3 Ultra'])
        self.assertEqual(self.deck.machine_names({'nodes': 2}), ['Spark 1', 'Spark 2'])
        with patch.object(self.deck, 'resident_memory', AsyncMock(return_value=[(100.0, 121.0)])) as sparks:
            self.assertEqual(await self.deck.machine_memory({'nodes': 1}), [(100.0, 121.0)])
        sparks.assert_awaited_once_with(1)

    async def test_mlx_requests_carry_top_level_reasoning_usage_and_json_counters(self):
        row = self.mac_profile()
        self.mlx_artifact()
        self.assertEqual(self.deck.reasoning_payload(row['id'], {'thinking': False, 'reasoning_effort': 'low'}), {'reasoning_effort': 'low', 'enable_thinking': False})
        self.assertEqual(self.deck.capabilities(row['id'])['reasoningFormat'], 'top-level')
        payload, added = self.deck.live_fields(row['id'], {'stream': True, 'messages': []})
        self.assertEqual((payload['stream_options'], added), ({'include_usage': True}, ('return_progress', 'include_usage')))
        self.assertTrue(payload['return_progress'])
        text = json.dumps({'summary': {'in_flight': 2, 'prompt_tokens_total': 1000, 'generated_tokens_total': 300}, 'server': {'request_queue_depth': 1}})
        first = runtime_metrics(row['id'], 'mlx', text, None, 4)
        self.assertEqual((first['requestsProcessing'], first['requestsDeferred'], first['promptTokensTotal'], first['predictedTokensTotal'], first['slotsTotal']), (2, 1, 1000.0, 300.0, 4))
        later = json.dumps({'summary': {'in_flight': 0, 'prompt_tokens_total': 1000, 'generated_tokens_total': 330}, 'server': {}})
        second = runtime_metrics(row['id'], 'mlx', later, {**first, 'at': first['at'] - 1}, 4)
        self.assertAlmostEqual(second['decodeTps'], 30.0, delta=1.0)
        self.assertEqual(runtime_metrics(row['id'], 'mlx', 'not json')['requestsProcessing'], 0)

    async def test_native_mlx_metrics_count_live_decode_without_counting_cached_prefill(self):
        text = ('vllm:prompt_tokens_total 9000\nmlx_serve:prefill_tokens_total 1000\n'
                'vllm:generation_tokens_total 100\nmlx_serve:generation_tokens_live 130\n'
                'vllm:num_requests_running 2\nvllm:num_requests_waiting 1\n')
        with patch('model_deck_server.insights.time.time', return_value=10):
            first = runtime_metrics('native-model', 'mlx', text)
        self.assertEqual((first['promptTokensTotal'], first['predictedTokensTotal'], first['requestsProcessing'], first['requestsDeferred']),
                         (1000.0, 130.0, 2, 1))
        with patch('model_deck_server.insights.time.time', return_value=12):
            second = runtime_metrics('native-model', 'mlx', text.replace('live 130', 'live 170'), first)
        self.assertEqual((second['promptTps'], second['decodeTps']), (0.0, 20.0))
        older = runtime_metrics('native-model', 'mlx', 'vllm:prompt_tokens_total 10\nvllm:generation_tokens_total 8\n')
        self.assertEqual((older['promptTokensTotal'], older['predictedTokensTotal']), (10.0, 8.0))

    async def test_repository_snapshot_is_the_root_folder_and_marks_mlx(self):
        siblings = [{'rfilename': 'config.json', 'size': 10, 'blobId': 'c' * 40},
                    {'rfilename': 'model.safetensors', 'lfs': {'size': 50, 'sha256': 'e' * 64}, 'blobId': 'c' * 40},
                    {'rfilename': 'ngram_table.bin', 'lfs': {'size': 30, 'sha256': 'f' * 64}, 'blobId': 'c' * 40},
                    {'rfilename': 'optimizer.bin', 'lfs': {'size': 90, 'sha256': 'f' * 64}, 'blobId': 'c' * 40},
                    {'rfilename': '6-bit/ngram_table.bin', 'lfs': {'size': 90, 'sha256': 'f' * 64}, 'blobId': 'c' * 40},
                    {'rfilename': '6-bit/config.json', 'size': 10, 'blobId': 'c' * 40},
                    {'rfilename': '6-bit/model.safetensors', 'lfs': {'size': 70, 'sha256': 'e' * 64}, 'blobId': 'c' * 40}]
        with patch.object(self.deck, 'hub_json', AsyncMock(return_value={'sha': 'b' * 40, 'tags': ['mlx', 'safetensors'], 'siblings': siblings})):
            repo = await self.deck.repository('orcarouter/Qwen-MLX')
        self.assertEqual(repo['options'], [{'id': 'snapshot', 'label': 'MLX weights, tokenizer and configuration', 'format': 'mlx', 'size': 90, 'fileCount': 3,
                                            'files': ['config.json', 'model.safetensors', 'ngram_table.bin']}])
        self.assertEqual(repo['summary']['formats'], ['safetensors', 'mlx'])


class MachineLaneTests(unittest.IsolatedAsyncioTestCase):
    """Each machine is its own admission lane: requests on the Sparks never hold the Mac, and only a load or a
    control operation takes a machine to itself."""
    asyncTearDown = MacFleetTests.asyncTearDown
    mlx_artifact = MacFleetTests.mlx_artifact
    mac_profile = MacFleetTests.mac_profile

    async def asyncSetUp(self):
        await MacFleetTests.asyncSetUp(self)
        self.head_running = [{'model': MODEL, 'state': 'ready'}]
        def upstream(req):
            path = req.url.path
            if req.url.host == 'mac':
                if path == '/v1/models': return httpx.Response(200, json={'data': self.mac_models})
                if path == '/running': return httpx.Response(200, json={'running': self.mac_running})
            elif path == '/v1/models': return httpx.Response(200, json={'data': [{'id': MODEL, 'name': MODEL}]})
            elif path == '/running': return httpx.Response(200, json={'running': self.head_running})
            elif path == '/api/ps': return httpx.Response(200, json={'models': []})
            raise AssertionError((req.method, str(req.url)))
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.mlx_artifact()
        self.mac = self.mac_profile()['id']
        self.mac_models = [{'id': self.mac, 'name': 'Qwen MLX'}]

    def release(self, ident):
        s.RT.requests.pop(ident); self.deck.operations.pop(ident); s.DB.set_setting('deck.control-pending', '')

    async def test_spark_requests_never_hold_the_mac_lane(self):
        with patch.object(s, 'clear_other_domain', AsyncMock()):
            spark, _ = await s.enter_request(MODEL)
            self.assertEqual(s.RT.requests[spark]['machine'], 'head')
            mac, _ = await s.enter_request(self.mac, wait=False)  # A cold start on the idle Mac lane, beside the Spark request.
            self.assertEqual((s.RT.requests[mac]['cold'], s.RT.requests[mac]['machine']), (True, 'm3-ultra'))
            with self.assertRaisesRegex(Conflict, 'needs it to itself'): await s.enter_request(self.mac, wait=False)
            beside, _ = await s.enter_request(MODEL, wait=False)  # The Sparks keep serving while the Mac loads.
            with self.assertRaisesRegex(Conflict, 'loading'): await self.deck.begin_control('load', MODEL, 'head')
            lanes = {lane['id']: lane for lane in s.lane_state()}
            self.assertEqual((lanes['head']['activeRequests'], lanes['head']['held']), (2, False))
            self.assertEqual((lanes['m3-ultra']['activeRequests'], lanes['m3-ultra']['held'], lanes['m3-ultra']['operation'], lanes['m3-ultra']['model']), (1, True, 'load', self.mac))  # The cold chat is itself the Mac's one request.
            await s.finish_request(mac, True); await s.finish_request(beside, True)
            control, _ = await self.deck.begin_control('load', self.mac, 'm3-ultra')  # A Mac operation beside the Spark request.
            with self.assertRaisesRegex(Conflict, 'Another model operation'): await self.deck.begin_control('unload', MODEL, 'head')
            self.assertEqual({lane['id']: lane['held'] for lane in s.lane_state()}, {'head': False, 'm3-ultra': True})
            self.release(control)
            with self.assertRaisesRegex(Conflict, 'the DGX Spark pair'): await self.deck.begin_control('unload', MODEL, 'head')
            with self.assertRaisesRegex(Conflict, f'^{MODEL} is answering a request, and no model can be loaded'): await self.deck.begin_control('unload', '', '')
            files, _ = await self.deck.begin_control('delete-artifact', '', None)  # Files-only work never waits for requests.
            self.assertEqual({lane['id']: lane['held'] for lane in s.lane_state()}, {'head': False, 'm3-ultra': False})
            self.assertFalse(self.deck.busy())
            state = await self.deck.state()
            self.assertEqual((state['locked'], state['lockReason'], [lane['id'] for lane in state['lanes']]), (False, '', ['head', 'm3-ultra']))
            self.release(files)
            await s.finish_request(spark, True)
        self.assertFalse(s.RT.requests)
        self.assertEqual([self.deck.control_lane(*args) for args in (('load', {}, self.mac), ('load', {}, MODEL), ('unload', {}, ''), ('delete-download', {}, ''))],
                         ['m3-ultra', 'head', '', None])

    async def test_residency_needs_only_its_own_machine(self):
        with patch.object(s, 'clear_other_domain', AsyncMock()):
            spark, _ = await s.enter_request(MODEL)
            mac, _ = await s.enter_request(self.mac, wait=False)
            self.deck.resident_admission(mac)
            s.RT.requests['ctl'] = {'model': '', 'machine': '', 'task': None, 'deadline': 0, 'cold': False, 'deckControl': True}
            with self.assertRaisesRegex(Conflict, 'model operation is running'): self.deck.resident_admission(mac)
            del s.RT.requests['ctl']
            await s.finish_request(mac, True); await s.finish_request(spark, True)

    async def test_profile_changes_reload_only_their_machine(self):
        with patch.object(s, 'unload', AsyncMock(return_value=True)) as everything, patch.object(s, 'unload_machine', AsyncMock(return_value=True)) as one, \
             patch.object(s, 'clear_other_domain', AsyncMock()), patch.object(self.deck, 'remove_profile', AsyncMock()), patch.object(self.deck, 'delete_artifact', AsyncMock()):
            ident, deadline = await self.deck.begin_control('remove-profile', self.mac, 'm3-ultra')
            await self.deck.run_control(ident, deadline, 'remove-profile', {'model': self.mac})
            one.assert_awaited_once_with('m3-ultra'); everything.assert_not_called()
            self.assertEqual(self.deck.operations[ident]['status'], 'completed')
            ident, deadline = await self.deck.begin_control('delete-artifact', '', None)
            await self.deck.run_control(ident, deadline, 'delete-artifact', {'artifactId': ARTIFACT})
            self.assertEqual((one.await_count, everything.await_count, self.deck.operations[ident]['status']), (1, 0, 'completed'))

    async def test_a_restart_keeps_resident_models(self):
        s.DB.set_setting('booted', '1')
        with patch.object(s, 'unload', AsyncMock()) as unload, patch.object(s, 'tick', AsyncMock()):
            async with s.lifespan(s.app): pass
        unload.assert_not_called()
        s.DB.set_setting('deck.control-pending', 'interrupted')
        with patch.object(s, 'unload', AsyncMock()) as unload, patch.object(s, 'tick', AsyncMock()):
            async with s.lifespan(s.app): pass
        unload.assert_awaited_once()


class MacHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patches = [patch.object(deck_mac, 'PROFILES', self.root / 'profiles'), patch.object(deck_mac, 'ROOT', self.root / 'models'),
                        patch.object(deck_mac, 'reload'), patch.object(deck_mac, 'validate')]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def test_profile_writes_validate_and_keep_the_previous_file_on_rejection(self):
        ident = 'deck-' + 'a' * 16
        self.assertEqual(deck_mac.write_profile(ident, '{"first": 1}'), {'previous': None})
        self.assertEqual((self.root / 'profiles' / (ident + '.yaml')).read_text(), '{"first": 1}')
        self.assertEqual(deck_mac.reload.call_count, 1)
        deck_mac.validate.side_effect = ValueError('rejected')
        with self.assertRaises(ValueError): deck_mac.write_profile(ident, '{"second": 2}')
        self.assertEqual((self.root / 'profiles' / (ident + '.yaml')).read_text(), '{"first": 1}')
        self.assertEqual(deck_mac.reload.call_count, 1)
        deck_mac.validate.side_effect = None
        self.assertEqual(deck_mac.write_profile(ident, None), {'previous': '{"first": 1}'})
        self.assertFalse((self.root / 'profiles' / (ident + '.yaml')).exists())
        with self.assertRaises(ValueError): deck_mac.write_profile('../escape', 'x')
        with self.assertRaises(ValueError): deck_mac.write_profile(ident, 5)

    def test_stopped_runtimes_are_ready_rows_whose_loopback_port_refuses(self):
        listening = socket.socket()
        listening.bind(('127.0.0.1', 0))
        listening.listen()
        closed = socket.socket()
        closed.bind(('127.0.0.1', 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        dead = 'deck-' + 'd' * 16
        rows = [{'model': 'deck-' + 'a' * 16, 'state': 'ready', 'proxy': f'http://127.0.0.1:{listening.getsockname()[1]}'},
                {'model': dead, 'state': 'ready', 'proxy': f'http://localhost:{closed_port}'},
                {'model': 'deck-' + 'b' * 16, 'state': 'starting', 'proxy': f'http://127.0.0.1:{closed_port}'},
                {'model': 'deck-' + 'c' * 16, 'state': 'ready', 'proxy': 'http://192.0.2.1:5800'},
                {'model': 'deck-' + 'e' * 16, 'state': 'ready', 'proxy': 'http://localhost:invalid'},
                {'model': '', 'state': 'ready', 'proxy': f'http://127.0.0.1:{closed_port}'}]

        class Running(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({'running': rows}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        swap = http.server.HTTPServer(('127.0.0.1', 0), Running)
        thread = threading.Thread(target=swap.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(deck_mac, 'swap_port', return_value=swap.server_address[1]):
                self.assertEqual(deck_mac.stopped_runtimes(), [dead])
                rows[:] = rows[1:2]
                original = socket.create_connection
                def busy(address, *args, **kwargs):
                    if address[0] == '127.0.0.1' and address[1] == closed_port: raise TimeoutError()
                    return original(address, *args, **kwargs)
                with patch.object(socket, 'create_connection', side_effect=busy):
                    self.assertEqual(deck_mac.stopped_runtimes(), [], 'a busy IPv4 listener takes priority')
            with patch.object(deck_mac, 'swap_port', return_value=closed_port):
                self.assertEqual(deck_mac.stopped_runtimes(), [], 'a llama-swap that does not answer names nothing')
        finally:
            swap.shutdown()
            swap.server_close()
            listening.close()

    def test_metadata_returns_only_small_text_files_near_the_snapshot_root(self):
        folder = self.root / 'models' / ARTIFACT
        (folder / '6-bit' / 'deep').mkdir(parents=True)
        (folder / 'config.json').write_text('{"a": 1}')
        (folder / 'model.safetensors').write_bytes(b'\0' * 64)
        (folder / '6-bit' / 'config.json').write_text('{"b": 2}')
        (folder / '6-bit' / 'deep' / 'config.json').write_text('{"c": 3}')
        self.assertEqual(deck_mac.metadata(ARTIFACT), {'config.json': '{"a": 1}', '6-bit/config.json': '{"b": 2}'})
        with self.assertRaises(ValueError): deck_mac.metadata('nope')
        with self.assertRaises(ValueError): deck_mac.metadata('b' * 24)

    def test_metadata_mirrors_the_first_gguf_shard_header_and_marks_the_projector(self):
        folder = self.root / 'models' / ARTIFACT
        (folder / 'UD-IQ4_XS').mkdir(parents=True)
        for name in reversed(SHARDS):
            (folder / name).write_bytes(DEEPSEEK_HEADER if name == SHARDS[0] else b'\xff' * 128)
        (folder / 'mmproj-F16.gguf').write_bytes(b'\xff' * 128)
        (folder / '.model-deck.json').write_text('{}')
        files = deck_mac.metadata(ARTIFACT)
        self.assertEqual(sorted(files), [SHARDS[0], 'mmproj-F16.gguf'])
        self.assertEqual(files['mmproj-F16.gguf'], {'base64': ''})
        self.assertEqual(base64.b64decode(files[SHARDS[0]]['base64']), DEEPSEEK_HEADER[:-64])  # The header only, not the tensor bytes after it.
        mirror = self.root.resolve() / 'mirror'
        for name, value in files.items():
            (mirror / ARTIFACT / name).parent.mkdir(parents=True, exist_ok=True)
            (mirror / ARTIFACT / name).write_bytes(base64.b64decode(value['base64']))
        artifact = {'id': ARTIFACT, 'format': 'gguf', 'files': [{'name': n} for n in SHARDS + ['mmproj-F16.gguf']]}
        capabilities = artifact_capabilities(mirror, artifact)
        self.assertEqual((capabilities['contextMax'], capabilities['vision'], capabilities['thinking'], capabilities['effortLevels']),
                         (262144, True, True, ['high', 'max']))


if __name__ == '__main__':
    unittest.main()
