import asyncio
import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, Conflict
from test_pc import gguf_bytes
import deck_mac
from ownlight_server.capabilities import artifact_capabilities
from ownlight_server.insights import runtime_metrics
from ownlight_server.fleet import parse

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
        s.RT.catalog_at = 0
        self.assertEqual([m['id'] for m in await s.catalog()], [MODEL])
        self.assertEqual(await s.running(), [])
        self.assertEqual(s.helper_argv('m3-ultra', 'telemetry')[-4:], ['owner@mac', '/Users/owner/mlx-env/bin/python3', 'ownlight/deck_mac.py', 'telemetry'])

    async def test_mlx_profile_targets_the_mac_and_launches_mlx_vlm_there(self):
        self.mlx_artifact()
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'mlx', 'context': 262144, 'name': 'Qwen MLX'})
        self.assertEqual((row['machine'], row['profile']['machine'], row['profile']['format'], row['profile']['nodes']), ('m3-ultra', 'm3-ultra', 'MLX', 1))
        self.assertAlmostEqual(row['profile']['memoryGiB'], 162 * 1.05 + 8)
        self.assertTrue(row['vision'])
        self.assertEqual(row['toolParser'], 'qwen3_xml')
        entry = self.deck.config_entry(row)['models'][row['id']]
        self.assertEqual(entry['cmd'], '/Users/owner/mlx-env/bin/python3 -m mlx_vlm.server --model /Users/owner/models/ownlight/' + ARTIFACT
                         + ' --host 127.0.0.1 --port ${PORT} --max-num-seqs 4 --max-tokens 32768')
        self.assertEqual((entry['env'], entry['checkEndpoint'], entry['ttl']), (['HF_HUB_OFFLINE=1'], '/health', 0))
        self.assertEqual(entry['useModelName'], '/Users/owner/models/ownlight/' + ARTIFACT)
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

    async def test_gguf_profile_targets_the_mac_and_launches_llama_server_there(self):
        self.gguf_artifact()
        row = self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 262144, 'name': 'DeepSeek V4 Flash'})
        self.assertEqual((row['machine'], row['profile']['machine'], row['profile']['format'], row['parallel']), ('m3-ultra', 'm3-ultra', 'GGUF', 4))
        self.assertAlmostEqual(row['profile']['memoryGiB'], 127 * 1.05 + 4)
        # Unlike the MLX profiles that predate the registry, a GGUF on the M3 Ultra carries its machine in its ID.
        self.assertEqual(row['id'], 'deck-' + hashlib.sha256((ARTIFACT + ':llama.cpp:262144:False:0.8:False:m3-ultra').encode()).hexdigest()[:16])
        entry = self.deck.config_entry(row)['models'][row['id']]
        self.assertEqual(entry['cmd'], '/Users/owner/llama.cpp/llama-server -m /Users/owner/models/ownlight/' + ARTIFACT + '/' + SHARDS[0]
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
        with self.assertRaisesRegex(Conflict, 'to the head Spark or the M3 Ultra before creating a profile'):
            self.deck.profile_spec({'artifactId': ARTIFACT, 'engine': 'llama.cpp', 'context': 4096})

    async def test_transfers_reach_the_mac_over_ssh_and_deletion_respects_each_machines_profiles(self):
        self.assertEqual(self.deck.transfer_command('m3-ultra', '--delete', ARTIFACT)[-7:],
                         ['owner@mac', '/Users/owner/mlx-env/bin/python3', 'ownlight/deck_transfer.py', '--root', '/Users/owner/models/ownlight', '--delete', ARTIFACT])
        self.assertEqual(self.deck.transfer_command('worker')[-3:], ['owner@192.0.2.12', 'python3', 'ownlight/deck_transfer.py'])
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
        self.assertEqual((payload['stream_options'], added), ({'include_usage': True}, ('include_usage',)))
        text = json.dumps({'summary': {'in_flight': 2, 'prompt_tokens_total': 1000, 'generated_tokens_total': 300}, 'server': {'request_queue_depth': 1}})
        first = runtime_metrics(row['id'], 'mlx', text, None, 4)
        self.assertEqual((first['requestsProcessing'], first['requestsDeferred'], first['promptTokensTotal'], first['predictedTokensTotal'], first['slotsTotal']), (2, 1, 1000.0, 300.0, 4))
        later = json.dumps({'summary': {'in_flight': 0, 'prompt_tokens_total': 1000, 'generated_tokens_total': 330}, 'server': {}})
        second = runtime_metrics(row['id'], 'mlx', later, {**first, 'at': first['at'] - 1}, 4)
        self.assertAlmostEqual(second['decodeTps'], 30.0, delta=1.0)
        self.assertEqual(runtime_metrics(row['id'], 'mlx', 'not json')['requestsProcessing'], 0)

    async def test_repository_snapshot_is_the_root_folder_and_marks_mlx(self):
        siblings = [{'rfilename': 'config.json', 'size': 10, 'blobId': 'c' * 40},
                    {'rfilename': 'model.safetensors', 'lfs': {'size': 50, 'sha256': 'e' * 64}, 'blobId': 'c' * 40},
                    {'rfilename': '6-bit/config.json', 'size': 10, 'blobId': 'c' * 40},
                    {'rfilename': '6-bit/model.safetensors', 'lfs': {'size': 70, 'sha256': 'e' * 64}, 'blobId': 'c' * 40}]
        with patch.object(self.deck, 'hub_json', AsyncMock(return_value={'sha': 'b' * 40, 'tags': ['mlx', 'safetensors'], 'siblings': siblings})):
            repo = await self.deck.repository('orcarouter/Qwen-MLX')
        self.assertEqual(repo['options'], [{'id': 'snapshot', 'label': 'MLX weights, tokenizer and configuration', 'format': 'mlx', 'size': 60, 'fileCount': 2,
                                            'files': ['config.json', 'model.safetensors']}])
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
            with self.assertRaisesRegex(Conflict, 'needs the machine to itself'): await s.enter_request(self.mac, wait=False)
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
            with self.assertRaisesRegex(Conflict, 'every machine'): await self.deck.begin_control('unload', '', '')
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
            with self.assertRaisesRegex(Conflict, 'machine to itself'): self.deck.resident_admission(mac)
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
        (folder / '.ownlight.json').write_text('{}')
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
