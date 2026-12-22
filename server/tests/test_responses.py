"""The Responses API on the LAN gateway, the launch model list and the CLI download."""
import gzip
import json
import tempfile
import tracemalloc
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import zstandard

import support
from support import API_KEY, MODEL, SINGLE, Chunks, sse
from model_deck_server import responses, server as s
from model_deck_server.store import Conflict


def events(raw):
    """The JSON events of a Responses stream, in order."""
    return [json.loads(line[6:]) for line in raw.decode().split('\n') if line.startswith('data: ')]


CODEX_TOOLS = [
    {'type': 'function', 'name': 'exec_command', 'description': 'Run a command', 'parameters': {'type': 'object', 'properties': {'cmd': {'type': 'string'}}}},
    {'type': 'namespace', 'name': 'mcp__node_repl', 'description': 'REPL', 'tools': [
        {'type': 'function', 'name': 'js', 'description': 'Run JavaScript', 'parameters': {'type': 'object', 'properties': {'code': {'type': 'string'}}}}]},
    {'type': 'tool_search', 'execution': 'client', 'description': 'Find tools', 'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}}}},
    {'type': 'web_search', 'external_web_access': True},
]


class TranslationTests(unittest.TestCase):
    def test_a_codex_turn_becomes_chat_messages_and_functions(self):
        payload = {'model': MODEL, 'instructions': 'You are Codex.', 'tools': CODEX_TOOLS, 'reasoning': {'effort': 'high'}, 'input': [
            {'type': 'message', 'role': 'developer', 'content': [{'type': 'input_text', 'text': 'Sandbox: none'}]},
            {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'List files'},
                                                            {'type': 'input_image', 'image_url': 'data:image/png;base64,AA'}]},
            {'type': 'reasoning', 'summary': [], 'content': [{'type': 'reasoning_text', 'text': 'Use the shell.'}]},
            {'type': 'function_call', 'call_id': 'c1', 'name': 'exec_command', 'arguments': '{"cmd":"ls"}'},
            {'type': 'function_call', 'call_id': 'c2', 'name': 'js', 'namespace': 'mcp__node_repl', 'arguments': '{"code":"1"}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': 'a.txt'},
            {'type': 'function_call_output', 'call_id': 'c2', 'output': [{'type': 'input_text', 'text': 'shot'},
                                                                         {'type': 'input_image', 'image_url': 'data:image/png;base64,BB'}]},
            {'type': 'tool_search_call', 'call_id': 'c3', 'execution': 'client', 'arguments': {'query': 'github'}},
            {'type': 'tool_search_output', 'call_id': 'c3', 'status': 'completed', 'execution': 'client', 'tools': [
                {'type': 'namespace', 'name': 'mcp__codex_apps__github', 'tools': [{'type': 'function', 'name': '_get_issue', 'parameters': {'type': 'object'}}]}]},
            {'type': 'web_search_call', 'status': 'completed', 'action': {'type': 'search', 'query': 'x'}},
            {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Done.'}]},
        ]}
        chat, tools = responses.chat_request(payload, 32767, ['low', 'high', 'max'])
        roles = [m['role'] for m in chat['messages']]
        self.assertEqual(roles, ['system', 'user', 'assistant', 'tool', 'tool', 'user', 'assistant', 'tool', 'assistant'])
        self.assertEqual(chat['messages'][0]['content'], 'You are Codex.\n\nSandbox: none')
        self.assertEqual(chat['messages'][1]['content'][1], {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA'}})
        turn = chat['messages'][2]
        self.assertEqual(turn['reasoning_content'], 'Use the shell.')
        self.assertEqual([c['function']['name'] for c in turn['tool_calls']], ['exec_command', 'mcp__node_repl__js'])
        self.assertEqual(chat['messages'][5]['content'][1]['image_url']['url'], 'data:image/png;base64,BB')
        self.assertEqual(chat['messages'][7]['content'], 'Loaded 1 tools: mcp__codex_apps__github_get_issue')
        self.assertEqual(chat['messages'][8]['content'], 'Done.')
        self.assertEqual([t['function']['name'] for t in chat['tools']],
                         ['exec_command', 'mcp__node_repl__js', 'tool_search', 'mcp__codex_apps__github_get_issue'])
        self.assertEqual((chat['reasoning_effort'], chat['max_tokens'], chat['stream']), ('high', 32767, True))
        self.assertEqual(tools.route('mcp__codex_apps__github_get_issue'), ('function', 'mcp__codex_apps__github', '_get_issue'))

    def test_reasoning_from_a_cut_off_response_stays_out_of_the_next_turn(self):
        chat, _ = responses.chat_request({'model': MODEL, 'input': [
            {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Render it'}]},
            {'type': 'reasoning', 'summary': [], 'content': [{'type': 'reasoning_text', 'text': 'maybe maybe maybe'}]},
            {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Continue'}]},
            {'type': 'reasoning', 'summary': [], 'content': [{'type': 'reasoning_text', 'text': 'Check the render.'}]},
            {'type': 'function_call', 'call_id': 'c1', 'name': 'exec_command', 'arguments': '{"cmd":"ls"}'}]}, 100, [])
        self.assertEqual([m['role'] for m in chat['messages']], ['user', 'user', 'assistant'])
        self.assertEqual(chat['messages'][2]['reasoning_content'], 'Check the render.')

    def test_a_retried_request_samples_with_a_new_seed(self):
        payload = {'model': MODEL, 'input': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Render it'}]}]}
        seeds = {responses.chat_request(payload, 100, [])[0]['seed'] for _ in range(5)}
        self.assertEqual(len(seeds), 5)
        self.assertTrue(all(0 <= seed < 2 ** 53 for seed in seeds))

    def test_a_developer_note_after_the_conversation_starts_arrives_as_the_users(self):
        chat, _ = responses.chat_request({'model': MODEL, 'input': [
            {'type': 'message', 'role': 'developer', 'content': [{'type': 'input_text', 'text': 'Rules'}]},
            {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'hi'}]},
            {'type': 'message', 'role': 'developer', 'content': [{'type': 'input_text', 'text': 'Model switched'}]}]}, 100, [])
        self.assertEqual(chat['messages'], [{'role': 'system', 'content': 'Rules'}, {'role': 'user', 'content': 'hi'},
                                            {'role': 'user', 'content': 'Model switched'}])

    def test_an_item_missing_its_fields_is_refused_plainly(self):
        with self.assertRaises(Conflict):
            responses.chat_request({'model': MODEL, 'input': [{'type': 'function_call', 'name': 'x'}]}, 100, [])

    def test_codex_efforts_map_to_the_closest_level_the_model_takes(self):
        qwen = ['low', 'medium', 'xhigh']
        self.assertEqual([responses.nearest_effort(e, qwen) for e in ('high', 'max', 'minimal', 'medium')], ['xhigh', 'xhigh', 'low', 'medium'])
        self.assertIsNone(responses.nearest_effort('high', []))
        chat, _ = responses.chat_request({'model': MODEL, 'reasoning': {'effort': 'high'}, 'input': []}, 100, [])
        self.assertNotIn('reasoning_effort', chat)

    def test_the_chat_stream_becomes_responses_events(self):
        _, tools = responses.chat_request({'model': MODEL, 'tools': CODEX_TOOLS, 'input': []}, 100, [])
        stream = responses.Stream(MODEL, tools)
        raw = b''.join(sse(
            {'choices': [{'index': 0, 'delta': {'reasoning_content': 'Think'}}]},
            {'choices': [{'index': 0, 'delta': {'content': 'Hel'}}]},
            {'choices': [{'index': 0, 'delta': {'content': 'lo'}}]},
            {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_a', 'function': {'name': 'mcp__node_repl__js', 'arguments': '{"co'}}]}}]},
            {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': 'de":"1"}'}}]}}]},
            {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 1, 'id': 'call_b', 'function': {'name': 'tool_search', 'arguments': '{"query":"git"}'}}]}}]},
            {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
             'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15, 'completion_tokens_details': {'reasoning_tokens': 2}}},
            b'data: [DONE]\n\n'))
        out = stream.start() + b': loading or processing\n\n'
        for cut in range(0, len(raw), 37):
            out += b''.join(stream.feed(raw[cut:cut + 37]))
        out += b''.join(stream.close())
        self.assertIn(b': loading or processing\n\n', out)
        kinds = [e['type'] for e in events(out)]
        self.assertEqual(kinds[0], 'response.created')
        self.assertEqual(kinds[-1], 'response.completed')
        done = [e['item'] for e in events(out) if e['type'] == 'response.output_item.done']
        self.assertEqual([d['type'] for d in done], ['reasoning', 'message', 'function_call', 'tool_search_call'])
        self.assertEqual(done[0]['content'], [{'type': 'reasoning_text', 'text': 'Think'}])
        self.assertEqual(done[1]['content'][0]['text'], 'Hello')
        self.assertEqual((done[2]['name'], done[2]['namespace'], done[2]['call_id'], done[2]['arguments']), ('js', 'mcp__node_repl', 'call_a', '{"code":"1"}'))
        self.assertEqual((done[3]['execution'], done[3]['arguments']), ('client', {'query': 'git'}))
        usage = events(out)[-1]['response']['usage']
        self.assertEqual((usage['input_tokens'], usage['output_tokens'], usage['output_tokens_details']['reasoning_tokens']), (10, 5, 2))

    def test_an_unreported_cache_stays_unreported_and_tensorfold_timing_reaches_codex(self):
        def finished(*chunks):
            stream = responses.Stream(MODEL, responses.Tools())
            stream.start()
            for chunk in sse(*chunks, b'data: [DONE]\n\n'):
                stream.feed(chunk)
            final = events(b''.join(stream.close()))[-1]
            if 'tensorfold' in final['response']:
                self.assertEqual(final['tensorfold'], {'tokens_per_second': 76.1})
            else:
                self.assertNotIn('tensorfold', final)
            return final['response']
        reply = {'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}
        unknown = finished(reply, {'choices': [], 'usage': {'prompt_tokens': 900, 'completion_tokens': 2, 'total_tokens': 902}})
        self.assertNotIn('input_tokens_details', unknown['usage'])
        timing = {'tokens_per_second': 76.1, 'seconds': 0.131}
        known = finished({**reply, 'tensorfold': timing},
                         {'choices': [], 'usage': {'prompt_tokens': 900, 'completion_tokens': 2, 'total_tokens': 902,
                                                   'prompt_tokens_details': {'cached_tokens': 0}}})
        self.assertEqual(known['usage']['input_tokens_details'], {'cached_tokens': 0})
        self.assertEqual(known['tensorfold'], timing)

    def test_a_cut_off_reply_is_incomplete_and_a_backend_error_fails_the_response(self):
        stream = responses.Stream(MODEL, responses.Tools())
        stream.feed(b''.join(sse({'choices': [{'index': 0, 'delta': {'content': 'x'}, 'finish_reason': 'length'}]})))
        last = events(b''.join(stream.close()))[-1]
        self.assertEqual((last['type'], last['response']['incomplete_details']['reason']), ('response.incomplete', 'max_output_tokens'))
        stream = responses.Stream(MODEL, responses.Tools())
        stream.feed(b'data: {"error":{"message":"The model connection ended. Retry shortly.","code":"upstream_unavailable"}}\n\n')
        last = events(b''.join(stream.close()))[-1]
        self.assertEqual(last['type'], 'response.failed')
        self.assertEqual(last['response']['error'], {'code': 'upstream_unavailable', 'message': 'The model connection ended. Retry shortly.'})

    def test_bodies_arrive_plain_zstd_or_gzip(self):
        body = json.dumps({'model': MODEL, 'input': []}).encode()
        for encoding, raw in (('', body), ('zstd', zstandard.ZstdCompressor().compress(body)), ('gzip', gzip.compress(body))):
            self.assertEqual(responses.decode(raw, encoding, 1 << 20)['model'], MODEL)
        for bad in (('br', body), ('zstd', b'not zstd'), ('', b'{"input": []}'), ('', body * 2)):
            with self.assertRaises(Conflict, msg=bad[0]):
                responses.decode(*bad, len(body) + 1)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(self.tmp.name)
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'running', AsyncMock(return_value=[MODEL]))]
        for p in self.patches: p.start()
        self.sent = []
        self.chunks = []

        def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': MODEL, 'name': 'DeepSeek', 'status': {'value': 'loaded'}},
                                                          {'id': SINGLE, 'status': {'value': 'unloaded'}}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/v1/chat/completions':
                self.sent.append(json.loads(req.content))
                return httpx.Response(200, stream=Chunks(self.chunks), headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, json={'ok': True})
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.lan = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://test:9292')

    async def asyncTearDown(self):
        await s.deck_runtime().close()
        await self.lan.aclose(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def test_codex_gets_a_responses_stream_from_a_chat_backend(self):
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}],
                           'usage': {'prompt_tokens': 4, 'completion_tokens': 1, 'total_tokens': 5}}, b'data: [DONE]\n\n')
        body = json.dumps({'model': MODEL, 'instructions': 'Be brief.', 'tools': CODEX_TOOLS, 'reasoning': {'effort': 'high'}, 'stream': True,
                           'input': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'hi'}]}]}).encode()
        r = await self.lan.post('/v1/responses', content=zstandard.ZstdCompressor().compress(body),
                                headers={'content-type': 'application/json', 'content-encoding': 'zstd'})
        self.assertEqual(r.status_code, 200, r.text)
        out = events(r.content)
        self.assertEqual((out[0]['type'], out[-1]['type']), ('response.created', 'response.completed'))
        self.assertEqual(out[-1]['response']['output'][0]['content'][0]['text'], 'ok')
        chat = self.sent[0]
        self.assertEqual([m['role'] for m in chat['messages']], ['system', 'user'])
        self.assertEqual(chat['chat_template_kwargs'], {'reasoning_effort': 'high'})
        self.assertEqual(chat['max_tokens'], 32768)
        self.assertEqual(len(chat['tools']), 3)
        self.assertFalse(s.RT.requests)

    async def test_codex_compacts_a_thread_into_a_summary_it_sends_back_later(self):
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'reasoning_content': 'Sum up.'}}]},
                          {'choices': [{'index': 0, 'delta': {'content': 'Built the scene; '}}]},
                          {'choices': [{'index': 0, 'delta': {'content': 'render shot 2 next.'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        ask = {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Make the video'}]}
        body = {'model': MODEL, 'tools': CODEX_TOOLS, 'stream': True, 'input': [ask, {'type': 'compaction_trigger'}]}
        r = await self.lan.post('/v1/responses', json=body)
        self.assertEqual(r.status_code, 200, r.text)
        output = events(r.content)[-1]['response']['output']
        self.assertEqual([item['type'] for item in output], ['reasoning', 'compaction'])
        self.assertEqual(output[1]['encrypted_content'], 'Built the scene; render shot 2 next.')
        self.assertEqual(self.sent[0]['messages'][-1], {'role': 'user', 'content': responses.COMPACT_PROMPT})
        self.assertEqual(len(self.sent[0]['tools']), 3)

        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        await self.lan.post('/v1/responses', json={**body, 'input': [ask, output[1]]})
        self.assertEqual(self.sent[1]['messages'][-1]['content'], f'{responses.SUMMARY_PREFIX}\nBuilt the scene; render shot 2 next.')

    async def test_a_compaction_with_no_summary_fails(self):
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'c1', 'function': {'name': 'exec_command', 'arguments': '{}'}}]},
                                        'finish_reason': 'tool_calls'}]}, b'data: [DONE]\n\n')
        r = await self.lan.post('/v1/responses', json={'model': MODEL, 'tools': CODEX_TOOLS, 'input': [{'type': 'compaction_trigger'}]})
        last = events(r.content)[-1]
        self.assertEqual((last['type'], last['response']['output']), ('response.failed', []))
        self.assertEqual(last['response']['error']['message'], 'The model wrote no summary to compact the thread into.')

    async def test_an_unknown_model_or_a_bad_body_is_refused_before_admission(self):
        r = await self.lan.post('/v1/responses', json={'model': 'nope', 'input': []})
        self.assertEqual((r.status_code, r.json()['error']['message']), (409, 'This model is not in the qualified live catalog.'))
        r = await self.lan.post('/v1/responses', content=b'x', headers={'content-encoding': 'zstd'})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(self.sent)

    async def test_the_lan_gateway_lists_models_for_launching(self):
        r = await self.lan.get('/model-deck/models')
        self.assertEqual(r.status_code, 200)
        model = next(m for m in r.json()['models'] if m['id'] == MODEL)
        self.assertEqual((model['status'], model['machineName'], model['context']), ('loaded', 'DGX Spark pair', 1000000))
        self.assertEqual(model['capabilities']['effortLevels'], ['low', 'high', 'max'])
        self.assertEqual(model['defaults']['temperature'], 0.7)

    async def test_the_cli_download_knows_its_server_and_the_api_listener_hides_it(self):
        r = await self.lan.get('/model-deck/cli')
        self.assertEqual(r.status_code, 200)
        self.assertIn("SERVER = 'http://192.0.2.10:9292'", r.text)
        compile(r.text, 'model-deck', 'exec')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://test:9410',
                                     headers={'Authorization': 'Bearer ' + API_KEY}) as api:
            self.assertEqual((await api.get('/model-deck/cli')).status_code, 404)


LIMIT = 4 << 20


class DecodeTests(unittest.TestCase):
    def test_a_compressed_body_reads_as_before(self):
        body = json.dumps({'model': 'qwen', 'input': 'hello'}).encode()
        for encoding, packed in (('gzip', gzip.compress(body)), ('zstd', zstandard.ZstdCompressor().compress(body)),
                                 ('', body)):
            self.assertEqual(responses.decode(packed, encoding, LIMIT)['model'], 'qwen', encoding)

    def test_a_body_that_inflates_past_the_limit_is_refused_without_being_held(self):
        bomb = b'{"model":"qwen","input":"' + b'a' * (200 << 20) + b'"}'
        for encoding, packed in (('gzip', gzip.compress(bomb, 9)), ('zstd', zstandard.ZstdCompressor(level=3).compress(bomb))):
            tracemalloc.start()
            try:
                with self.assertRaises(Conflict) as refused:
                    responses.decode(packed, encoding, LIMIT)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            self.assertIn('once decompressed', str(refused.exception))
            self.assertLess(peak, 4 * LIMIT, f'{encoding} held {peak >> 20} MB')

    def test_a_corrupt_body_is_a_refusal_not_a_crash(self):
        for encoding, packed in (('gzip', gzip.compress(b'{"model":"q"}')[:12] + b'\x00garbage'), ('zstd', b'\x28\xb5\x2f\xfd garbage')):
            with self.assertRaises(Conflict) as refused:
                responses.decode(packed, encoding, LIMIT)
            self.assertIn('could not be decompressed', str(refused.exception))


if __name__ == '__main__':
    unittest.main()
