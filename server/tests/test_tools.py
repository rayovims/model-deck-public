import asyncio
import base64
import io
import json
import os
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
import test_deck as fixture
from support import s, MODEL, Conflict, Chunks, sse
from model_deck_server.images import validate_images, image_content
from model_deck_server.web import public_url, public_addresses, read_public, MAX_PAGE
from model_deck_server.chat import TOOL_ROUNDS, TOOL_CALLS, TURN_CALLS, TOOLS_CLOSED
from PIL import Image


def picture():
    output = io.BytesIO()
    Image.new('RGB', (16, 16), 'red').save(output, 'PNG')
    return {'name': 'red.png', 'dataUrl': 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode()}


class ToolsWhileOffered:
    """A model that calls web_fetch on every turn that offers tools and answers once they are gone."""
    def __init__(self, test, count=1): self.test, self.count = test, count

    def __iter__(self):
        if self.test.payloads[-1].get('tools'): return iter(self.test.tool_stream(self.count))
        return iter(sse({'choices': [{'delta': {'content': 'Answer from sources.'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n'))


class DeckToolsTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown
    finish = fixture.DeckGuardTests.finish

    def storage_fixture(self):
        home = self.root / 'home'
        home.mkdir()
        self.deck.root = home / 'models/model-deck'
        self.deck.root.mkdir(parents=True)
        config = home / 'config.yaml'
        config.write_text('models: {}')
        self.deck.swap_config = str(config)
        p = patch.dict(s.FLEET.head, {'storageHome': str(home)})
        p.start(); self.patches.append(p)
        folder = home / 'models/personal'
        folder.mkdir()
        (folder / 'weights.gguf').write_bytes(b'personal fixture weights')
        return home, folder, config

    async def test_image_validation_and_customer_text_boundary(self):
        image = picture()
        self.assertEqual(validate_images([image]), [image])
        payload = {'model': MODEL, 'messages': [{'role': 'user', 'content': image_content('Look', [image])}]}
        with self.assertRaises(Conflict): s.validate_payload(payload)
        self.assertEqual(s.validate_payload(payload, allow_images=True)['messages'], payload['messages'])
        for images in ([image] * 5, [{'dataUrl': 'http://127.0.0.1:9410'}], [{'dataUrl': 'data:image/png;base64,AAAA'}], [{'dataUrl': image['dataUrl'].replace('image/png', 'image/jpeg')}], [dict(image, extra=1)]):
            with self.subTest(images=str(images)[:50]), self.assertRaises(Conflict): validate_images(images)
        payload['messages'][0]['content'] = [{'type': 'image_url', 'image_url': {'url': image['dataUrl']}}] * 5
        with self.assertRaises(Conflict): s.validate_payload(payload, allow_images=True)

    async def test_image_chat_encrypts_retries_and_rejects_text_model(self):
        ident = self.deck.new_chat(MODEL)['id']; image = picture()
        with self.assertRaises(Conflict): await self.deck.send_chat(ident, {'content': 'Look', 'images': [image]})
        original = self.deck.capabilities(MODEL)
        with patch.object(self.deck, 'capabilities', return_value={**original, 'vision': True}):
            row = await self.finish(ident, {'images': [image], 'max_tokens': 30})
            sent = self.payloads[-1]
            self.assertEqual(row['messages'][0]['images'], [image])
            self.assertNotIn(image['dataUrl'], json.dumps(self.deck.db.get('chats', ident)))
            await self.finish(ident, {'retry': True})
            self.assertEqual(self.payloads[-1], sent)
        with self.assertRaises(Conflict): await self.deck.send_chat(ident, {'content': 'Continue'})
        self.assertFalse(s.RT.requests)

    async def test_vllm_chat_over_the_profile_image_limit_is_refused_before_admission(self):
        ident = self.deck.new_chat(MODEL)['id']; image = picture()
        original = self.deck.capabilities(MODEL)
        with patch.object(self.deck, 'capabilities', return_value={**original, 'vision': True, 'maxImages': 2}):
            with patch.object(self.deck, 'engine', return_value='vllm'):
                await self.finish(ident, {'content': 'Look', 'images': [image, image]})
                with patch.object(s, 'enter_request', AsyncMock()) as admit, \
                     self.assertRaisesRegex(Conflict, r'^This conversation carries 3 images, and this model reads up to 2 images in one conversation\. Start a new conversation to send more\.$'):
                    await self.deck.send_chat(ident, {'content': 'And this one', 'images': [image]})
                admit.assert_not_awaited()
                self.assertEqual(len(self.deck.chat_public(self.deck.db.get('chats', ident))['messages']), 2)
            with patch.object(self.deck, 'engine', return_value='llama.cpp'):
                row = await self.finish(ident, {'content': 'And this one', 'images': [image]})
        self.assertEqual(row['messages'][-1]['status'], 'completed')
        self.assertFalse(s.RT.requests)

    async def test_brave_key_encrypted_survives_restart_and_removal(self):
        key = 'brave-canary-' + 'K' * 24
        response = await self.client.put('/bridge/model-deck/settings/brave', json={'key': key})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {'hasBraveKey': True})
        self.assertNotIn(key, json.dumps(self.deck.db.get('settings', 'brave')))
        await self.deck.close(); s.RT.deck = None; self.deck = s.deck_runtime()
        self.assertEqual(self.deck.brave_key(), key)
        self.deck.save_brave_key(''); self.assertFalse(self.deck.brave_key())

    async def test_brave_request_and_bounded_sanitized_results(self):
        self.deck.save_brave_key('brave-canary-value')
        data = {'web': {'results': [{'title': 'A &amp; B', 'url': 'https://example.org', 'description': 'x' * 4000}, {'url': 'http://127.0.0.1'}]}}
        with patch('model_deck_server.web.read_public', AsyncMock(return_value=('https://api.search.brave.com/', 'application/json', json.dumps(data)))) as read:
            result = await self.deck.web_tool('web_search', {'query': ' local model '})
        self.assertEqual(result['query'], 'local model'); self.assertEqual(len(result['results']), 1)
        self.assertEqual(result['results'][0]['title'], 'A & B'); self.assertEqual(len(result['results'][0]['description']), 1400)
        url, headers = read.call_args.args
        self.assertTrue(url.startswith('https://api.search.brave.com/res/v1/web/search?'))
        self.assertEqual(headers['X-Subscription-Token'], 'brave-canary-value')
        self.assertNotIn('brave-canary-value', url)
        for name, arguments in [('shell', {'command': 'ls'}), ('web_search', {'query': 'ok', 'secret': 'value'}), ('web_fetch', {'url': 'https://example.org', 'method': 'POST'})]:
            with self.assertRaises(Conflict): await self.deck.web_tool(name, arguments)

    async def test_web_page_discards_scripts_and_bounds_text(self):
        html = '<title>Title</title><script>SECRET_SCRIPT</script><style>SECRET_STYLE</style><p>' + 'text ' * 5000 + '</p><a href="/source">Source</a>'
        with patch('model_deck_server.web.read_public', AsyncMock(return_value=('https://example.org/', 'text/html', html))):
            result = await self.deck.web_tool('web_fetch', {'url': 'https://example.org'})
        self.assertEqual(result['title'], 'Title'); self.assertNotIn('SECRET', result['text'])
        self.assertLessEqual(len(result['text']), 14000); self.assertTrue(result['truncated'])
        self.assertEqual(result['links'], ['https://example.org/source'])

    def tool_stream(self, count=1):
        return sse({'choices': [{'delta': {'tool_calls': [{'index': i, 'id': f'call_{i}', 'type': 'function', 'function': {'name': 'web_fetch', 'arguments': '{"url":"https://example.org"}'}} for i in range(count)]}, 'finish_reason': 'tool_calls'}]}, b'data: [DONE]\n\n')

    async def test_tool_loop_holds_guard_and_saves_history_without_private_wire(self):
        self.parts = self.tool_stream()
        ident = self.deck.new_chat(MODEL)['id']
        beside = []
        async def web(name, args):
            self.assertTrue(s.RT.requests)
            with self.assertRaises(Conflict): await self.deck.begin_control('unload')
            beside.append((await s.enter_request(MODEL, wait=False))[0])  # The held slot never keeps another chat out.
            await s.finish_request(beside[0], True)
            self.parts = sse({'choices': [{'delta': {'content': 'See [source](https://example.org).'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
            return {'url': args['url'], 'text': 'Useful source'}
        with patch.object(self.deck, 'web_tool', side_effect=web), patch.object(s, 'finish_request', wraps=s.finish_request) as finish:
            row = await self.finish(ident, {'content': 'Read example.org', 'web': True})
        self.assertEqual(sum(c.args[0] not in beside for c in finish.await_args_list), 1); self.assertFalse(s.RT.requests)
        reply = row['messages'][-1]
        self.assertEqual(reply['status'], 'completed'); self.assertEqual(reply['toolEvents'][0]['status'], 'completed'); self.assertNotIn('wire', reply)
        self.assertEqual([m['role'] for m in self.payloads[-1]['messages']], ['system', 'user', 'assistant', 'tool'])
        # Revalidating the continuation must not drop the live measurement fields.
        self.assertEqual(self.payloads[-1]['stream_options'], {'include_usage': True, 'continuous_usage_stats': True})
        self.assertEqual([t['function']['name'] for t in self.payloads[-1]['tools']], ['web_fetch'])
        await self.finish(ident, {'content': 'Follow up'})
        self.assertIn('tool', [m['role'] for m in self.payloads[-1]['messages']])
        self.assertEqual(self.deck.traces[reply['id']].data['status'], 'completed')

    async def test_stop_during_tool_batch_repairs_history_and_releases_guard(self):
        self.parts = self.tool_stream(2); started = asyncio.Event(); never = asyncio.Event()
        ident = self.deck.new_chat(MODEL)['id']
        async def web(*args): started.set(); await never.wait()
        with patch.object(self.deck, 'web_tool', side_effect=web):
            await self.deck.send_chat(ident, {'content': 'Read', 'web': True})
            await asyncio.wait_for(started.wait(), 2)
            row = await self.deck.stop_chat(ident)
        self.assertFalse(s.RT.requests); self.assertEqual(row['messages'][-1]['status'], 'cancelled')
        wire = self.signed_messages(ident)[-1]['wire']
        self.assertEqual({m['tool_call_id'] for m in wire if m['role'] == 'tool'}, {'call_0', 'call_1'})
        self.parts = sse({'choices': [{'delta': {'content': 'continued'}, 'finish_reason': 'stop'}]})
        row = await self.finish(ident, {'content': 'Continue'})
        self.assertEqual(row['messages'][-1]['content'], 'continued')

    def signed_messages(self, ident): return s.unseal(self.deck.db.get('chats', ident)['sealed'])

    async def test_tool_failure_is_visible_and_can_recover(self):
        self.parts = self.tool_stream(); ident = self.deck.new_chat(MODEL)['id']
        async def failing(*args):
            self.parts = sse({'choices': [{'delta': {'content': 'The page could not be read.'}, 'finish_reason': 'stop'}]})
            raise Conflict('Blocked private address.')
        with patch.object(self.deck, 'web_tool', side_effect=failing): row = await self.finish(ident, {'content': 'Read', 'web': True})
        self.assertEqual(row['messages'][-1]['toolEvents'][0]['result'], {'error': 'Blocked private address.'})
        self.assertEqual(row['messages'][-1]['status'], 'completed')

    async def test_tool_rounds_run_out_then_the_model_answers_without_tools(self):
        self.parts = ToolsWhileOffered(self); ident = self.deck.new_chat(MODEL)['id']
        with patch.object(self.deck, 'web_tool', AsyncMock(return_value={'text': 'source'})) as web:
            row = await self.finish(ident, {'content': 'Read', 'web': True})
        reply = row['messages'][-1]
        self.assertEqual(web.await_count, TOOL_ROUNDS); self.assertEqual(reply['status'], 'completed'); self.assertEqual(reply['content'], 'Answer from sources.')
        self.assertEqual([e['status'] for e in reply['toolEvents']], ['completed'] * TOOL_ROUNDS)
        final = self.payloads[-1]
        self.assertNotIn('tools', final); self.assertNotIn('tool_choice', final)
        self.assertEqual(final['messages'][-1]['role'], 'tool'); self.assertEqual(json.loads(final['messages'][-1]['content']), {'text': 'source', 'note': TOOLS_CLOSED})
        self.assertNotIn('note', json.loads(final['messages'][-3]['content']))
        self.assertTrue(self.payloads[-2].get('tools')); self.assertFalse(s.RT.requests)
        self.assertEqual(self.deck.traces[reply['id']].data['status'], 'completed')

    async def test_tool_call_budget_refuses_the_rest_of_a_turn_and_the_model_answers(self):
        self.parts = ToolsWhileOffered(self, TURN_CALLS); ident = self.deck.new_chat(MODEL)['id']
        with patch.object(self.deck, 'web_tool', AsyncMock(return_value={'text': 'source'})) as web:
            row = await self.finish(ident, {'content': 'Read', 'web': True})
        reply = row['messages'][-1]
        self.assertEqual(web.await_count, TOOL_CALLS); self.assertEqual(reply['status'], 'completed'); self.assertEqual(reply['content'], 'Answer from sources.')
        self.assertEqual([e['status'] for e in reply['toolEvents']], ['completed'] * TOOL_CALLS + ['failed'] * (TURN_CALLS - TOOL_CALLS))
        self.assertEqual(reply['toolEvents'][-1]['result'], {'error': TOOLS_CLOSED})
        results = [json.loads(m['content']) for m in self.payloads[-1]['messages'] if m['role'] == 'tool']
        self.assertEqual(len(results), TURN_CALLS); self.assertEqual(results[-1], {'error': TOOLS_CLOSED}); self.assertNotIn('note', results[TOOL_CALLS - 1])
        self.assertNotIn('tools', self.payloads[-1]); self.assertFalse(s.RT.requests)
        # More calls than one turn may carry is a malformed stream and still fails the reply.
        self.parts = self.tool_stream(TURN_CALLS + 1); ident = self.deck.new_chat(MODEL)['id']
        with patch.object(self.deck, 'web_tool', AsyncMock()) as web:
            row = await self.finish(ident, {'content': 'Read', 'web': True})
        web.assert_not_called(); self.assertEqual(row['messages'][-1]['status'], 'failed'); self.assertIn('too many tools', row['messages'][-1]['error']); self.assertFalse(s.RT.requests)

    async def test_tool_disabled_and_recovery_fail_before_execution(self):
        ident = self.deck.new_chat(MODEL)['id']
        with patch.object(self.deck, 'capabilities', return_value={'tools': False}), self.assertRaises(Conflict):
            await self.deck.send_chat(ident, {'content': 'Read', 'web': True})
        await s.quarantine('fixture')
        with patch.object(self.deck, 'web_tool', AsyncMock()) as web, self.assertRaises(Conflict):
            await self.deck.send_chat(ident, {'content': 'Read', 'web': True})
        web.assert_not_called(); self.assertFalse(self.payloads)

    async def test_restart_repairs_interrupted_tool_exchange(self):
        ident = self.deck.new_chat(MODEL)['id']; row = self.deck.db.get('chats', ident)
        row['activeRequest'] = 'interrupted'
        messages = [{'id': 'user', 'role': 'user', 'content': 'Read source'}, {'id': 'interrupted', 'role': 'assistant', 'content': '', 'status': 'running',
            'wire': [{'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'call', 'type': 'function', 'function': {'name': 'web_fetch', 'arguments': '{"url":"https://example.org"}'}}]}],
            'toolEvents': [{'id': 'call', 'name': 'web_fetch', 'status': 'running'}]}]
        row['sealed'] = s.seal(messages); self.deck.db.put('chats', ident, row)
        await self.deck.close(); s.RT.deck = None; self.deck = s.deck_runtime()
        messages = self.signed_messages(ident)
        self.assertEqual(messages[-1]['toolEvents'][0]['status'], 'cancelled')
        self.assertEqual(messages[-1]['wire'][-1]['tool_call_id'], 'call')
        row = await self.finish(ident, {'content': 'Continue'})
        self.assertEqual(row['messages'][-1]['status'], 'completed')

    async def test_huggingface_vision_option_includes_all_shards_and_one_projector(self):
        names = ['model-00001-of-00002.gguf', 'model-00002-of-00002.gguf', 'mmproj-f16.gguf']
        data = {'sha': 'a' * 40, 'id': 'fixture/model', 'siblings': [{'rfilename': name, 'lfs': {'size': 10, 'sha256': 'b' * 64}} for name in names]}
        with patch.object(self.deck, 'hub_json', AsyncMock(return_value=data)):
            repo = await self.deck.repository('fixture/model')
        self.assertEqual(len(repo['options']), 2)
        vision = next(option for option in repo['options'] if '::vision:' in option['id'])
        self.assertEqual(vision['files'], names); self.assertEqual(vision['size'], 30)
        ident = 'b' * 24; folder = self.deck.root / ident; folder.mkdir(parents=True)
        artifact = {'id': ident, 'repo': 'fixture/model', 'format': 'gguf', 'total': 30, 'files': [{'name': name} for name in reversed(names)], 'destinations': ['head']}
        self.deck.db.put('artifacts', ident, artifact)
        row = self.deck.profile_spec({'artifactId': ident, 'name': 'CPU vision', 'context': 2048, 'engine': 'llama.cpp', 'cpu': True})
        cmd = self.deck.config_entry(row)['models'][row['id']]['cmd']
        self.assertIn('-m ' + str(folder / names[0]), cmd); self.assertIn('--mmproj ' + str(folder / names[2]), cmd); self.assertIn('--no-mmproj-offload', cmd)

    async def test_vllm_tools_enable_only_with_supported_metadata_and_parser(self):
        from model_deck_server.capabilities import artifact_capabilities
        ident = 'a' * 24; folder = self.deck.root / ident; folder.mkdir(parents=True)
        artifact = {'id': ident, 'repo': 'fixture/model', 'format': 'safetensors', 'total': 100, 'files': [], 'destinations': ['head']}
        (folder / 'config.json').write_text(json.dumps({'model_type': 'qwen2_5_vl', 'vision_config': {}, 'max_position_embeddings': 32768}))
        (folder / 'tokenizer_config.json').write_text(json.dumps({'chat_template': '{% if tools is defined %}tools here{% endif %}'}))
        caps = artifact_capabilities(self.deck.root, artifact)
        self.assertTrue(caps['vision']); self.assertTrue(caps['tools']); self.assertEqual(caps['toolParser'], 'hermes')
        self.deck.db.put('artifacts', ident, artifact); self.deck.vllm_image = 'sha256:' + 'e' * 64
        row = self.deck.profile_spec({'artifactId': ident, 'name': 'Tools', 'context': 2048, 'engine': 'vllm'})
        self.assertIn('--enable-auto-tool-choice --tool-call-parser hermes', self.deck.config_entry(row)['models'][row['id']]['cmd'])
        self.assertIn('--limit-mm-per-prompt', self.deck.config_entry(row)['models'][row['id']]['cmd'])
        self.assertNotIn('--mm-processor-kwargs', self.deck.config_entry(row)['models'][row['id']]['cmd'])
        (folder / 'config.json').write_text(json.dumps({'model_type': 'idefics3', 'vision_config': {}, 'text_config': {'model_type': 'llama', 'max_position_embeddings': 8192}}))
        row = self.deck.profile_spec({'artifactId': ident, 'name': 'Idefics vision', 'context': 2048, 'engine': 'vllm'})
        import shlex
        args = shlex.split(self.deck.config_entry(row)['models'][row['id']]['cmd'])
        self.assertEqual(json.loads(args[args.index('--mm-processor-kwargs') + 1]), {'use_fast': False})
        self.assertNotIn('--enable-auto-tool-choice', args)
        (folder / 'tokenizer_config.json').write_text('{"chat_template":"{# tools #} static"}')
        self.assertFalse(artifact_capabilities(self.deck.root, artifact)['tools'])
        (folder / 'config.json').write_text('{')
        caps = artifact_capabilities(self.deck.root, artifact)
        self.assertFalse(caps['vision']); self.assertFalse(caps['tools'])

    async def test_storage_preview_delete_removes_only_selected_personal_folder(self):
        home, folder, config = self.storage_fixture()
        other = home / 'models/other'; other.mkdir(); (other / 'weights.safetensors').write_bytes(b'keep')
        rows = await self.deck.storage_rows(); selected = next(row for row in rows if row['name'] == 'personal')
        preview = await self.deck.preview_delete(selected['id'])
        self.assertTrue(folder.exists()); self.assertNotIn('_path', preview); self.assertGreater(preview['reclaimBytes'], 0)
        with patch.object(s, 'unload', AsyncMock(return_value=True)), patch.object(s, 'clear_other_domain', AsyncMock()):
            operation = await self.deck.start_control('delete-storage', {'token': preview['token']})
            task = s.RT.requests.get(operation['id'], {}).get('task')
            if task: await task
        self.assertEqual(operation['status'], 'completed'); self.assertFalse(folder.exists()); self.assertTrue(other.exists()); self.assertFalse(s.RT.requests)

    async def test_storage_qualified_shared_files_and_unknown_launchers_are_protected(self):
        _, folder, config = self.storage_fixture()
        config.write_text('models:\n  qualified:\n    cmd: llama-server -m ' + str(folder / 'weights.gguf'))
        row = (await self.deck.storage_rows())[0]
        self.assertTrue(row['protected']); self.assertEqual(row['profiles'], ['qualified'])
        with self.assertRaises(Conflict): await self.deck.preview_delete(row['id'])
        config.write_text('models:\n  unknown:\n    cmd: /new/launcher.sh')
        self.assertTrue((await self.deck.storage_rows())[0]['protected'])
        config.write_text('models:\n  qwen3.8-27b-nvfp4:\n    cmd: /changed/launcher.sh')
        self.assertTrue((await self.deck.storage_rows())[0]['protected'])

    async def test_storage_rechecks_files_profiles_and_expiry(self):
        _, folder, config = self.storage_fixture()
        row = (await self.deck.storage_rows())[0]; preview = await self.deck.preview_delete(row['id'])
        (folder / 'new.gguf').write_bytes(b'new file')
        with self.assertRaises(Conflict): await self.deck.delete_storage(preview['token'])
        preview = await self.deck.preview_delete(row['id'])
        config.write_text('models:\n  qualified:\n    cmd: llama-server -m ' + str(folder / 'weights.gguf'))
        with self.assertRaises(Conflict): await self.deck.delete_storage(preview['token'])
        config.write_text('models: {}'); preview = await self.deck.preview_delete(row['id'])
        self.deck.storage_previews[preview['token']]['expiresAt'] = time.time()-1
        with self.assertRaises(Conflict): await self.deck.start_control('delete-storage', {'token': preview['token']})
        with self.assertRaises(Conflict): await self.deck.preview_delete('../../etc')
        self.assertTrue(folder.exists()); self.assertFalse(s.RT.requests)

    async def test_storage_symlinks_and_shared_hardlinks(self):
        home, folder, _ = self.storage_fixture()
        outside = self.root / 'keep.gguf'; outside.write_bytes(b'keep')
        (folder / 'linked.gguf').symlink_to(outside)
        self.assertTrue((await self.deck.storage_rows())[0]['protected'])
        (folder / 'linked.gguf').unlink(); (folder / 'weights.gguf').unlink()
        os.link(outside, folder / 'linked.gguf')
        row = (await self.deck.storage_rows())[0]; self.assertEqual(row['reclaimBytes'], 0)
        preview = await self.deck.preview_delete(row['id']); await self.deck.delete_storage(preview['token'])
        self.assertEqual(outside.read_bytes(), b'keep')
        (home / '.lmstudio').symlink_to(self.root)
        self.assertEqual(await self.deck.storage_rows(), [])

    async def test_storage_recovery_or_request_blocks_deletion(self):
        _, folder, _ = self.storage_fixture(); row = (await self.deck.storage_rows())[0]
        preview = await self.deck.preview_delete(row['id'])
        s.RT.requests['busy'] = {}
        with self.assertRaises(Conflict): await self.deck.start_control('delete-storage', {'token': preview['token']})
        s.RT.requests.clear(); await s.quarantine('fixture')
        with self.assertRaises(Conflict): await self.deck.start_control('delete-storage', {'token': preview['token']})
        self.assertTrue(folder.exists())

    async def test_storage_cancellation_drains_filesystem_worker(self):
        _, folder, _ = self.storage_fixture(); preview = await self.deck.preview_delete((await self.deck.storage_rows())[0]['id'])
        started, finish = threading.Event(), threading.Event()
        import shutil
        original = shutil.rmtree
        def slow(path): started.set(); finish.wait(3); original(path)
        with patch('model_deck_server.storage.shutil.rmtree', side_effect=slow):
            task = asyncio.create_task(self.deck.delete_storage(preview['token']))
            while not started.is_set(): await asyncio.sleep(.01)
            task.cancel(); await asyncio.sleep(.03); self.assertFalse(task.done())
            finish.set()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertFalse(folder.exists())

    async def test_managed_copy_deletion_preserves_other_copy_and_removes_head_profiles(self):
        self.storage_fixture(); ident = 'c' * 24; profile = 'deck-' + 'd' * 16
        artifact = {'id': ident, 'name': 'fixture', 'total': 100, 'destinations': ['head', 'worker']}
        self.deck.db.put('artifacts', ident, artifact); self.deck.db.put('profiles', profile, {'id': profile, 'artifactId': ident})
        preview = await self.deck.preview_delete('managed-' + ident + '-worker')
        with patch.object(self.deck, 'command', AsyncMock(return_value='{}')):
            await self.deck.delete_storage(preview['token'])
        self.assertEqual(self.deck.db.get('artifacts', ident)['destinations'], ['head']); self.assertIsNotNone(self.deck.db.get('profiles', profile))
        async def remove(ident): self.deck.db.delete('profiles', ident)
        preview = await self.deck.preview_delete('managed-' + ident + '-head')
        with patch.object(self.deck, 'command', AsyncMock(return_value='{}')), patch.object(self.deck, 'remove_profile', side_effect=remove) as removed:
            await self.deck.delete_storage(preview['token'])
        removed.assert_awaited_once_with(profile); self.assertIsNone(self.deck.db.get('artifacts', ident))

    async def test_managed_profile_failure_preserves_weights(self):
        self.storage_fixture(); ident = 'e' * 24; profile = 'deck-' + 'a' * 16
        self.deck.db.put('artifacts', ident, {'id': ident, 'name': 'fixture', 'total': 100, 'destinations': ['head']})
        self.deck.db.put('profiles', profile, {'id': profile, 'artifactId': ident})
        preview = await self.deck.preview_delete('managed-' + ident + '-head')
        with patch.object(self.deck, 'remove_profile', AsyncMock(side_effect=Conflict('runtime rollback'))), patch.object(self.deck, 'command', AsyncMock()) as command:
            with self.assertRaises(Conflict): await self.deck.delete_storage(preview['token'])
        command.assert_not_called(); self.assertIsNotNone(self.deck.db.get('artifacts', ident))


class PublicWebTests(unittest.IsolatedAsyncioTestCase):
    async def test_url_validation_denies_private_hosts_credentials_and_ports(self):
        for url in ['http://127.0.0.1', 'http://[::1]', 'http://[::ffff:192.168.1.2]', 'http://169.254.169.254/latest', 'http://10.1.1.1', 'http://foo.local', 'https://user:key@example.org', 'file:///etc/passwd', 'https://example.org:9410', 'https://example.org\\@127.0.0.1']:
            with self.subTest(url=url), self.assertRaises(Conflict): public_url(url)
        self.assertEqual(public_url('https://EXAMPLE.org/a?q=1#anchor'), 'https://example.org/a?q=1')

    async def test_dns_requires_all_addresses_public(self):
        rows = [(2, 1, 6, '', (ip, 443)) for ip in ['93.184.215.14', '192.168.1.20']]
        with patch.object(asyncio.get_running_loop(), 'getaddrinfo', AsyncMock(return_value=rows)), self.assertRaises(Conflict):
            await public_addresses('example.org', 443)

    async def mock_read(self, handler, url='https://example.org/page', headers=None):
        client = httpx.AsyncClient
        with patch('model_deck_server.web.public_addresses', AsyncMock(return_value=['93.184.215.14'])), patch('model_deck_server.web.httpx.AsyncClient', side_effect=lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs)):
            return await read_public(url, headers)

    async def test_connection_is_pinned_and_tls_uses_original_hostname(self):
        seen = []
        def handler(request): seen.append(request); return httpx.Response(200, text='OK', headers={'content-type': 'text/plain'})
        result = await self.mock_read(handler)
        self.assertEqual(result[2], 'OK'); self.assertEqual(seen[0].url.host, '93.184.215.14')
        self.assertEqual(seen[0].headers['host'], 'example.org'); self.assertEqual(seen[0].extensions['sni_hostname'], 'example.org')

    async def test_redirect_to_lan_is_blocked_without_second_request(self):
        requests = []
        def handler(request): requests.append(request); return httpx.Response(302, headers={'location': 'http://192.168.1.20'})
        with self.assertRaises(Conflict): await self.mock_read(handler)
        self.assertEqual(len(requests), 1)

    async def test_search_credential_never_follows_redirects(self):
        requests = []
        def handler(request): requests.append(request); return httpx.Response(302, headers={'location': 'https://elsewhere.example'})
        with self.assertRaises(Conflict): await self.mock_read(handler, headers={'X-Subscription-Token': 'secret'})
        self.assertEqual(len(requests), 1)

    async def test_size_content_type_and_rate_limits(self):
        for status, headers, content in [(200, {'content-type': 'text/plain'}, b'x' * (MAX_PAGE + 1)), (200, {'content-type': 'application/octet-stream'}, b'x'), (429, {}, b'x')]:
            with self.subTest(status=status, headers=headers), self.assertRaises(Conflict):
                await self.mock_read(lambda request: httpx.Response(status, headers=headers, content=content))
