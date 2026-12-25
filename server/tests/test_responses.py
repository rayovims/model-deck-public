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

    def test_codexs_effort_of_none_turns_thinking_off(self):
        ask = {'model': MODEL, 'reasoning': {'effort': 'none'}, 'input': []}
        chat, _ = responses.chat_request(ask, 100, ['low', 'high'], thinking=True)
        self.assertEqual((chat.get('thinking'), chat.get('reasoning_effort')), (False, None))
        chat, _ = responses.chat_request(ask, 100, ['low', 'high'])  # A model that cannot stop thinking thinks as little as it can.
        self.assertEqual((chat.get('thinking'), chat.get('reasoning_effort')), (None, 'low'))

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

    def test_codex_gets_an_event_at_least_every_ten_seconds(self):
        """It drops a stream that brings none for 5 minutes and does not count comments. Nothing went out while a tool call or a
        summary was written, so a long file from a slow model was cut off and started again, 5 times."""
        now = [100.0]
        piece = lambda text: b''.join(sse({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'name': 'exec_command', 'arguments': text}}]}}]}))
        said = lambda text: b''.join(sse({'choices': [{'index': 0, 'delta': {'content': text}}]}))
        with patch.object(responses.time, 'monotonic', lambda: now[0]):
            for name, stream, one in (('tool call', responses.Stream(MODEL, responses.Tools()), piece), ('summary', responses.Stream(MODEL, responses.Tools(), True), said)):
                quiet = longest = 0
                for _ in range(100):
                    now[0] += 1
                    quiet = 0 if events(b''.join(stream.feed(one('word ')))) else quiet + 1
                    longest = max(longest, quiet)
                with self.subTest(name):
                    self.assertLess(longest, 10)
                    self.assertEqual(events(b''.join(stream.close()))[-1]['type'], 'response.failed')
            waiting = b''.join(responses.Stream(MODEL, responses.Tools()).feed(b': loading or processing\n\n'))
            self.assertEqual([e['type'] for e in events(waiting)], ['response.in_progress'])
            self.assertIn(b': loading or processing\n\n', waiting)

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

    def finished(self, *chunks):
        """The last event of a reply made of these chunks."""
        stream = responses.Stream(MODEL, responses.Tools())
        out = [event for chunk in sse(*chunks, b'data: [DONE]\n\n') for event in stream.feed(chunk)]
        return events(b''.join([*out, *stream.close()]))[-1]

    def test_a_line_that_cannot_be_read_costs_only_itself(self):
        last = self.finished({'choices': [{'index': 0, 'delta': {'content': 'one '}}]},
                             b'data: {"choices":[{"index":0,"delta":{"content":"cut o\n\n', b'data:\n\n', b'data: []\n\n', b'data: null\n\n',
                             b'data: {"choices":[{"index":0,"delta":{"content":"\xff\xfe"}}]}\n\n',
                             {'choices': [{'index': 0, 'delta': {'content': 'two'}, 'finish_reason': 'stop'}]})
        self.assertEqual((last['type'], last['response']['output'][0]['content'][0]['text']), ('response.completed', 'one two'))

    def test_codex_gets_whole_numbers_whatever_the_runtime_counted(self):
        # A null in the usage made Codex drop the finished reply and ask for it again, five times.
        reply = {'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}
        timed = {**reply, 'timings': {'cache_n': 900, 'prompt_n': 100, 'predicted_n': 7}}
        empty = {'choices': [], 'usage': {'prompt_tokens': None, 'completion_tokens': None, 'total_tokens': None, 'prompt_tokens_details': None}}
        counted = {'choices': [], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 7}}
        details = {'output_tokens_details': {'reasoning_tokens': 0}}
        whole = {'input_tokens': 1000, 'output_tokens': 7, 'total_tokens': 1007, **details}
        cached = {**whole, 'input_tokens_details': {'cached_tokens': 900}}
        for says, chunks, expected in (('timings', (timed,), cached), ('timings and an empty usage', (timed, empty), cached),
                                       ('no total', (reply, counted), whole), ('nothing', (reply, empty), None)):
            with self.subTest(says=says):
                self.assertEqual(self.finished(*chunks)['response']['usage'], expected)

    def test_an_error_code_reaches_codex_as_text(self):
        # Codex reads the code as a string and drops the whole error, its message too, when it is a number.
        last = self.finished({'error': {'message': 'Out of memory.', 'type': 'InternalServerError', 'code': 500}})
        self.assertEqual((last['type'], last['response']['error']), ('response.failed', {'code': '500', 'message': 'Out of memory.'}))

    def test_codex_is_told_when_sending_a_request_again_cannot_help(self):
        # Codex ends the turn at both codes, and after the first says that the thread is too long. Any other it takes for a lost stream.
        too_long = ("This model's maximum context length is 131072 tokens. However, you requested 140000 tokens.",
                    'request (140000 tokens) exceeds the available context size (131072 tokens), try increasing it',
                    "The input (140000 tokens) is longer than the model's context length (131072 tokens).",
                    'The decoder prompt (length 140000) is longer than the maximum model length of 131072.',
                    'Prompt too long: 140000 tokens exceeds max context window of 131072 tokens',
                    'The decoder prompt (length 131072) plus the number of requested output tokens (at least 1) is longer than the maximum model length of 131072.',
                    'oMLX prefill memory guard rejected this prompt: Prefill context too large for available memory (preflight safety guard, kv_len=9000).')
        picture = ('The decoder prompt contains a(n) image item with 9000 embedding tokens, which exceeds the pre-allocated encoder cache size 4096. '
                   'Please reduce the input size or increase the encoder cache size by setting --limit-mm-per-prompt at startup.')
        full = 'oMLX memory guard: Request aborted during generation: process memory limit exceeded (158.0GB > 155.0GB).'  # A moment later there is room.
        for status, message, expected in (*((400, words, 'context_length_exceeded') for words in too_long),
                                          (400, 'Unexpected reasoning effort high.', 'invalid_prompt'), (404, 'No such model.', 'invalid_prompt'),
                                          (400, picture, 'invalid_prompt'), (400, full, 'backend_error'),
                                          (429, 'Server is busy.', 'backend_error'), (503, 'Loading model', 'backend_error'), (500, too_long[0], 'backend_error')):
            with self.subTest(status=status, message=message):
                last = self.finished({'error': {'message': message, 'code': 'backend_error', 'status': status}})
                self.assertEqual((last['type'], last['response']['error']), ('response.failed', {'code': expected, 'message': message}))
        # vLLM's own error, in a stream that had begun.
        last = self.finished({'error': {'object': 'error', 'message': too_long[0], 'type': 'BadRequestError', 'code': 400}})
        self.assertEqual(last['response']['error']['code'], 'context_length_exceeded')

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
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'running', AsyncMock(return_value=[MODEL])),
                        patch.object(s, 'read_machine', AsyncMock(return_value={'online': True}))]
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

    async def test_an_output_limit_that_does_not_fit_beside_the_prompt_is_left_out(self):
        """vLLM and SGLang refuse a prompt that leaves less than max_tokens of the window. Codex names no limit and got one of
        32,768, so with a window of 131,072 every request of a thread failed from 98,304 tokens on; it compacts at 117,964."""
        said = ('This model\'s maximum context length is 131072 tokens. However, you requested 32768 output tokens and your prompt contains at '
                'least 98305 input tokens, for a total of at least 131073 tokens. Please reduce the length of the input prompt.',
                'Requested token count exceeds the model\'s maximum context length of 131072 tokens. You requested a total of 137768 tokens: 105000 '
                'tokens from the input messages and 32768 tokens for the completion.',
                # SGLang 1.0.1. The words after the first 240 characters are not passed on.
                'Requested token count exceeds the model\'s maximum context length. This model\'s maximum context length is 131072 tokens on this server. '
                'You requested a total of 137768 tokens: 105000 tokens from the input messages and 32768 tokens for the completion. Please reduce the '
                'number of tokens in the input messages or the completion to fit within the limit.')
        reply = b''.join(sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n'))
        for words, fits, expected in (*((words, True, 'response.completed') for words in said), (said[0], False, 'response.failed')):
            sent = []

            def upstream(req):
                if req.url.path != '/v1/chat/completions':
                    return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
                sent.append(json.loads(req.content))
                if fits and 'max_tokens' not in sent[-1]: return httpx.Response(200, content=reply)
                return httpx.Response(400, json={'object': 'error', 'message': words, 'code': 400})
            await s.RT.http.aclose()
            s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            body = {'model': MODEL, 'stream': True, 'input': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'hi'}]}]}
            with self.subTest(words=words[:40], fits=fits):
                self.assertEqual(events((await self.lan.post('/v1/responses', json=body)).content)[-1]['type'], expected)
                self.assertEqual([row.get('max_tokens') for row in sent], [32768, None])
                trace = list(s.deck_runtime().traces.values())[-1].data
                self.assertEqual((trace['status'], trace['round']), ('completed' if fits else 'failed', 1))

    async def test_a_thread_with_more_pictures_than_the_runtime_takes_goes_on_with_the_newest(self):
        """Codex keeps every picture of a thread, so from the fifth on a vLLM that takes four refused each later turn."""
        reply = b''.join(sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n'))
        look = lambda n: [{'type': 'function_call', 'call_id': f'c{n}', 'name': 'view_image', 'arguments': '{}'},
                          {'type': 'function_call_output', 'call_id': f'c{n}', 'output': [{'type': 'input_image', 'image_url': f'data:image/png;base64,{n}'}]}]
        ask = {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Compare the shots.'}]}
        pictures = lambda chat: [part['image_url']['url'][-1] for m in chat['messages'] if isinstance(m.get('content'), list) for part in m['content'] if part['type'] == 'image_url']
        for words, most in (('At most {} image(s) may be provided in one prompt.', 4), ('Image count 6 exceeds limit {} per request.', 2), ('At most {} image(s) may be provided in one prompt.', 0)):
            sent = []

            def upstream(req):
                if req.url.path != '/v1/chat/completions':
                    return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
                sent.append(json.loads(req.content))
                if len(pictures(sent[-1])) <= most and most: return httpx.Response(200, content=reply)
                return httpx.Response(400, json={'error': {'message': words.format(most), 'type': 'BadRequestError', 'code': 400}})
            await s.RT.http.aclose()
            s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            s.deck_runtime().db.put('profiles', MODEL, {'id': MODEL, 'engine': 'vllm', 'profile': s.PROFILES[MODEL], 'vision': True, 'capabilities': {'tools': True}})
            body = {'model': MODEL, 'stream': True, 'input': [ask, *(item for n in range(6) for item in look(n))]}
            with self.subTest(words=words, most=most):
                last = events((await self.lan.post('/v1/responses', json=body)).content)[-1]
                self.assertEqual(last['type'], 'response.completed' if most else 'response.failed')
                self.assertEqual([pictures(chat) for chat in sent], [list('012345'), list('012345')[-most:]] if most else [list('012345')])
                if most: self.assertIn(f'at most {most} per request', json.dumps(sent[-1]))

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
