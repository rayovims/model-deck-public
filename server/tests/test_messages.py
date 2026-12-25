"""The Anthropic Messages API on the LAN gateway: Claude Code served as a chat completion."""
import asyncio
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import support
from support import MODEL, Chunks, sse
from model_deck_server import anthropic, responses, server as s
from model_deck_server.images import NOT_SEEN
from model_deck_server.store import Conflict


def events(raw):
    """The Anthropic SSE events of a stream, in order, with their event names."""
    out = []
    name = None
    for line in raw.decode().split('\n'):
        if line.startswith('event: '):
            name = line[7:]
        elif line.startswith('data: '):
            data = json.loads(line[6:])
            out.append((name or data.get('type'), data))
    return out


CLAUDE_TOOLS = [
    {'name': 'bash', 'description': 'Run a shell command', 'input_schema': {'type': 'object', 'properties': {'cmd': {'type': 'string'}}}},
    {'name': 'read_file', 'description': 'Read a file', 'input_schema': {'type': 'object', 'properties': {'path': {'type': 'string'}}}},
]


class TranslationTests(unittest.TestCase):
    def test_a_claude_turn_becomes_chat_messages_and_functions(self):
        payload = {'model': MODEL, 'max_tokens': 4096, 'system': [{'type': 'text', 'text': 'You are Claude Code.'}],
                   'messages': [
                       {'role': 'user', 'content': [{'type': 'text', 'text': 'List files'},
                                                    {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'AA'}}]},
                       {'role': 'assistant', 'content': [
                           {'type': 'thinking', 'thinking': 'Use the shell.', 'signature': 'x'},
                           {'type': 'text', 'text': 'Checking.'},
                           {'type': 'tool_use', 'id': 'toolu_1', 'name': 'bash', 'input': {'cmd': 'ls'}}]},
                       {'role': 'user', 'content': [
                           {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': [{'type': 'text', 'text': 'a.txt'}]},
                           {'type': 'text', 'text': 'and then?'}]},
                   ],
                   'tools': CLAUDE_TOOLS, 'thinking': {'type': 'enabled', 'budget_tokens': 10240}, 'stop_sequences': ['STOP'], 'stream': True}
        chat = anthropic.chat_request(payload, 1000000, ['low', 'high', 'max'], vision=True)
        roles = [m['role'] for m in chat['messages']]
        self.assertEqual(roles, ['system', 'user', 'assistant', 'tool', 'user'])
        self.assertEqual(chat['messages'][0]['content'], 'You are Claude Code.')
        self.assertEqual(chat['messages'][1]['content'][0], {'type': 'text', 'text': 'List files'})
        self.assertEqual(chat['messages'][1]['content'][1], {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA'}})
        turn = chat['messages'][2]
        self.assertEqual(turn['reasoning_content'], 'Use the shell.')
        self.assertEqual(turn['content'], 'Checking.')
        self.assertEqual([(c['id'], c['function']['name'], c['function']['arguments']) for c in turn['tool_calls']],
                         [('toolu_1', 'bash', '{"cmd": "ls"}')])
        self.assertEqual((chat['messages'][3]['tool_call_id'], chat['messages'][3]['content']), ('toolu_1', 'a.txt'))
        self.assertEqual(chat['messages'][4]['content'], 'and then?')
        self.assertEqual([t['function']['name'] for t in chat['tools']], ['bash', 'read_file'])
        self.assertEqual((chat['reasoning_effort'], chat['max_tokens'], chat['stream'], chat['stop']), ('high', 4096, True, ['STOP']))

    def test_a_string_system_and_content_still_translate(self):
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'system': 'Be brief.',
                                       'messages': [{'role': 'user', 'content': 'hi'}]}, 1000, [])
        self.assertEqual(chat['messages'], [{'role': 'system', 'content': 'Be brief.'}, {'role': 'user', 'content': 'hi'}])
        self.assertNotIn('stream', chat)

    def test_claude_code_system_messages_fold_into_one_system_prompt_then_user_text(self):
        # Claude Code 2.1.295's shape: its hook output follows the first prompt, and a token note follows a tool result.
        payload = {'model': MODEL, 'max_tokens': 100, 'system': [{'type': 'text', 'text': 'You are Claude Code.'}],
                   'messages': [
                       {'role': 'system', 'content': [{'type': 'text', 'text': 'Environment: Windows.'}]},
                       {'role': 'system', 'content': 'Today is 2026-10-12.'},
                       {'role': 'user', 'content': [{'type': 'text', 'text': 'List files'}]},
                       {'role': 'system', 'content': [{'type': 'text', 'text': 'SessionStart hook success.'}]},
                       {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'bash', 'input': {'cmd': 'ls'}}]},
                       {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'a.txt'}]},
                       {'role': 'system', 'content': '<total_tokens>9 tokens left</total_tokens>'},
                   ]}
        chat = anthropic.chat_request(payload, 1000, [])
        self.assertEqual([m['role'] for m in chat['messages']], ['system', 'user', 'user', 'assistant', 'tool', 'user'])
        self.assertEqual(chat['messages'][0]['content'], 'You are Claude Code.\n\nEnvironment: Windows.\n\nToday is 2026-10-12.')
        self.assertEqual(chat['messages'][2]['content'], 'SessionStart hook success.')
        self.assertEqual(chat['messages'][5]['content'], '<total_tokens>9 tokens left</total_tokens>')

    def test_a_leading_system_message_is_the_system_prompt_when_none_is_sent(self):
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'messages': [
            {'role': 'system', 'content': 'Be brief.'}, {'role': 'system', 'content': ''},
            {'role': 'user', 'content': 'hi'}, {'role': 'system', 'content': [{'type': 'text', 'text': ''}]}]}, 1000, [])
        self.assertEqual(chat['messages'], [{'role': 'system', 'content': 'Be brief.'}, {'role': 'user', 'content': 'hi'}])

    def test_an_unknown_role_is_still_refused(self):
        with self.assertRaises(Conflict):
            anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'narrator', 'content': 'hi'}]}, 1000, [])

    @staticmethod
    def read_screenshot_turn(*image_data):
        """Claude Code reading pictures: each Read result holds one image block, then a reminder as user text."""
        calls = [{'type': 'tool_use', 'id': f'toolu_{n}', 'name': 'read_file', 'input': {'path': f'{n}.png'}} for n in range(len(image_data))]
        results = [{'type': 'tool_result', 'tool_use_id': f'toolu_{n}',
                    'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': data}}]}
                   for n, data in enumerate(image_data)]
        return {'model': MODEL, 'max_tokens': 100, 'tools': CLAUDE_TOOLS, 'messages': [
            {'role': 'user', 'content': 'What do the screenshots say?'},
            {'role': 'assistant', 'content': calls},
            {'role': 'user', 'content': results + [{'type': 'text', 'text': '<system-reminder>ok</system-reminder>'}]}]}

    def test_the_tools_a_search_loaded_are_named_in_its_answer(self):
        """Claude Code answers its ToolSearch with references alone. The API writes the definitions there; a local model read an
        empty answer, as if nothing had been found."""
        found = [{'type': 'tool_reference', 'tool_name': name} for name in ('mcp__memory__memory_read', 'WebFetch')]
        turn = [{'role': 'user', 'content': 'Read the note.'},
                {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'ToolSearch', 'input': {'query': 'note'}}]},
                {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': found}]}]
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'messages': turn}, 1000, [])
        self.assertEqual(chat['messages'][-1], {'role': 'tool', 'tool_call_id': 'toolu_1',
                                                'content': 'mcp__memory__memory_read is loaded. You can call it now.\n\nWebFetch is loaded. You can call it now.'})

    def test_a_vision_model_gets_tool_result_images_in_the_user_message_after_the_results(self):
        chat = anthropic.chat_request(self.read_screenshot_turn('AA', 'BB'), 1000, [], True)
        self.assertEqual([m['role'] for m in chat['messages']], ['user', 'assistant', 'tool', 'tool', 'user'])
        self.assertEqual([m['content'] for m in chat['messages'][2:4]], ['[The image is in the next user message.]'] * 2)
        self.assertEqual(chat['messages'][4]['content'], [
            {'type': 'text', 'text': 'Images from the tool results above:'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA'}},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,BB'}},
            {'type': 'text', 'text': '<system-reminder>ok</system-reminder>'}])

    def test_a_tool_result_keeps_its_text_beside_the_image_note(self):
        payload = self.read_screenshot_turn('AA')
        payload['messages'][2]['content'][0]['content'].insert(0, {'type': 'text', 'text': 'Frame 12 of C2964.'})
        chat = anthropic.chat_request(payload, 1000, [], True)
        self.assertEqual(chat['messages'][2]['content'], 'Frame 12 of C2964.\n\n[The image is in the next user message.]')

    def test_a_model_without_vision_is_told_it_has_not_seen_a_picture(self):
        payload = self.read_screenshot_turn('AA')
        payload['messages'].append({'role': 'user', 'content': [{'type': 'text', 'text': 'And this?'},
                                                                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'BB'}}]})
        chat = anthropic.chat_request(payload, 1000, [])
        self.assertEqual([m['role'] for m in chat['messages']], ['user', 'assistant', 'tool', 'user', 'user'])
        self.assertEqual(chat['messages'][2]['content'], NOT_SEEN)
        self.assertEqual(chat['messages'][3]['content'], '<system-reminder>ok</system-reminder>')
        self.assertEqual(chat['messages'][4]['content'], [{'type': 'text', 'text': 'And this?'}, {'type': 'text', 'text': NOT_SEEN}])

    def test_past_the_models_image_limit_the_oldest_images_become_text(self):
        chat = anthropic.chat_request(self.read_screenshot_turn('AA', 'BB', 'CC'), 1000, [], True, 2)
        parts = chat['messages'][-1]['content']
        self.assertEqual(parts[1], {'type': 'text', 'text': '[An earlier image, left out: this model reads at most 2 per request.]'})
        self.assertEqual([p['image_url']['url'] for p in parts if p['type'] == 'image_url'],
                         ['data:image/png;base64,BB', 'data:image/png;base64,CC'])

    def test_max_tokens_is_capped_by_the_model_context(self):
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 32000, 'messages': []}, 4096, [])
        self.assertEqual(chat['max_tokens'], 4095)

    def test_thinking_maps_to_an_effort_the_model_takes(self):
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'messages': [], 'thinking': {'type': 'enabled', 'budget_tokens': 40000}}, 1000, ['low', 'medium', 'xhigh'])
        self.assertEqual(chat['reasoning_effort'], 'xhigh')
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'messages': [], 'thinking': {'type': 'disabled'}}, 1000, ['low', 'high'])
        self.assertFalse(chat['thinking'])
        chat = anthropic.chat_request({'model': MODEL, 'max_tokens': 100, 'messages': [], 'thinking': {'type': 'enabled', 'budget_tokens': 10240}}, 1000, [])
        self.assertTrue(chat['thinking'])
        self.assertNotIn('reasoning_effort', chat)

    def test_claude_code_s_effort_level_picks_the_effort(self):
        # Claude Code 2.1.300: adaptive thinking, with /effort in output_config.
        def turn(effort, thinking='adaptive'):
            payload = {'model': MODEL, 'max_tokens': 100, 'messages': [], 'thinking': {'type': thinking}}
            if thinking == 'enabled':
                payload['thinking']['budget_tokens'] = 40000
            if effort:
                payload['output_config'] = {'effort': effort}
            return anthropic.chat_request(payload, 1000, ['low', 'medium', 'high'])
        self.assertEqual(turn('low')['reasoning_effort'], 'low')
        self.assertEqual(turn('medium')['reasoning_effort'], 'medium')
        self.assertEqual(turn('max')['reasoning_effort'], 'high')
        # A named level outranks the budget.
        self.assertEqual(turn('low', 'enabled')['reasoning_effort'], 'low')
        # Adaptive without a level thinks at the model's default.
        chat = turn(None)
        self.assertTrue(chat['thinking'])
        self.assertNotIn('reasoning_effort', chat)

    def test_claude_code_s_subagent_status_line_is_answered_without_thinking(self):
        ask = ('Describe your most recent action in 3-5 words using present tense (-ing). '
               'Name the file or function, not the branch. Do not use tools.')
        payload = {'model': MODEL, 'max_tokens': 32000, 'thinking': {'type': 'adaptive'},
                   'output_config': {'effort': 'high'},
                   'messages': [{'role': 'user', 'content': 'Build the left frame.'},
                                {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Reading the API docs.'}]},
                                {'role': 'user', 'content': [{'type': 'text', 'text': ask}]}]}
        chat = anthropic.chat_request(payload, 51200, ['low', 'medium', 'high'])
        self.assertEqual((chat['thinking'], chat['max_tokens']), (False, 64))
        self.assertNotIn('reasoning_effort', chat)
        # The same words earlier in a conversation change nothing.
        payload['messages'].append({'role': 'assistant', 'content': 'Building frame'})
        payload['messages'].append({'role': 'user', 'content': 'Keep going.'})
        chat = anthropic.chat_request(payload, 51200, ['low', 'medium', 'high'])
        self.assertEqual((chat['thinking'], chat['reasoning_effort'], chat['max_tokens']), (True, 'high', 32000))

    def test_tool_choice_maps(self):
        self.assertIsNone(anthropic.tool_choice_request(None))
        self.assertEqual(anthropic.tool_choice_request({'type': 'auto'}), 'auto')
        self.assertEqual(anthropic.tool_choice_request({'type': 'any'}), 'required')
        self.assertEqual(anthropic.tool_choice_request({'type': 'none'}), 'none')
        self.assertEqual(anthropic.tool_choice_request({'type': 'tool', 'name': 'bash'}), {'type': 'function', 'function': {'name': 'bash'}})

    def test_max_tokens_is_required(self):
        with self.assertRaises(Conflict):
            anthropic.chat_request({'model': MODEL, 'messages': []}, 1000, [])

    def test_a_completed_completion_becomes_a_message(self):
        completion = {'id': 'chatcmpl-1', 'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {
            'role': 'assistant', 'reasoning_content': 'Think.', 'content': 'Running.',
            'tool_calls': [{'id': 'call_1', 'type': 'function', 'function': {'name': 'bash', 'arguments': '{"cmd":"ls"}'}}]}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}}
        message = anthropic.message_response(completion, MODEL)
        self.assertEqual((message['type'], message['role'], message['stop_reason']), ('message', 'assistant', 'tool_use'))
        self.assertEqual([(b['type']) for b in message['content']], ['thinking', 'text', 'tool_use'])
        self.assertEqual(message['content'][2], {'type': 'tool_use', 'id': 'call_1', 'name': 'bash', 'input': {'cmd': 'ls'}})
        self.assertEqual(message['usage'], {'input_tokens': 10, 'output_tokens': 5})

    def test_a_length_stop_is_max_tokens(self):
        completion = {'choices': [{'index': 0, 'finish_reason': 'length', 'message': {'role': 'assistant', 'content': 'x'}}], 'usage': {}}
        self.assertEqual(anthropic.message_response(completion, MODEL)['stop_reason'], 'max_tokens')


class StreamTests(unittest.TestCase):
    def feed(self, stream, *chat_events):
        raw = b''.join(sse(*chat_events, b'data: [DONE]\n\n'))
        out = stream.start()
        for cut in range(0, len(raw), 29):
            out += b''.join(stream.feed(raw[cut:cut + 29]))
        return out + b''.join(stream.close())

    def test_the_chat_stream_becomes_messages_events(self):
        stream = anthropic.Stream(MODEL)
        out = self.feed(stream,
                        {'choices': [{'index': 0, 'delta': {'role': 'assistant'}}]},
                        {'choices': [{'index': 0, 'delta': {'reasoning_content': 'Think'}}]},
                        {'choices': [{'index': 0, 'delta': {'content': 'Hel'}}]},
                        {'choices': [{'index': 0, 'delta': {'content': 'lo'}}]},
                        {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_a', 'function': {'name': 'bash', 'arguments': '{"cm'}}]}}]},
                        {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': 'd":"ls"}'}}]}}]},
                        {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                         'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}})
        kinds = [name for name, _ in events(out)]
        self.assertEqual(kinds[0], 'message_start')
        self.assertEqual(kinds[-1], 'message_stop')
        self.assertEqual([k for k in kinds if k == 'content_block_start'], ['content_block_start'] * 3)
        started = [d for name, d in events(out) if name == 'content_block_start']
        self.assertEqual([b['content_block']['type'] for b in started], ['thinking', 'text', 'tool_use'])
        self.assertEqual((started[2]['index'], started[2]['content_block']['id'], started[2]['content_block']['name']), (2, 'call_a', 'bash'))
        deltas = [d for name, d in events(out) if name == 'content_block_delta']
        self.assertEqual([d['delta']['type'] for d in deltas], ['thinking_delta', 'text_delta', 'text_delta', 'input_json_delta', 'input_json_delta'])
        self.assertEqual(deltas[1]['delta']['text'] + deltas[2]['delta']['text'], 'Hello')
        json_text = ''.join(d['delta']['partial_json'] for d in deltas if d['delta']['type'] == 'input_json_delta')
        self.assertEqual(json.loads(json_text), {'cmd': 'ls'})
        stopped = [d for name, d in events(out) if name == 'content_block_stop']
        self.assertEqual([b['index'] for b in stopped], [0, 1, 2])
        final = [d for name, d in events(out) if name == 'message_delta'][-1]
        self.assertEqual((final['delta']['stop_reason'], final['usage']['output_tokens']), ('tool_use', 5))
        message = events(out)[0][1]['message']
        self.assertEqual((message['type'], message['role'], message['model'], message['stop_reason']), ('message', 'assistant', MODEL, None))

    def test_calls_come_out_whole_however_a_runtime_sends_them(self):
        """Not every runtime numbers its calls: two whole ones without an index, or both as 0, became one with broken arguments."""
        def call(number, ident, name, arguments):
            function = {k: v for k, v in (('name', name), ('arguments', arguments)) if v is not None}
            return {**({} if number is None else {'index': number}), 'id': ident, 'type': 'function', 'function': function}
        first, second = '{"cmd":"ls"}', '{"cmd":"pwd"}'
        two = [('bash', first), ('bash', second)]
        shapes = {
            'numbered': ([call(0, 'a', 'bash', ''), call(0, None, None, first), call(1, 'b', 'bash', second)], two),
            'without a number': ([call(None, 'a', 'bash', first), call(None, 'b', 'bash', second)], two),
            'without a number or an id': ([call(None, None, 'bash', first), call(None, None, 'bash', second)], two),
            'all as the first': ([call(0, 'a', 'bash', first), call(0, 'b', 'bash', second)], two),
            'pieces without a number': ([call(None, 'a', 'bash', ''), call(None, None, None, first[:5]), call(None, None, None, first[5:])], two[:1]),
            'a new id on every piece': ([call(0, 'a', 'bash', first[:5]), call(0, 'b', None, first[5:])], two[:1]),
            'the name on every piece': ([call(0, 'a', 'bash', first[:5]), call(0, 'a', 'bash', first[5:])], two[:1]),
            'the name after the call began': ([call(0, 'a', None, ''), call(0, None, 'bash', first)], two[:1]),
            'arguments as an object': ([call(0, 'a', 'bash', {'cmd': 'ls'})], [('bash', '{"cmd": "ls"}')]),
        }
        for shape, (pieces, expected) in shapes.items():
            chunks = [{'choices': [{'index': 0, 'delta': {'tool_calls': [piece]}}]} for piece in pieces]
            chunks.append({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})
            with self.subTest(shape=shape, client='Claude Code'):
                out = events(self.feed(anthropic.Stream(MODEL), *chunks))
                blocks = {d['index']: [d['content_block']['name'], ''] for name, d in out if name == 'content_block_start'}
                for name, d in out:
                    if name == 'content_block_delta': blocks[d['index']][1] += d['delta']['partial_json']
                self.assertEqual([tuple(block) for block in blocks.values()], expected)
                self.assertEqual([d['delta']['stop_reason'] for name, d in out if name == 'message_delta'], ['tool_use'])
            with self.subTest(shape=shape, client='Codex'):
                raw = self.feed(responses.Stream(MODEL, responses.Tools()), *chunks)
                done = [json.loads(line[6:]) for line in raw.decode().splitlines() if line.startswith('data: ')]
                self.assertEqual([(e['item']['name'], e['item']['arguments']) for e in done if e['type'] == 'response.output_item.done'], expected)
        whole = {'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': None, 'tool_calls': [call(None, None, 'bash', {'cmd': 'ls'})]}}]}
        message = anthropic.message_response(whole, MODEL)
        self.assertEqual((message['stop_reason'], message['content'][0]['input']), ('tool_use', {'cmd': 'ls'}))

    def test_vllm_reasoning_cache_and_tensorfold_timing_reach_claude_code(self):
        timing = {'tokens_per_second': 94.7, 'seconds': 0.127, 'prefill_seconds': 0.345, 'time_to_first_token': 0.346}
        stream = anthropic.Stream(MODEL)
        out = self.feed(stream,
                        {'choices': [{'index': 0, 'delta': {'reasoning': 'Think'}}]},
                        {'choices': [{'index': 0, 'delta': {'content': 'ok'}}]},
                        {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'tensorfold': timing},
                        {'choices': [], 'usage': {'prompt_tokens': 9360, 'completion_tokens': 9, 'prompt_tokens_details': {'cached_tokens': 8192}}})
        started = [d['content_block']['type'] for name, d in events(out) if name == 'content_block_start']
        self.assertEqual(started, ['thinking', 'text'])
        final = [d for name, d in events(out) if name == 'message_delta'][-1]
        self.assertEqual(final['usage'], {'input_tokens': 1168, 'cache_read_input_tokens': 8192, 'output_tokens': 9})
        self.assertEqual(final['tensorfold'], timing)
        completion = {'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'reasoning': 'Think.', 'content': 'ok'}}],
                      'usage': {'prompt_tokens': 25, 'completion_tokens': 9, 'prompt_tokens_details': {'cached_tokens': 0}}, 'tensorfold': timing}
        message = anthropic.message_response(completion, MODEL)
        self.assertEqual([b['type'] for b in message['content']], ['thinking', 'text'])
        self.assertEqual(message['usage'], {'input_tokens': 25, 'cache_read_input_tokens': 0, 'output_tokens': 9})
        self.assertEqual(message['tensorfold'], timing)

    def test_a_plain_reply_opens_and_closes_one_text_block(self):
        stream = anthropic.Stream(MODEL)
        out = self.feed(stream, {'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}],
                                 'usage': {'prompt_tokens': 4, 'completion_tokens': 1, 'total_tokens': 5}})
        kinds = [name for name, _ in events(out)]
        self.assertEqual(kinds, ['message_start', 'content_block_start', 'content_block_delta', 'content_block_stop', 'message_delta', 'message_stop'])
        started = [d for name, d in events(out) if name == 'content_block_start'][0]
        self.assertEqual((started['index'], started['content_block']), (0, {'type': 'text', 'text': ''}))

    def test_a_length_stop_is_max_tokens_and_a_backend_error_fails_the_stream(self):
        stream = anthropic.Stream(MODEL)
        out = self.feed(stream, {'choices': [{'index': 0, 'delta': {'content': 'x'}, 'finish_reason': 'length'}]})
        self.assertEqual([d for name, d in events(out) if name == 'message_delta'][-1]['delta']['stop_reason'], 'max_tokens')
        stream = anthropic.Stream(MODEL)
        out = stream.feed(b'data: {"error":{"message":"The model connection ended. Retry shortly.","code":"upstream_unavailable"}}\n\n')
        last = events(b''.join(out + stream.close()))[-1]
        self.assertEqual(last[0], 'error')
        self.assertEqual(last[1]['error']['type'], 'api_error')

    def test_a_line_that_cannot_be_read_costs_only_itself(self):
        out = self.feed(anthropic.Stream(MODEL), {'choices': [{'index': 0, 'delta': {'content': 'one '}}]},
                        b'data: {"choices":[{"index":0,"delta":{"content":"cut o\n\n', b'data:\n\n', b'data: []\n\n', b'data: null\n\n',
                        b'data: {"choices":[{"index":0,"delta":{"content":"\xff\xfe"}}]}\n\n',
                        {'choices': [{'index': 0, 'delta': {'content': 'two'}, 'finish_reason': 'stop'}]})
        self.assertEqual(''.join(d['delta']['text'] for name, d in events(out) if name == 'content_block_delta'), 'one two')
        self.assertEqual(events(out)[-1][0], 'message_stop')

    def test_a_null_takes_nothing_back_and_ends_nothing(self):
        """An error of null failed Codex's reply, nulls after the counts left it without any, and a choice of null broke the stream off."""
        words = {'choices': [{'index': 0, 'delta': {'content': 'one'}, 'finish_reason': 'stop'}], 'error': None}
        counts = {'choices': [], 'usage': {'prompt_tokens': 9, 'completion_tokens': 3, 'total_tokens': 12, 'prompt_tokens_details': {'cached_tokens': 4}}}
        nulls = {'choices': [], 'usage': {'prompt_tokens': None, 'completion_tokens': None, 'total_tokens': None, 'prompt_tokens_details': None}}
        for name, odd in (('a choice', {'choices': [None]}), ('choices', {'choices': 7}), ('a delta', {'choices': [{'delta': 'one'}]}),
                          ('a call', {'choices': [{'index': 0, 'delta': {'tool_calls': [None]}}]})):
            with self.subTest(odd=name):
                out = events(self.feed(anthropic.Stream(MODEL), odd, words, counts, nulls))
                self.assertEqual((out[-1][0], out[-2][1]['delta']['stop_reason'], out[-2][1]['usage']),
                                 ('message_stop', 'end_turn', {'input_tokens': 5, 'cache_read_input_tokens': 4, 'output_tokens': 3}))
                last = events(self.feed(responses.Stream(MODEL, responses.Tools()), odd, words, counts, nulls))[-1][1]
                self.assertEqual((last['type'], last['response']['output'][0]['content'][0]['text']), ('response.completed', 'one'))
                usage = last['response']['usage']
                self.assertEqual((usage['input_tokens'], usage['input_tokens_details']['cached_tokens'], usage['output_tokens']), (9, 4, 3))

    def test_claude_code_hears_of_an_error_once(self):
        for chunks in (({'error': {'message': 'Out of memory.'}},), ()):
            stream = anthropic.Stream(MODEL)
            out = b''.join(event for chunk in sse(*chunks) for event in stream.feed(chunk)) + b''.join(stream.close())
            self.assertEqual([kind for kind, _ in events(out)], ['error'])

    def test_a_tool_call_with_a_lost_piece_is_never_run(self):
        """The line that could not be read was left out of the call as well: Claude Code and Codex ran `touch list-final.txt`
        where the model had written `touch list-2026-12-24-final.txt`."""
        def piece(arguments, **more):
            return {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, **more, 'function': {'name': 'bash', 'arguments': arguments} if more else {'arguments': arguments}}]}}]}
        first, last = piece('{"cmd":"touch list-', id='call_a'), piece('-final.txt"}')
        lost = b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"2026-12-24\n\n'
        garbled = b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"2026\xff"}}]}}]}\n\n'
        end = {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]}
        text = {'choices': [{'index': 0, 'delta': {'content': 'Now the file.'}}]}
        for name, chunks in (('its middle', (first, lost, last, end)), ('its middle, in broken UTF-8', (first, garbled, last, end)), ('its beginning', (text, lost, last, end)),
                             ('its end', (first, last, lost, end)), ('all of it', (text, lost, end)), ('something before it', (lost, first, last, end))):
            with self.subTest(lost=name, client='Claude Code'):
                out = events(self.feed(anthropic.Stream(MODEL), *chunks))
                self.assertEqual((out[-1][0], out[-1][1]['error']['type']), ('error', 'api_error'))  # A passing error: it asks again.
                self.assertNotIn('message_stop', [kind for kind, _ in out])
            with self.subTest(lost=name, client='Codex'):
                out = [data for _, data in events(self.feed(responses.Stream(MODEL, responses.Tools()), *chunks))]
                self.assertEqual((out[-1]['type'], out[-1]['response']['error']['code']), ('response.failed', 'server_error'))
                self.assertNotIn('function_call', [e['item']['type'] for e in out if e['type'] == 'response.output_item.done'])
        empty = events(self.feed(anthropic.Stream(MODEL), first, b'data:\n\n', last, end))  # Nothing was lost with an empty line.
        self.assertEqual(empty[-1][0], 'message_stop')

    def test_an_error_that_is_only_words_ends_the_reply_with_them(self):
        out = self.feed(anthropic.Stream(MODEL), {'choices': [{'index': 0, 'delta': {'content': 'one '}}]}, {'error': 'Generation failed'})
        name, last = events(out)[-1]
        self.assertEqual((name, last['error']['type'], last['error']['message']), ('error', 'api_error', 'Generation failed'))

    def test_keep_alive_comments_become_ping_events(self):
        stream = anthropic.Stream(MODEL)
        out = stream.start() + b''.join(stream.feed(b': processing\n\n'))
        self.assertEqual([name for name, _ in events(out)], ['message_start', 'ping'])
        self.assertNotIn(b': processing', out)

    def test_the_counts_a_runtime_gives_outside_its_usage_reach_claude_code(self):
        reply = {'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}
        timed = {**reply, 'timings': {'cache_n': 900, 'prompt_n': 100, 'predicted_n': 7}}
        empty = {'choices': [], 'usage': {'prompt_tokens': None, 'completion_tokens': None, 'total_tokens': None, 'prompt_tokens_details': None}}
        progress = {'choices': [], 'prompt_progress': {'total': 1000, 'cache': 900, 'processed': 1000}}
        whole = {'input_tokens': 100, 'cache_read_input_tokens': 900, 'output_tokens': 7}
        for says, chunks, expected in (('timings', (timed,), whole), ('timings and an empty usage', (timed, empty), whole),
                                       ('progress', (progress, reply), {**whole, 'output_tokens': 0}), ('nothing', (reply, empty), {'output_tokens': 0})):
            with self.subTest(says=says):
                final = [d for name, d in events(self.feed(anthropic.Stream(MODEL), *chunks)) if name == 'message_delta'][-1]
                self.assertEqual(final['usage'], expected)
        completion = {'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}], 'timings': timed['timings'], 'usage': empty['usage']}
        self.assertEqual(anthropic.message_response(completion, MODEL)['usage'], whole)
        del completion['timings']
        self.assertEqual(anthropic.message_response(completion, MODEL)['usage'], {'input_tokens': 0, 'output_tokens': 0})

    def test_usage_without_choices_is_kept(self):
        stream = anthropic.Stream(MODEL)
        out = self.feed(stream, {'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}],
                                 'usage': {'prompt_tokens': 4, 'completion_tokens': 1}})


class KeepaliveTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_silent_stream_gets_keepalives_until_its_next_chunk(self):
        async def slow():
            yield b'a'
            await asyncio.sleep(0.25)
            yield b'b'
        got = [chunk async for chunk in s.with_keepalive(slow(), 0.1)]
        self.assertEqual(got[0], b'a')
        self.assertEqual(got[-1], b'b')
        self.assertGreaterEqual(got.count(None), 1)

    async def test_closing_early_cancels_the_pending_read(self):
        reading = asyncio.Event()
        cancelled = asyncio.Event()

        async def stuck():
            reading.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            yield b'never'
        chunks = s.with_keepalive(stuck(), 0.05)
        self.assertIsNone(await anext(chunks))
        await chunks.aclose()
        await asyncio.wait_for(cancelled.wait(), 1)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = __import__('tempfile').TemporaryDirectory()
        support.configure(self.tmp.name)
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'running', __import__('unittest.mock', fromlist=['AsyncMock']).AsyncMock(return_value=[MODEL]))]
        for p in self.patches: p.start()
        self.sent = []
        self.chunks = []

        def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': MODEL, 'name': 'DeepSeek', 'status': {'value': 'loaded'}},
                                                          {'id': 'gpt-oss-120b', 'status': {'value': 'unloaded'}}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/v1/chat/completions':
                self.sent.append(json.loads(req.content))
                return httpx.Response(200, stream=Chunks(self.chunks), headers={'content-type': 'text/event-stream'})
            if req.url.path == '/tokenize':
                return httpx.Response(200, json={'tokens': [1] * 14})
            return httpx.Response(200, json={'ok': True})
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.lan = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://test:9292')

    async def asyncTearDown(self):
        await s.deck_runtime().close()
        await self.lan.aclose(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def test_claude_code_gets_a_messages_stream_from_a_chat_backend(self):
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}],
                           'usage': {'prompt_tokens': 4, 'completion_tokens': 1, 'total_tokens': 5}}, b'data: [DONE]\n\n')
        body = json.dumps({'model': MODEL, 'max_tokens': 1024, 'system': 'Be brief.', 'stream': True,
                           'messages': [{'role': 'user', 'content': 'hi'}]}).encode()
        r = await self.lan.post('/v1/messages', content=body, headers={'content-type': 'application/json', 'anthropic-version': '2023-06-01'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers['content-type'].startswith('text/event-stream'), True)
        kinds = [name for name, _ in events(r.content)]
        self.assertEqual((kinds[0], kinds[-1]), ('message_start', 'message_stop'))
        chat = self.sent[0]
        self.assertEqual([m['role'] for m in chat['messages']], ['system', 'user'])
        self.assertEqual(chat['max_tokens'], 1024)
        self.assertFalse(s.RT.requests)

    async def test_a_keep_alive_never_lands_inside_a_line(self):
        """A runtime that stalled in the middle of an event got one there, which broke the event: a piece of a tool call was lost."""
        arguments = '{"cmd":"touch list-2026-12-24-final.txt"}'
        call = {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_a', 'function': {'name': 'bash', 'arguments': arguments}}]}}]}
        reply = b''.join(sse(call, {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]}, b'data: [DONE]\n\n'))
        for newline in (b'\n', b'\r\n'):
            sent = reply.replace(b'\n', newline)
            cuts = [0, sent.index(b'2026'), sent.index(newline) + len(newline), sent.index(b'"finish_reason'), len(sent)]
            self.chunks = [sent[a:b] for a, b in zip(cuts, cuts[1:])]
            for path, body in (('/v1/chat/completions', {'messages': [{'role': 'user', 'content': 'go'}]}),
                               ('/v1/messages', {'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'go'}]}),
                               ('/v1/responses', {'input': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'go'}]}]})):
                with self.subTest(path=path, newline=newline), patch.multiple(s, KEEPALIVE_SECONDS=.001, COUNT_SECONDS=.001):
                    # A client that asks for progress frames gets the runtime's bytes as they come.
                    raw = (await self.lan.post(path, json={'model': MODEL, 'stream': True, **body}, headers={'x-model-deck-progress': '1'})).content
                    self.assertTrue(b': processing\n\n' in raw or b'event: ping' in raw, raw)
                    got = [data for _, data in events(raw.replace(b'data: [DONE]', b''))]
                    if path == '/v1/chat/completions':
                        self.assertEqual([c['function']['arguments'] for e in got for c in e['choices'][0]['delta'].get('tool_calls', [])], [arguments])
                    elif path == '/v1/messages':
                        self.assertEqual([e['delta']['partial_json'] for e in got if e['type'] == 'content_block_delta'], [arguments])
                    else:
                        self.assertEqual([e['item']['arguments'] for e in got if e['type'] == 'response.output_item.done'], [arguments])

    async def test_a_reply_that_lost_a_piece_of_a_call_ends_there(self):
        """The runtime is let go and the history says the request failed, whatever it goes on to write."""
        closed = []

        class Writing(Chunks):
            async def __aiter__(self):
                for part in self.parts: yield part
                await asyncio.sleep(60)
            async def aclose(self): closed.append(True)
        lost = sse({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_a', 'function': {'name': 'bash', 'arguments': '{"cmd":"touch list-'}}]}}]},
                   b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"2026-12-24\n\n')

        def upstream(req):
            if req.url.path == '/v1/chat/completions': return httpx.Response(200, stream=Writing(lost), headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        for path, body, last in (('/v1/messages', {'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'go'}]}, 'error'),
                                 ('/v1/responses', {'input': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'go'}]}]}, 'response.failed')):
            with self.subTest(path=path):
                closed.clear()
                r = await asyncio.wait_for(self.lan.post(path, json={'model': MODEL, 'stream': True, **body}), 5)
                self.assertEqual((events(r.content)[-1][0], closed), (last, [True]))
                self.assertEqual(list(s.deck_runtime().traces.values())[-1].data['status'], 'failed')
                self.assertFalse(s.RT.requests)

    async def test_on_every_route_a_model_that_sees_gets_its_pictures_and_a_blind_one_a_note(self):
        deck = s.deck_runtime()
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        url = 'data:image/png;base64,AA'
        shown = {'type': 'input_image', 'image_url': url}
        turns = (('/v1/messages', TranslationTests.read_screenshot_turn('AA')),
                 ('/v1/messages', {'max_tokens': 16, 'messages': [{'role': 'user', 'content': [
                     {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'AA'}}]}]}),
                 ('/v1/chat/completions', {'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': 'Look.'}, {'type': 'image_url', 'image_url': {'url': url}}]}]}),
                 ('/v1/responses', {'input': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Look.'}, shown]}]}),
                 ('/v1/responses', {'input': [{'type': 'function_call', 'call_id': '1', 'name': 'view_image', 'arguments': '{}'},
                                              {'type': 'function_call_output', 'call_id': '1', 'output': [shown]}]}))
        # A limit of 0 beside vision is how a row was written, and some rows say vision only at their top level.
        for sees, says in ((True, {'maxImages': 0, 'capabilities': {'vision': True}}), (True, {'vision': True, 'capabilities': {'tools': True}}),
                           (False, {'maxImages': 0, 'vision': False, 'capabilities': {'tools': True}}), (False, {'maxImages': 4, 'capabilities': {'vision': False}})):
            deck.db.put('profiles', MODEL, {'id': MODEL, 'engine': 'llama.cpp', 'profile': s.PROFILES[MODEL], **says})
            for path, body in turns:
                with self.subTest(says=says, path=path, body=list(body)):
                    r = await self.lan.post(path, json={'model': MODEL, 'stream': True, **body})
                    self.assertEqual(r.status_code, 200, r.text)
                    sent = json.dumps(self.sent[-1]['messages'])
                    self.assertEqual((sent.count(url), sent.count(NOT_SEEN)), (1, 0) if sees else (0, 1), sent)
        self.assertFalse(s.RT.requests)

    async def test_a_chat_body_without_readable_messages_still_reaches_the_runtime(self):
        self.chunks = [b'data: [DONE]\n\n']
        for messages in (None, 'hi', ['hi'], [{'role': 'user', 'content': ['hi', None]}]):
            with self.subTest(messages=messages):
                r = await self.lan.post('/v1/chat/completions', json={'model': MODEL, 'stream': True, 'messages': messages})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(self.sent[-1]['messages'], messages)

    async def test_a_hand_configured_vision_profile_passes_the_screenshot_to_the_runtime(self):
        deck = s.deck_runtime()
        deck.db.put('profiles', MODEL, {'id': MODEL, 'engine': 'mlx', 'profile': s.PROFILES[MODEL],
                                        'maxImages': 1, 'capabilities': {'tools': True, 'vision': True}})
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        r = await self.lan.post('/v1/messages', json={**TranslationTests.read_screenshot_turn('AA', 'BB'), 'stream': True})
        self.assertEqual(r.status_code, 200, r.text)
        content = self.sent[0]['messages'][-1]['content']
        self.assertEqual([part['image_url']['url'] for part in content if part['type'] == 'image_url'], ['data:image/png;base64,BB'])

    async def test_hand_configured_reasoning_profiles_can_turn_thinking_off_for_short_answers(self):
        deck = s.deck_runtime()
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        for engine in ('mlx', 'vllm'):
            with self.subTest(engine=engine), patch.dict(s.CATALOG, {MODEL: {}}):
                deck.db.put('profiles', MODEL, {'id': MODEL, 'engine': engine, 'profile': s.PROFILES[MODEL],
                                                'maxImages': 0, 'capabilities': {'tools': True, 'thinking': True}})
                r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 8, 'stream': True,
                                         'messages': [{'role': 'user', 'content': 'Say OK.'}], 'thinking': {'type': 'disabled'}})
                self.assertEqual(r.status_code, 200, r.text)
                sent = self.sent[-1]
                target = sent if engine == 'mlx' else sent['chat_template_kwargs']
                self.assertIs(target['enable_thinking'], False)

    async def test_a_non_streaming_turn_returns_a_message(self):
        def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': MODEL, 'name': 'DeepSeek', 'status': {'value': 'loaded'}}]})
            if req.url.path == '/v1/chat/completions':
                self.sent.append(json.loads(req.content))
                return httpx.Response(200, json={'id': 'chatcmpl-1', 'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'Hello.'}}],
                                                 'usage': {'prompt_tokens': 4, 'completion_tokens': 2, 'total_tokens': 6}})
            return httpx.Response(200, json={'ok': True})
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(r.status_code, 200, r.text)
        message = r.json()
        self.assertEqual((message['type'], message['content'][0]['text'], message['stop_reason']), ('message', 'Hello.', 'end_turn'))
        self.assertNotIn('stream', self.sent[0])

    async def test_claude_code_system_messages_reach_the_model_as_one_system_prompt(self):
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        r = await self.lan.post('/v1/messages?beta=true', json={
            'model': MODEL, 'max_tokens': 1024, 'stream': True, 'system': [{'type': 'text', 'text': 'You are Claude Code.'}],
            'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': 'Reply with ok'}]},
                         {'role': 'system', 'content': [{'type': 'text', 'text': 'SessionStart hook success.'}]}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([name for name, _ in events(r.content)][-1], 'message_stop')
        self.assertEqual([m['role'] for m in self.sent[0]['messages']], ['system', 'user', 'user'])

    async def non_streaming(self, status, answer):
        """One non-streaming Messages turn against an upstream that answers status and answer, and its trace."""
        def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': MODEL, 'name': 'DeepSeek', 'status': {'value': 'loaded'}}]})
            if req.url.path == '/v1/chat/completions':
                return httpx.Response(status, json=answer)
            return httpx.Response(200, json={'ok': True})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]})
        traces = list(s.deck_runtime().traces.values())
        self.assertEqual(len(traces), 1)
        return r, traces[0].data

    async def test_a_non_streaming_turn_finishes_its_trace_and_frees_its_lane(self):
        r, trace = await self.non_streaming(200, {'id': 'chatcmpl-1', 'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'Hello.'}}],
                                                  'usage': {'prompt_tokens': 4, 'completion_tokens': 2, 'total_tokens': 6}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((trace['status'], trace['client'], trace['promptTokens'], trace['completionTokens'], trace['finishReason']),
                         ('completed', 'claude-code', 4, 2, 'stop'))
        self.assertIsNotNone(trace['completedAt'])
        self.assertFalse(s.RT.requests)
        self.assertEqual([(lane['id'], lane['activeRequests']) for lane in s.lane_state()], [('head', 0)])

    async def test_a_rejected_non_streaming_turn_also_frees_its_lane(self):
        r, trace = await self.non_streaming(500, {'error': 'private runtime stack'})
        self.assertEqual((r.status_code, r.json()['error']['type']), (500, 'api_error'))
        self.assertNotIn('private runtime stack', r.text)
        self.assertEqual(trace['status'], 'failed')
        self.assertFalse(s.RT.requests)
        self.assertEqual([(lane['id'], lane['activeRequests']) for lane in s.lane_state()], [('head', 0)])

    async def test_a_refused_turn_says_why_in_one_line_without_paths(self):
        # NInfer's answer when a request names an effort its Qwen template does not take.
        refusal = {'error': {'code': 'invalid_prompt', 'type': 'invalid_request_error', 'param': 'messages', 'message':
                             'artifact:chat_template.jinja: \n------------\nWhile executing CallExpression at line 55 in '
                             '/home/owner/models/qwen.ninfer:\n...raise_exception(...)\n'
                             'Error: Jinja Exception: Unexpected reasoning effort high. Supported types are xhigh (default), medium, and low.'}}
        r, trace = await self.non_streaming(400, refusal)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['error']['message'], 'The model rejected the request: Unexpected reasoning effort high. '
                                                       'Supported types are xhigh (default), medium, and low.')
        self.assertNotIn('/home/owner', r.text)
        self.assertEqual(trace['status'], 'failed')
        self.assertEqual(s.rejection(400, b'{"error":{"message":"Bad file C:\\\\Users\\\\owner\\\\m.gguf or /srv/x/y"}}'),
                         'The model rejected the request: Bad file [path] or [path]')
        self.assertEqual(s.rejection(400, b'not json'), s.REJECTED)
        for body in ({'object': 'error', 'message': 'Too many tokens.', 'code': 400}, {'detail': 'Too many tokens.'}):  # SGLang's and FastAPI's.
            self.assertEqual(s.rejection(400, json.dumps(body).encode()), 'The model rejected the request: Too many tokens.')
        for body in ([], {}, {'error': None}, {'error': 'Words of its own.'}, {'error': {'code': 400}}, {'detail': [{'msg': 'x'}]}):
            self.assertEqual(s.rejection(400, json.dumps(body).encode()), s.REJECTED)

    async def test_a_prompt_that_is_too_long_is_said_in_words_claude_code_compacts_for(self):
        """It does not know oMLX's words for it, and after those every turn of the conversation failed."""
        words, sent = 'Prompt too long: 140000 tokens exceeds max context window of 131072 tokens', []

        def upstream(req):
            if req.url.path != '/v1/chat/completions':
                return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
            sent.append(json.loads(req.content))
            return httpx.Response(400, json={'object': 'error', 'message': words, 'code': 400})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        for stream in (True, False):
            r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 100, 'stream': stream, 'messages': [{'role': 'user', 'content': 'hi'}]})
            error = events(r.content)[-1][1]['error'] if stream else r.json()['error']
            with self.subTest(stream=stream):
                self.assertEqual(error['message'], 'Prompt is too long. The model rejected the request: ' + words)
        self.assertEqual(len(sent), 2)  # Its limit was not what did not fit.

    async def test_a_limit_that_does_not_fit_beside_the_prompt_is_left_out_of_a_whole_reply_too(self):
        sent = []

        def upstream(req):
            if req.url.path != '/v1/chat/completions':
                return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
            sent.append(json.loads(req.content))
            if 'max_tokens' in sent[-1]:
                return httpx.Response(400, json={'error': {'message': "This model's maximum context length is 60000 tokens. However, you requested 32000 output "
                                                                      'tokens and your prompt contains 47484 input tokens.', 'code': 400}})
            return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 32000, 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual((r.status_code, r.json()['content']), (200, [{'type': 'text', 'text': 'ok'}]))
        self.assertEqual([row.get('max_tokens') for row in sent], [32000, None])

    async def test_a_refused_stream_ends_with_the_reason_and_a_5xx_stays_generic(self):
        for status, message, expected in ((400, 'Unexpected reasoning effort high. Supported types are low.',
                                           'The model rejected the request: Unexpected reasoning effort high. Supported types are low.'),
                                          (500, 'private runtime stack', s.REJECTED)):
            def upstream(req, status=status, message=message):
                if req.url.path.endswith('/v1/models'):
                    return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
                if req.url.path == '/v1/chat/completions':
                    return httpx.Response(status, json={'error': {'message': message}})
                return httpx.Response(200, json={'ok': True})
            await s.RT.http.aclose()
            s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 100, 'stream': True,
                                                          'messages': [{'role': 'user', 'content': 'hi'}]})
            last = events(r.content)[-1]
            with self.subTest(status=status):
                self.assertEqual((last[0], last[1]['error']['message']), ('error', expected))
                # Claude Code sends the request again after the second type.
                self.assertEqual(last[1]['error']['type'], {400: 'invalid_request_error', 500: 'api_error'}[status])
                self.assertNotIn('private runtime stack', r.text)

    async def test_every_messages_turn_passes_residency_before_the_model_like_other_requests(self):
        order = []
        reply = {'id': 'chatcmpl-1', 'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'Hello.'}}],
                 'usage': {'prompt_tokens': 4, 'completion_tokens': 2, 'total_tokens': 6}}

        def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': MODEL, 'name': 'DeepSeek', 'status': {'value': 'loaded'}}]})
            if req.url.path == '/v1/chat/completions':
                order.append('model')
                if json.loads(req.content).get('stream'):
                    return httpx.Response(200, stream=Chunks(sse({'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')),
                                          headers={'content-type': 'text/event-stream'})
                return httpx.Response(200, json=reply)
            return httpx.Response(200, json={'ok': True})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        deck, calls = s.deck_runtime(), []

        async def resident(model, deadline, ident):
            calls.append((model, deadline, ident, ident in s.RT.requests))
            order.append('residency')
        turn = {'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]}
        with patch.dict(s.SETTINGS, {'residentModels': True}), patch.object(deck, 'ensure_resident', side_effect=resident):
            for stream in (False, True):
                r = await self.lan.post('/v1/messages', json={**turn, 'stream': stream})
                self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(order, ['residency', 'model', 'residency', 'model'])
        traces = sorted(deck.traces.values(), key=lambda t: t.data['startedAt'])
        self.assertEqual([(model, ident) for model, _, ident, _ in calls], [(MODEL, t.data['id']) for t in traces])
        self.assertTrue(all(held and deadline > time.time() for _, deadline, _, held in calls))  # Inside the request's own admission.
        self.assertEqual([t.data['status'] for t in traces], ['completed', 'completed'])
        self.assertFalse(s.RT.requests)
        with patch.object(deck, 'ensure_resident', AsyncMock()) as off:
            self.assertEqual((await self.lan.post('/v1/messages', json=turn)).status_code, 200)
        off.assert_not_awaited()  # Without resident models the runtime loads on its own, as before.

    async def test_a_residency_refusal_ends_a_non_streaming_turn_and_frees_its_lane(self):
        deck = s.deck_runtime()
        refusal = AsyncMock(side_effect=Conflict('Model residency requires the machine to itself.'))
        with patch.dict(s.SETTINGS, {'residentModels': True}), patch.object(deck, 'ensure_resident', refusal):
            r = await self.lan.post('/v1/messages', json={'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]})
        # A busy machine is a refusal Claude Code tries again, not a fault in its request.
        self.assertEqual((r.status_code, r.json()['error']['type'], r.json()['error']['message']),
                         (409, 'resource_locked', 'Model residency requires the machine to itself.'))
        refusal.assert_awaited_once()
        self.assertFalse(self.sent)  # Nothing reached the model.
        self.assertEqual([t.data['status'] for t in deck.traces.values()], ['failed'])
        self.assertFalse(s.RT.requests)
        self.assertEqual([(lane['id'], lane['activeRequests']) for lane in s.lane_state()], [('head', 0)])

    async def test_token_counting_uses_the_upstream_tokenizer(self):
        r = await self.lan.post('/v1/messages/count_tokens', json={'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {'input_tokens': 14})

    async def test_token_counting_takes_a_request_as_claude_code_sends_it(self):
        def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'loaded'}}]})
            return httpx.Response(404, text='404 page not found')  # What llama-swap says to /tokenize.
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        s.deck_runtime().db.put('profiles', MODEL, {'id': MODEL, 'engine': 'vllm', 'profile': s.PROFILES[MODEL], 'vision': True, 'capabilities': {'tools': True}})

        async def count(**request):
            r = await self.lan.post('/v1/messages/count_tokens?beta=true', json={'model': MODEL, **request})
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()['input_tokens']
        hello = [{'role': 'user', 'content': 'hi'}]
        alone = await count(messages=hello)  # Without max_tokens, which Anthropic's count does not have.
        self.assertLess(alone, 30)
        tools = [{'name': f'tool_{n}', 'description': 'Reads a file and returns its lines. ' * 20, 'input_schema': {'type': 'object'}} for n in range(10)]
        self.assertGreater(await count(messages=hello, tools=tools), 1700)
        self.assertGreater(await count(messages=hello, system='Be brief. ' * 400), alone + 900)
        picture = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'A' * 400_000}}
        self.assertTrue(500 < await count(messages=[{'role': 'user', 'content': [picture]}]) < 5000)
        shot = {'type': 'tool_result', 'tool_use_id': '1', 'content': [picture]}
        self.assertTrue(1000 < await count(messages=[{'role': 'user', 'content': [shot, picture]}]) < 10000)

    async def test_an_unknown_model_is_an_anthropic_error(self):
        r = await self.lan.post('/v1/messages', json={'model': 'nope', 'max_tokens': 100, 'messages': []})
        self.assertEqual(r.status_code, 400)
        body = r.json()
        self.assertEqual((body['type'], body['error']['type']), ('error', 'invalid_request_error'))
        self.assertFalse(self.sent)
        self.assertEqual([row['status'] for row in s.deck_runtime().db.all('requests', 10)], ['rejected'])  # As on the other two protocols.
