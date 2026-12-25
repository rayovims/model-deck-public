import asyncio
import contextlib
import io
import json
import os
import resource
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

import httpx

import support
from support import s, Conflict, MODEL, SINGLE, API_KEY, Chunks, sse
from model_deck_server.residency import MemoryChoice


class ProgressTests(unittest.TestCase):
    def test_log_fraction_reads_percentages_and_counts_only_when_unambiguous(self):
        self.assertEqual(s.log_fraction('Loading safetensors checkpoint shards:  50% Completed | 5/10', MODEL), 0.5)
        self.assertEqual(s.log_fraction('load_tensors: loaded 384/512 tensors', MODEL), 0.75)
        self.assertEqual(s.log_fraction(f'[{MODEL}] loading tensors 3/4', MODEL), 0.75)
        self.assertIsNone(s.log_fraction('[qwen3-coder-next] loading tensors 3/4', MODEL))
        self.assertIsNone(s.log_fraction('[deepseek-v4-flash] loading tensors 3/4', MODEL))
        self.assertIsNone(s.log_fraction('2026/09/08 12:00:01 load: starting', MODEL))
        self.assertIsNone(s.log_fraction('slot 1/1 ready, n_ctx = 8192', MODEL))
        self.assertIsNone(s.log_fraction('progress 250%', MODEL))
        self.assertIsNone(s.log_fraction('GPU util 100%', MODEL))
        self.assertIsNone(s.log_fraction('unloading weights 100%', MODEL))
        self.assertEqual(s.log_fraction('loading weights 12.5%', MODEL), 0.125)
        self.assertEqual(s.log_fraction('Loading: 10% ... 90%', MODEL), 0.9)


class CutReplyTests(unittest.TestCase):
    """A reply whose stream stops before the model finished is told as an error, never as a finished turn."""
    UNFINISHED = b'data: {"choices":[{"delta":{"content":"Now I will run the tests."},"finish_reason":null}]}\n\n'
    FINISHED = b'data: {"choices":[{"delta":{"content":"Done."},"finish_reason":"stop"}]}\n\n'
    # A runtime that never names a finish reason but ends its stream as the protocol says.
    ENDED = b'data: {"choices":[{"delta":{"content":"Done."}}]}\n\ndata: [DONE]\n\n'

    def test_a_messages_stream_cut_mid_reply_ends_in_an_error(self):
        from model_deck_server import anthropic
        stream = anthropic.Stream(MODEL)
        stream.feed(self.UNFINISHED)
        closing = b''.join(stream.close())
        self.assertIn(b'event: error', closing)
        self.assertIn(b'"type": "api_error"', closing)
        self.assertNotIn(b'end_turn', closing); self.assertNotIn(b'message_stop', closing)
        stream = anthropic.Stream(MODEL)
        stream.feed(self.FINISHED)
        closing = b''.join(stream.close())
        self.assertIn(b'"stop_reason": "end_turn"', closing); self.assertIn(b'event: message_stop', closing)
        stream = anthropic.Stream(MODEL)
        stream.feed(self.ENDED)
        closing = b''.join(stream.close())
        self.assertIn(b'"stop_reason": "end_turn"', closing); self.assertNotIn(b'event: error', closing)

    def test_a_responses_stream_cut_mid_reply_fails(self):
        from model_deck_server import responses
        stream = responses.Stream(MODEL, None)
        stream.feed(self.UNFINISHED)
        closing = b''.join(stream.close())
        self.assertIn(b'event: response.failed', closing)
        self.assertNotIn(b'response.completed', closing)
        stream = responses.Stream(MODEL, None)
        stream.feed(self.FINISHED)
        self.assertIn(b'event: response.completed', b''.join(stream.close()))
        stream = responses.Stream(MODEL, None)
        stream.feed(self.ENDED)
        self.assertIn(b'event: response.completed', b''.join(stream.close()))


class PayloadTests(unittest.TestCase):
    def test_sampling_options_pass_through_only_with_sane_types(self):
        base = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]}
        out = s.validate_payload(base | {'stop': 'END', 'presence_penalty': 0.5, 'frequency_penalty': -0.2, 'repetition_penalty': 1.1, 'top_k': 40, 'min_p': 0.05,
                                         'logit_bias': {'50256': -100}, 'timings_per_token': True, 'n': 3, 'stream': False, 'stream_options': {'include_usage': False}, 'seed': 7})
        self.assertEqual(out['stop'], ['END'])
        self.assertEqual((out['presence_penalty'], out['frequency_penalty'], out['repetition_penalty'], out['top_k'], out['min_p']), (0.5, -0.2, 1.1, 40, 0.05))
        self.assertEqual((out['logit_bias'], out['timings_per_token'], out['seed']), ({'50256': -100}, True, 7))
        self.assertNotIn('n', out); self.assertTrue(out['stream']); self.assertEqual(out['stream_options'], {'include_usage': True})
        self.assertEqual(s.validate_payload(base | {'stop': ['a', 'b']})['stop'], ['a', 'b'])
        plain = s.validate_payload(base | {'top_k': None, 'logit_bias': None, 'timings_per_token': None, 'stop': []})
        self.assertFalse({'top_k', 'stop', 'logit_bias', 'timings_per_token'} & set(plain))
        for bad in ({'stop': ['x'] * 9}, {'stop': [1]}, {'stop': ''}, {'stop': {'a': 1}}, {'presence_penalty': '1'}, {'top_k': True}, {'min_p': float('nan')},
                    {'repetition_penalty': float('inf')}, {'logit_bias': [1]}, {'logit_bias': {'1': 'a'}}, {'timings_per_token': 1}):
            with self.assertRaises(Conflict, msg=bad): s.validate_payload(base | bad)

    def test_structured_fields_are_validated_before_the_backend_compiles_them(self):
        base = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]}
        tool = {'type': 'function', 'function': {'name': 'get_weather', 'description': 'd', 'parameters': {'type': 'object', 'properties': {'city': {'type': 'string'}}}}}
        out = s.validate_payload(base | {'tools': [tool], 'tool_choice': 'auto', 'temperature': 0.7, 'top_p': 0.9, 'seed': 42, 'reasoning_effort': 'high',
                                         'response_format': {'type': 'json_schema', 'json_schema': {'name': 'r', 'schema': {'type': 'object'}, 'strict': True, 'extra': 1}}})
        self.assertEqual(out['tools'], [tool]); self.assertEqual(out['tool_choice'], 'auto')
        self.assertEqual(out['response_format'], {'type': 'json_schema', 'json_schema': {'name': 'r', 'schema': {'type': 'object'}, 'strict': True}})
        self.assertEqual((out['temperature'], out['top_p'], out['seed'], out['reasoning_effort']), (0.7, 0.9, 42, 'high'))
        named = {'type': 'function', 'function': {'name': 'get_weather', 'extra': 'x'}}
        self.assertEqual(s.validate_payload(base | {'tool_choice': named})['tool_choice'], {'type': 'function', 'function': {'name': 'get_weather'}})
        self.assertEqual(s.validate_payload(base | {'response_format': {'type': 'json_object', 'schema': {'type': 'object'}}})['response_format'], {'type': 'json_object', 'schema': {'type': 'object'}})
        self.assertNotIn('tools', s.validate_payload(base | {'tools': []}))
        calls = [{'id': 'call_1', 'type': 'function', 'function': {'name': 'f', 'arguments': '{}'}}]
        both = s.validate_payload(base | {'messages': [{'role': 'assistant', 'content': None, 'tool_calls': calls}, {'role': 'tool', 'content': 'ok', 'tool_call_id': 'call_1'}]})
        self.assertEqual(both['messages'][0]['tool_calls'], calls)
        deep = {'type': 'object'}
        for _ in range(40): deep = {'type': 'object', 'properties': {'a': deep}}
        huge = [{'type': 'function', 'function': {'name': f'f{i}', 'parameters': {'x': 'y' * 2000}}} for i in range(40)]
        for bad in ({'tools': 'x'}, {'tools': [{'type': 'code'}]}, {'tools': [{'type': 'function', 'function': {'name': 'bad name'}}]},
                    {'tools': [{'type': 'function', 'function': {'name': 'f', 'parameters': []}}]}, {'tools': huge},
                    {'tools': [{'type': 'function', 'function': {'name': 'f', 'parameters': deep}}]}, {'tool_choice': 'always'}, {'tool_choice': {'type': 'function'}},
                    {'response_format': 'json'}, {'response_format': {'type': 'xml'}}, {'response_format': {'type': 'json_schema'}},
                    {'response_format': {'type': 'json_schema', 'json_schema': {'schema': deep}}}, {'response_format': {'type': 'json_object', 'schema': []}},
                    {'temperature': 'hot'}, {'temperature': -1}, {'temperature': float('nan')}, {'top_p': 2}, {'seed': 'x'}, {'seed': True}, {'seed': 10**400},
                    {'reasoning_effort': 'x' * 30}, {'reasoning_effort': 1}, {'logit_bias': {'': 1}},
                    {'messages': [{'role': 'assistant', 'content': None, 'tool_calls': 'x'}]},
                    {'messages': [{'role': 'assistant', 'content': None, 'tool_calls': [{'function': {'name': 'f', 'arguments': {}}}]}]},
                    {'messages': [{'role': 'tool', 'content': 'ok', 'tool_call_id': 'x' * 201}]}, {'messages': [{'role': 'user', 'content': 'hi', 'name': 5}]}):
            with self.assertRaises(Conflict, msg=bad): s.validate_payload(base | bad)

    def test_huge_integers_and_out_of_range_values_are_409_not_503(self):
        base = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]}
        for bad in ({'presence_penalty': 10**400}, {'presence_penalty': 5}, {'top_k': 1.5}, {'top_k': -1}, {'min_p': 2}, {'repetition_penalty': -1}, {'logit_bias': {'1': 1000}}):
            with self.assertRaises(Conflict): s.validate_payload(base | bad)
        out = s.validate_payload(base | {'presence_penalty': 1.5, 'top_k': 40, 'min_p': 0.05, 'logit_bias': {'1': -5}})
        self.assertEqual((out['presence_penalty'], out['top_k'], out['min_p'], out['logit_bias']), (1.5, 40, 0.05, {'1': -5}))


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(self.tmp.name)
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.calls = []
        self.chunks = None
        self.completion = None  # A non-streaming chat completion's body.
        self.events = b'data: {"type":"logData","data":"{\\"source\\":\\"upstream\\",\\"data\\":\\"Loading checkpoint shards: 40% Completed | 2/5\\"}"}\n\ndata: {"type":"modelStatus","data":"x"}\n\ndata: not-json\n\n'
        def upstream(req):
            self.calls.append(str(req.url))
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': MODEL, 'status': {'value': 'unloaded'}}, {'id': SINGLE, 'status': {'value': 'unloaded'}}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            if req.url.path == '/api/events': return httpx.Response(200, content=self.events, headers={'content-type': 'text/event-stream'})
            if req.url.path == '/v1/chat/completions' and self.chunks is not None: return httpx.Response(200, stream=Chunks(self.chunks), headers={'content-type': 'text/event-stream'})
            if req.url.path == '/v1/chat/completions' and self.completion is not None: return httpx.Response(200, json=self.completion)
            return httpx.Response(200, json={'ok': True})
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.transport = httpx.ASGITransport(app=s.app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url='http://test:9410', headers={'Authorization': 'Bearer ' + API_KEY})

    async def asyncTearDown(self):
        await s.deck_runtime().close()
        await self.client.aclose(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def test_api_auth_and_listener_cannot_be_forged(self):
        self.assertEqual((await self.client.get('/bridge/model-deck/requests', headers={'Authorization': 'bad'})).status_code, 401)
        self.assertEqual((await self.client.get('/bridge/model-deck/requests')).status_code, 200)
        self.assertEqual((await self.client.get('/v1/models')).status_code, 404)
        self.assertEqual((await self.client.get('/bridge/status')).status_code, 404)
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as lan:
            r = await lan.get('/bridge/model-deck/state', headers={'Authorization': 'Bearer ' + API_KEY, 'X-Forwarded-Port': '9410'})
            self.assertEqual(r.status_code, 404)
            self.assertEqual((await lan.get('/v1/models')).status_code, 200)

    async def lan(self, path, body):
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as c:
            return await c.post(path, json=body)

    async def test_a_messages_reply_with_no_choice_is_an_error(self):
        turn = {'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'Run the tests.'}]}
        self.completion = {'choices': []}
        r = await self.lan('/v1/messages', turn)
        self.assertEqual((r.status_code, r.json()['error']['type']), (502, 'api_error'), r.text)
        self.assertIn('ended before it finished', r.json()['error']['message'])
        # A whole reply whose runtime names no finish reason is a finished turn, as every runtime's complete body is.
        self.completion = {'choices': [{'message': {'role': 'assistant', 'content': 'Done.'}, 'finish_reason': None}],
                           'usage': {'prompt_tokens': 5, 'completion_tokens': 3}}
        r = await self.lan('/v1/messages', turn)
        self.assertEqual((r.status_code, r.json()['stop_reason']), (200, 'end_turn'), r.text)
        self.completion = {'choices': [{'message': {'role': 'assistant', 'content': 'Done.'}, 'finish_reason': 'stop'}]}
        r = await self.lan('/v1/messages', turn)
        self.assertEqual((r.status_code, r.json()['stop_reason'], r.json()['content']), (200, 'end_turn', [{'type': 'text', 'text': 'Done.'}]))
        self.assertFalse(s.RT.requests)

    async def test_closing_after_the_end_marker_does_not_cancel_a_completed_request(self):
        # Many SSE clients return at [DONE] instead of reading the HTTP body through EOF.
        for marker, status in ((b'data: [DONE]\n\n', 'completed'), (b': processing\n\n', 'cancelled')):
            with self.subTest(status=status):
                self.chunks = sse({'choices': [{'delta': {'content': 'OK'}}]},
                                  {'usage': {'prompt_tokens': 1217, 'completion_tokens': 8}},
                                  marker[:8], marker[8:])
                with patch.object(s, 'running', AsyncMock(return_value=[MODEL])):
                    ident, deadline = await s.enter_request(MODEL)
                stream = s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline)
                for part in self.chunks:
                    self.assertEqual(await anext(stream), part)
                await stream.aclose()
                self.assertNotIn(ident, s.RT.requests)
                saved = s.deck_runtime().db.get('requests', ident)
                self.assertEqual(saved['status'], status)
                self.assertEqual((saved['promptTokens'], saved['completionTokens']), (1217, 8))

    async def test_a_stream_cut_mid_reply_is_recorded_as_failed(self):
        for ending, done, status in ((None, False, 'failed'), ('stop', False, 'completed'), (None, True, 'completed')):
            with self.subTest(ending=ending, done=done):
                self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': 'Now I will'}, 'finish_reason': ending}]}, *([b'data: [DONE]\n\n'] if done else []))
                with patch.object(s, 'running', AsyncMock(return_value=[MODEL])): ident, deadline = await s.enter_request(MODEL)
                trace = s.deck_runtime().traces[ident]
                async for _ in s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline): pass
                self.assertEqual(trace.data['status'], status)
                self.assertEqual(s.deck_runtime().db.get('requests', ident)['status'], status)
        self.assertFalse(s.RT.requests)

    async def test_an_exclusive_cold_load_frees_the_head_instead_of_waiting_for_a_release(self):
        free, unloads = {'GiB': 10.0}, []
        def upstream(req):
            if req.url.path == '/api/models/unload':
                unloads.append(str(req.url)); free['GiB'] = free['after']
                return httpx.Response(200)
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            raise AssertionError(str(req.url))
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with patch.object(s, 'available_gib', lambda: free['GiB']), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0), \
             patch.object(s, 'kill_orphaned_backends', lambda: []):
            free['after'] = 200.0
            ident, _ = await s.enter_request(MODEL)  # The idle model ahead of it would otherwise hold the head for its TTL.
            self.assertTrue(s.RT.requests[ident]['cold'])
            self.assertEqual(unloads, [s.LLAMA + '/api/models/unload'])
            await s.finish_request(ident)
            free.update(GiB=10.0, after=10.0)
            with self.assertRaisesRegex(Conflict, 'Not enough memory is free on the DGX Spark pair'): await s.enter_request(MODEL)
        self.assertFalse(s.RT.requests)

    async def test_a_busy_gateway_answers_a_messages_turn_with_a_retryable_conflict(self):
        turn = {'model': MODEL, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'Run the tests.'}]}
        def refused(r): return r.status_code, r.json()['error']['type'], r.json()['error']['message']
        s.DB.set_setting('quarantine', '1')  # Refused before the route, as on every inference path.
        self.assertEqual(refused(await self.lan('/v1/messages', turn))[:2], (409, 'resource_locked'))
        s.DB.set_setting('quarantine', '0'); s.DB.set_setting('quarantine.machines', '{"head": "fixture"}')
        self.assertEqual(refused(await self.lan('/v1/messages', turn)), (409, 'resource_locked', s.recovering('head')))
        s.DB.set_setting('quarantine.machines', '{}')
        plan = {'token': 'fixture', 'model': MODEL, 'name': 'DeepSeek V4 Flash', 'models': [{'id': SINGLE, 'name': 'Qwen 4 35B'}]}
        deck = s.deck_runtime()
        with patch.object(type(deck), 'resident_models', new_callable=PropertyMock, return_value=True), \
             patch.object(deck, 'ensure_resident', AsyncMock(side_effect=MemoryChoice(plan))):
            r = await self.lan('/v1/messages', turn)
        self.assertEqual(refused(r), (409, 'unload_required', s.memory_choice_words(plan)))
        self.assertEqual(r.json()['error']['memoryChoice'], plan)
        self.assertFalse(s.RT.requests)
        # The request's own faults stay client errors.
        self.assertEqual((await self.lan('/v1/messages', turn | {'model': 'no-such-model'})).status_code, 400)
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as c:
            r = await c.post('/v1/messages', content=b'{"model": ', headers={'content-type': 'application/json'})
        self.assertEqual((r.status_code, r.json()['error']['type']), (400, 'invalid_request_error'))

    async def test_a_streamed_refusal_keeps_its_own_words(self):
        words = 'This model is no longer loaded. Choose Load in the model picker before sending a message.'
        deck = s.deck_runtime()
        with patch.object(type(deck), 'resident_models', new_callable=PropertyMock, return_value=True), \
             patch.object(deck, 'ensure_resident', AsyncMock(side_effect=Conflict(words))):
            r = await self.lan('/v1/chat/completions', {'model': SINGLE, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
        frames = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith('data: {')]
        self.assertEqual(frames, [{'error': {'message': words, 'code': 'resource_locked'}}])
        self.assertFalse(s.RT.requests)

    async def test_a_slow_runtime_listing_never_holds_the_admission_lock(self):
        answer = asyncio.Event()
        async def slow_running(ready=False, lane=None):
            await answer.wait()
            return []
        with patch.object(s, 'running', slow_running):
            admission = asyncio.create_task(s.enter_request(MODEL))
            await asyncio.sleep(0.05)
            s.RT.requests['other'] = {'model': SINGLE, 'machine': 'head'}
            await asyncio.wait_for(s.finish_request('other', True), 1)  # Takes the admission lock.
            answer.set()
            ident, _ = await asyncio.wait_for(admission, 3)
        self.assertTrue(s.RT.requests[ident]['cold'])
        await s.finish_request(ident)

    async def test_a_streamed_messages_turn_reports_its_input_tokens(self):
        # A llama.cpp model: the live fields ask other engines for usage on their own.
        def upstream(req):
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': SINGLE, 'status': {'value': 'ready'}}]})
            if req.url.path != '/v1/chat/completions': return httpx.Response(200, json={'ok': True})
            events = [{'choices': [{'index': 0, 'delta': {'content': 'Done.'}, 'finish_reason': 'stop'}]}]
            if (json.loads(req.content).get('stream_options') or {}).get('include_usage'):  # llama.cpp reports usage only when asked.
                events.append({'choices': [], 'usage': {'prompt_tokens': 41000, 'completion_tokens': 2}})
            return httpx.Response(200, stream=Chunks(sse(*events, b'data: [DONE]\n\n')), headers={'content-type': 'text/event-stream'})
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        r = await self.lan('/v1/messages', {'model': SINGLE, 'max_tokens': 100, 'stream': True, 'messages': [{'role': 'user', 'content': 'Run the tests.'}]})
        delta = next(json.loads(line[6:]) for line in r.text.splitlines() if line.startswith('data: ') and '"message_delta"' in line)
        self.assertEqual(delta['usage']['input_tokens'], 41000)

    async def test_a_cold_request_stops_holding_its_lane_once_the_model_answers(self):
        gate = asyncio.Event()
        class Held(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"choices":[{"index":0,"delta":{"content":"Hi"},"finish_reason":null}]}\n\n'
                await gate.wait()
                yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        def upstream(req):
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': []})
            if req.url.path == '/v1/chat/completions': return httpx.Response(200, stream=Held(), headers={'content-type': 'text/event-stream'})
            raise AssertionError(str(req.url))
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        ident, deadline = await s.enter_request(MODEL)
        self.assertEqual([(l['held'], l['operation']) for l in s.lane_state()], [(True, 'load')])
        relay = s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline)
        self.assertIn(b'Hi', await relay.__anext__())
        self.assertFalse(s.RT.requests[ident]['cold'])
        self.assertEqual([(l['held'], l['operation'], l['activeRequests']) for l in s.lane_state()], [(False, None, 1)])
        gate.set()
        async for _ in relay: pass
        self.assertFalse(s.RT.requests)

    async def test_loading_a_model_that_is_already_serving_changes_nothing(self):
        posts = []
        def upstream(req):
            if req.method == 'POST': posts.append(req.url.path)
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': SINGLE, 'status': {'value': 'ready'}}]})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': [{'name': 'llama3:8b'}]})
            return httpx.Response(200, json={'ok': True})
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        operation = await s.deck_runtime().start_control('load', {'model': SINGLE})
        for _ in range(200):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        self.assertEqual(operation['status'], 'completed', operation.get('error'))
        self.assertEqual(posts, [])  # Nothing unloaded anywhere, Ollama's model included.
        self.assertFalse(s.RT.requests)

    def generating(self):
        """An upstream whose chat answer never finishes; started and cancelled report what happened to it."""
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def upstream(req):
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': SINGLE, 'status': {'value': 'ready'}}]})
            if req.url.path == '/v1/chat/completions':
                started.set()
                try: await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            return httpx.Response(200, json={'ok': True})
        return upstream, started, cancelled

    async def asgi(self, path, payload, hangup, send):
        """One LAN request straight through the app, so the test decides when the client goes away."""
        body = json.dumps(payload).encode()
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.4'}, 'http_version': '1.1', 'method': 'POST', 'scheme': 'http',
                 'path': path, 'raw_path': path.encode(), 'query_string': b'', 'root_path': '', 'client': ('192.0.2.50', 50000), 'server': ('test', 9292),
                 'headers': [(b'host', b'test:9292'), (b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())]}
        pending = [{'type': 'http.request', 'body': body, 'more_body': False}]
        async def receive():
            if pending: return pending.pop(0)
            await hangup.wait()
            return {'type': 'http.disconnect'}
        return asyncio.create_task(s.app(scope, receive, send))

    async def test_a_client_that_hangs_up_on_a_whole_answer_stops_its_generation(self):
        upstream, started, cancelled = self.generating()
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        for path, payload in (('/v1/chat/completions', {'model': SINGLE, 'stream': False, 'messages': [{'role': 'user', 'content': 'hi'}]}),
                              ('/v1/messages', {'model': SINGLE, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]})):
            with self.subTest(path=path):
                started.clear(); cancelled.clear()
                hangup = asyncio.Event()
                async def send(message): pass
                call = await self.asgi(path, payload, hangup, send)
                await asyncio.wait_for(started.wait(), 3)
                hangup.set()
                try: await asyncio.wait_for(cancelled.wait(), 3)
                finally:
                    call.cancel()
                    with contextlib.suppress(BaseException): await call
                self.assertFalse(s.RT.requests)

    async def test_a_client_that_stops_reading_its_stream_is_let_go(self):
        closed = asyncio.Event()
        class Endless(httpx.AsyncByteStream):
            async def __aiter__(self):
                while True:
                    await asyncio.sleep(.01)
                    yield b'data: {"choices":[{"index":0,"delta":{"content":"x"},"finish_reason":null}]}\n\n'
            async def aclose(self): closed.set()
        def upstream(req):
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': SINGLE, 'status': {'value': 'ready'}}]})
            if req.url.path == '/v1/chat/completions': return httpx.Response(200, stream=Endless(), headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, json={'ok': True})
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async def send(message):
            if message['type'] == 'http.response.body' and message.get('body'):
                await asyncio.Event().wait()  # The client stopped reading; the socket buffer is full.
        turn = {'model': SINGLE, 'stream': True, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}]}
        for path in ('/v1/chat/completions', '/v1/messages'):
            with self.subTest(path=path):
                closed.clear()
                with patch.object(s, 'WRITE_WAIT', .2, create=True):
                    await asyncio.wait_for(await self.asgi(path, turn, asyncio.Event(), send), 5)
                await asyncio.wait_for(closed.wait(), 3)
                for _ in range(100):
                    if not s.RT.requests: break
                    await asyncio.sleep(.02)
                self.assertFalse(s.RT.requests)

    async def test_a_stopped_ollama_never_fails_a_llama_request(self):
        def upstream(req):
            if req.url.path == '/api/ps': raise httpx.ConnectError('Connection refused')
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': m, 'status': {'value': 'unloaded'}} for m in (SINGLE, MODEL)]})
            if req.url.path == '/v1/chat/completions':
                return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'Done.'}, 'finish_reason': 'stop'}]})
            return httpx.Response(200, json={'ok': True})
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        for model in (SINGLE, MODEL):  # Warm, then a cold load that would clear Ollama first.
            with self.subTest(model=model):
                r = await self.lan('/v1/chat/completions', {'model': model, 'stream': False, 'messages': [{'role': 'user', 'content': 'hi'}]})
                self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(s.RT.requests)

    async def private_chat(self):
        """One private chat (the desktop's ephemeral header) from a LAN client with no token."""
        def upstream(req):
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if req.url.path.endswith('/v1/models'): return httpx.Response(200, json={'data': [{'id': SINGLE, 'status': {'value': 'ready'}}]})
            if req.url.path == '/v1/chat/completions':
                return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'Secret answer.'}, 'finish_reason': 'stop'}],
                                                 'usage': {'prompt_tokens': 12, 'completion_tokens': 3}})
            return httpx.Response(200, json={'ok': True})
        await s.RT.http.aclose(); s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        deck = s.deck_runtime()
        with patch.object(type(deck), 'resident_models', new_callable=PropertyMock, return_value=True), patch.object(deck, 'ensure_resident', AsyncMock()):
            async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as c:
                r = await c.post('/v1/chat/completions', headers={'x-ownlight-chat': 'ephemeral'},
                                 json={'model': SINGLE, 'stream': False, 'messages': [{'role': 'user', 'content': 'Secret question.'}]})
        self.assertEqual(r.status_code, 200, r.text)
        return deck

    async def test_a_private_chat_from_the_lan_is_counted_as_api_traffic(self):
        deck = await self.private_chat()
        with deck.db.connect() as db: rows = [tuple(r) for r in db.execute('SELECT model, client, requests, input FROM usage')]
        self.assertEqual(rows, [(SINGLE, 'api', 1, 12)])

    async def test_keyless_model_control_refuses_another_sites_page(self):
        async def unload(host, origin=None):
            async with httpx.AsyncClient(transport=self.transport, base_url=f'http://{host}') as c:
                return await c.post('/unload', headers={'origin': origin} if origin else {})
        r = await unload('192.0.2.10:9292', 'http://192.0.2.99:8080')  # A page elsewhere on the LAN.
        self.assertEqual((r.status_code, r.json()['error']['code']), (403, 'cross_origin'))
        r = await unload('rebind.example:9292', 'http://rebind.example:9292')  # A DNS name pointed at the gateway.
        self.assertEqual(r.status_code, 403)
        self.assertEqual((await unload('192.0.2.10:9292', 'http://192.0.2.10:9292')).status_code, 200)  # llama-swap's own UI.
        self.assertEqual((await unload('192.0.2.10:9292')).status_code, 200)  # A script.
        self.assertEqual((await unload('spark-1.local:9292', 'http://spark-1.local:9292')).status_code, 200)
        deck = s.deck_runtime()
        with patch.object(type(deck), 'resident_models', new_callable=PropertyMock, return_value=True), \
             patch.object(deck, 'start_control', AsyncMock(return_value={'status': 'running'})) as start:
            async with httpx.AsyncClient(transport=self.transport, base_url='http://192.0.2.10:9292') as c:
                r = await c.post('/api/models/load/' + SINGLE, json={}, headers={'origin': 'http://192.0.2.99:8080'})
        self.assertEqual(r.status_code, 403)
        start.assert_not_awaited()

    async def test_unloading_by_get_is_model_control_too(self):
        """llama-swap unloads every model on GET /unload, which an image tag on any web page can send."""
        async def unload(**headers):
            self.calls.clear()
            async with httpx.AsyncClient(transport=self.transport, base_url='http://192.0.2.10:9292') as c:
                r = await c.get('/unload', headers=headers)
            return r.status_code, any(call.endswith('/unload') for call in self.calls)
        self.assertEqual(await unload(**{'sec-fetch-site': 'cross-site', 'sec-fetch-mode': 'no-cors', 'referer': 'http://pages.example/'}), (403, False))
        self.assertEqual(await unload(origin='http://192.0.2.99:8080'), (403, False))
        self.assertEqual(await unload(), (200, True))  # A script.
        self.assertEqual(await unload(**{'sec-fetch-site': 'same-origin'}), (200, True))  # llama-swap's own UI.
        self.assertEqual(await unload(**{'sec-fetch-site': 'none'}), (200, True))  # Typed into the address bar.
        self.assertEqual(await unload(**{'sec-fetch-site': 'same-site'}), (403, False))  # A page on another port of the head.
        self.calls.clear()
        async with httpx.AsyncClient(transport=self.transport, base_url='http://192.0.2.10:9292') as c:
            r = await c.post('/unload')  # The app and scripts send no Origin and no Sec-Fetch-Site.
        self.assertEqual((r.status_code, any(call.endswith('/unload') for call in self.calls)), (200, True))
        s.RT.requests['running'] = {'model': SINGLE, 'machine': 'head', 'task': None, 'deadline': s.now() + 100, 'cold': False}
        self.assertEqual(await unload(), (409, False))
        s.RT.requests.clear()

    async def test_a_recovering_head_still_shows_its_runtime_page_and_refuses_changes(self):
        s.DB.set_setting('quarantine.machines', json.dumps({'head': 'resident-model-cleanup'}))
        async with httpx.AsyncClient(transport=self.transport, base_url='http://192.0.2.10:9292') as c:
            for path in ('/', '/ui/', '/assets/index.js', '/api/state'):
                self.assertEqual((await c.get(path)).status_code, 200, path)
            for r in (await c.post('/api/models/load/' + SINGLE), await c.get('/unload'), await c.get('/api/models/unload/' + SINGLE)):
                self.assertEqual(r.status_code, 409, r.text)
                self.assertIn('DGX Spark pair is recovering', r.json()['error']['message'])

    async def test_a_private_chat_leaves_a_row_without_its_words(self):
        deck = await self.private_chat()
        rows = deck.db.all('requests', 10)
        self.assertEqual([(r['model'], r['client'], r['status'], r['promptTokens'], r['completionTokens'], r['detailsAvailable']) for r in rows],
                         [(SINGLE, 'api', 'completed', 12, 3, False)])
        self.assertTrue(rows[0]['ephemeral'])
        self.assertFalse(deck.db.all('request_details', 10))
        with deck.db.connect() as db: stored = json.dumps([list(r) for table in ('requests', 'usage') for r in db.execute(f'SELECT * FROM {table}')])
        self.assertNotIn('Secret', stored)

    async def test_an_empty_key_never_authenticates(self):
        with patch.object(s, 'API_KEY', ''):
            self.assertEqual((await self.client.get('/bridge/model-deck/requests', headers={'Authorization': 'Bearer '})).status_code, 401)

    async def test_quarantine_locks_both_gateways_until_recovery_resumes(self):
        await s.quarantine('fixture')
        for port in (9292, 11434):
            async with httpx.AsyncClient(transport=self.transport, base_url=f'http://test:{port}') as c:
                for path in ('/v1/chat/completions', '/api/generate', '/api/models/unload'):
                    r = await c.post(path, json={'model': MODEL}); self.assertEqual(r.status_code, 409, (port, path, r.text))
                self.assertEqual((await c.get('/v1/models')).status_code, 200)
        with self.assertRaises(Conflict): await s.enter_request(MODEL)
        state = (await self.client.get('/bridge/model-deck/state')).json()
        self.assertTrue(state['locked']); self.assertTrue(state['fleetLocked']); self.assertTrue(state['maintenance'])
        s.RT.requests['busy'] = {'model': MODEL, 'machine': 'head'}
        r = await self.client.post('/bridge/model-deck/recovery/resume', json={})
        self.assertEqual(r.status_code, 409); self.assertIn('Recovery waits', r.json()['error']['message'])
        s.RT.requests.clear()
        with patch.object(s, 'unload', AsyncMock(return_value=False)):
            r = await self.client.post('/bridge/model-deck/recovery/resume', json={})
        self.assertEqual(r.status_code, 409); self.assertEqual(s.DB.setting('quarantine'), '1')
        s.DB.set_setting('deck.control-pending', 'x')
        with patch.object(s, 'unload', AsyncMock(return_value=True)) as unload:
            r = await self.client.post('/bridge/model-deck/recovery/resume', json={})
        self.assertEqual(r.status_code, 200, r.text); self.assertEqual(r.json(), {'quarantined': False})
        unload.assert_awaited_once()
        self.assertEqual((s.DB.setting('quarantine'), s.DB.setting('maintenance'), s.DB.setting('deck.control-pending', '')), ('0', '0', ''))
        state = (await self.client.get('/bridge/model-deck/state')).json()
        self.assertFalse(state['locked']); self.assertFalse(state['maintenance'])
        self.assertIn('recovery.resumed', [r['action'] for r in s.DB.query('SELECT action FROM audit')])
        s.DB.set_setting('maintenance', '1')
        with patch.object(s, 'unload', AsyncMock()) as unload:
            self.assertEqual((await self.client.post('/bridge/model-deck/recovery/resume', json={})).json(), {'quarantined': False})
        unload.assert_not_awaited()
        self.assertEqual(s.DB.setting('maintenance'), '0')

    async def test_unload_waits_for_memory_to_settle_and_audits_when_it_does_not(self):
        with patch.object(s, 'available_gib', return_value=10.0), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0), patch.object(s, 'largest_process', return_value='36692 30574512 llama-server'):
            await s.unload()
        row = s.DB.query("SELECT detail FROM audit WHERE action='cleanup.memory-slow' ORDER BY id DESC LIMIT 1")
        self.assertTrue(row and 'llama-server' in row[0]['detail'])
        with patch.object(s, 'available_gib', return_value=200.0):
            self.assertTrue(await s.settle_memory())

    async def test_settle_memory_kills_orphaned_backends_before_giving_up(self):
        readings = iter([10.0, 150.0])
        killed = []
        with patch.object(s, 'available_gib', lambda: next(readings, 150.0)), patch.object(s, 'orphaned_backends', return_value=[36692]), \
                patch.object(s.os, 'kill', lambda pid, sig: killed.append((pid, sig))), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0):
            self.assertTrue(await s.settle_memory())
        self.assertEqual(killed, [(36692, s.signal.SIGKILL)])
        self.assertEqual(s.DB.query("SELECT COUNT(*) n FROM audit WHERE action='cleanup.orphan-killed'")[0]['n'], 1)

    async def test_boot_cleanup_waits_for_the_model_services_before_quarantining(self):
        s.DB.set_setting('booted', '1')
        attempts = []
        async def flaky():
            attempts.append(1)
            if len(attempts) < 3: raise RuntimeError('connection refused')
        with patch.object(s, 'unload', flaky), patch.object(s, 'BOOT_UNLOAD_DELAY', 0.001):
            async with s.lifespan(s.app): pass
        self.assertEqual(len(attempts), 3)
        self.assertEqual(s.DB.setting('quarantine'), '0')
        async def broken(): raise RuntimeError('still down')
        with patch.object(s, 'unload', broken), patch.object(s, 'BOOT_UNLOAD_DELAY', 0.001), patch.object(s, 'BOOT_UNLOAD_ATTEMPTS', 2):
            async with s.lifespan(s.app): pass
        self.assertEqual(s.DB.setting('quarantine'), '1')
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))

    async def test_startup_refuses_a_short_api_key_or_a_missing_data_key(self):
        with patch.object(s, 'API_KEY', 'short'), self.assertRaisesRegex(RuntimeError, 'MODEL_DECK_API_KEY'):
            async with s.lifespan(s.app): pass
        with patch.object(s, 'DATA_KEY', ''), self.assertRaisesRegex(RuntimeError, 'MODEL_DECK_DATA_KEY'):
            async with s.lifespan(s.app): pass

    async def test_unhandled_errors_log_a_traceback_without_the_request_body(self):
        with patch.object(s.deck_runtime(), 'route', side_effect=RuntimeError('fixture failure')):
            with self.assertLogs('model-deck', level='ERROR') as logs:
                r = await self.client.post('/bridge/model-deck/chats?tenant=QUERY-MARKER', json={'model': 'PAYLOAD-MARKER'}, headers={'X-Secret': 'HEADER-MARKER'})
        self.assertEqual(r.status_code, 503); self.assertEqual(r.json()['error']['code'], 'fleet_unavailable')
        text = '\n'.join(logs.output)
        self.assertIn('Traceback', text); self.assertIn('fixture failure', text); self.assertIn('POST /bridge/model-deck/chats', text)
        for marker in ('PAYLOAD-MARKER', 'HEADER-MARKER', 'QUERY-MARKER', API_KEY): self.assertNotIn(marker, text)

    async def test_scheduler_errors_are_logged_and_audited_then_retried(self):
        with patch.object(s, 'sweep', AsyncMock(side_effect=RuntimeError('fixture failure'))):
            with self.assertLogs('model-deck', level='ERROR') as logs:
                task = asyncio.create_task(s.tick()); await asyncio.sleep(0.05); task.cancel()
                with contextlib.suppress(BaseException): await task
        self.assertIn('fixture failure', '\n'.join(logs.output))
        self.assertEqual(s.DB.query("SELECT action FROM audit WHERE action='scheduler.error'"), [{'action': 'scheduler.error'}])

    async def test_sweep_cancels_requests_past_their_deadline(self):
        task = asyncio.create_task(asyncio.Event().wait())
        s.RT.requests['late'] = {'model': MODEL, 'machine': 'head', 'task': task, 'deadline': s.now() - 1}
        s.RT.requests['current'] = {'model': MODEL, 'machine': 'head', 'task': None, 'deadline': s.now() + 60}
        with patch.object(s.deck_runtime(), 'tick', AsyncMock()):
            await s.sweep()
        with contextlib.suppress(asyncio.CancelledError): await task
        self.assertTrue(task.cancelled()); self.assertTrue(s.RT.requests['late']['cancelRequested'])
        self.assertNotIn('cancelRequested', s.RT.requests['current'])

    async def test_ollama_model_introspection_is_read_only(self):
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            self.assertEqual((await c.post('/api/show', json={'name': 'x'})).status_code, 200)
        self.assertTrue(any(call.endswith('/api/show') for call in self.calls))
        self.assertTrue(self.calls[-1].startswith(s.OLLAMA))
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as c:
            self.assertEqual((await c.post('/api/show', json={'name': 'x'})).status_code, 200)
        self.assertEqual(self.calls[-1], s.LLAMA + '/api/show')

    async def test_the_ollama_program_finds_the_server_it_asks_for_before_every_command(self):
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            for method in ('HEAD', 'GET'):
                self.assertEqual((await c.request(method, '/')).status_code, 200, method)
        self.assertEqual(self.calls, [s.OLLAMA + '/'] * 2)
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as c:
            self.assertEqual((await c.head('/')).status_code, 404)  # The other gateway has its own page there.
        self.assertEqual(len(self.calls), 2)

    async def test_an_ollama_model_goes_by_its_name_alone(self):
        """`ollama run qwen3` sends the name as it was typed, and Ollama reads it as qwen3:latest."""
        def upstream(req):
            self.calls.append(str(req.url))
            if req.url.path == '/api/chat': return httpx.Response(200, json={'message': {'content': json.loads(req.content)['model']}, 'done': True})
            return httpx.Response(200, json={'models': [{'name': m, 'model': m} for m in ('qwen3:latest', 'llama3.2:1b', 'localhost:5000/mine:latest')], 'running': []})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            answers = [await c.post('/api/chat', json={'model': m, 'messages': [], 'stream': False})
                       for m in ('qwen3', 'qwen3:latest', 'llama3.2:1b', 'llama3.2', 'localhost:5000/mine')]
        self.assertEqual([r.status_code for r in answers], [200, 200, 200, 409, 200])
        self.assertEqual(answers[0].json()['message']['content'], 'qwen3')
        # A registry's port is no tag. Ollama holds all three, so none of them unloads llama-swap's models.
        self.assertFalse(any(call.endswith('/api/models/unload') for call in self.calls), self.calls)
        rows = [r['model'] for r in s.deck_runtime().db.all('requests') if r['status'] == 'completed']
        self.assertEqual(sorted(rows), ['llama3.2:1b', 'localhost:5000/mine:latest', 'qwen3:latest', 'qwen3:latest'])

    async def test_ollamas_reason_for_a_refusal_is_passed_on(self):
        """Its error is a sentence, not an object as every other runtime's. Its words for a model without tools were left out."""
        def upstream(req):
            if req.url.path == '/api/chat': return httpx.Response(400, json={'error': 'registry.ollama.ai/library/smollm2:360m does not support tools'})
            return httpx.Response(200, json={'models': [{'name': 'smollm2:360m', 'model': 'smollm2:360m'}], 'running': []})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            for stream in (True, False):
                r = await c.post('/api/chat', json={'model': 'smollm2:360m', 'messages': [], 'stream': stream})
                self.assertIn('The model rejected the request: registry.ollama.ai[path]:360m does not support tools', r.text)

    async def test_ollamas_reason_is_passed_on_from_its_openai_routes_too(self):
        """There its error is an object, as every other runtime's."""
        said = 'registry.ollama.ai/library/smollm2:360m does not support tools'

        def upstream(req):
            if req.url.path.startswith('/v1/'): return httpx.Response(400, json={'error': {'message': said, 'type': 'invalid_request_error', 'param': None, 'code': None}})
            return httpx.Response(200, json={'models': [{'name': 'smollm2:360m', 'model': 'smollm2:360m'}], 'running': []})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        asks = {'/v1/messages': {'max_tokens': 9, 'messages': [{'role': 'user', 'content': 'hi'}]}, '/v1/chat/completions': {'messages': []}, '/v1/completions': {'prompt': 'hi'}}
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            for path, ask in asks.items():
                for stream in (True, False):
                    with self.subTest(path, stream=stream):
                        r = await c.post(path, json={'model': 'smollm2:360m', **ask, 'stream': stream})
                        self.assertIn('The model rejected the request: registry.ollama.ai[path]:360m does not support tools', r.text)

    async def test_every_line_of_ollamas_stream_can_be_read(self):
        """The ollama program and its Python library read each line as JSON. A blank one ended the reply with an empty error, so
        a model that took over 10 seconds to load or to read its prompt never answered."""
        lines = b'{"message":{"role":"assistant","content":"Hello"},"done":false}\n{"message":{"content":""},"done":true}\n'

        def upstream(req):
            if req.url.path == '/api/chat': return httpx.Response(200, stream=support.Chunks([lines[:50], lines[50:]]))
            return httpx.Response(200, json={'models': [{'name': 'qwen3:32b', 'model': 'qwen3:32b'}], 'running': []})
        await s.RT.http.aclose()
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            with patch.object(s, 'KEEPALIVE_SECONDS', .001):
                r = await c.post('/api/chat', json={'model': 'qwen3:32b', 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual([json.loads(line)['message']['content'] for line in r.text.splitlines()], ['Hello', ''])
        self.assertIn(' ', r.text[:1])  # The keep-alive went out.

    async def test_without_ollama_its_listener_port_is_just_the_gateway(self):
        support.configure(self.tmp.name, head={'ollamaUrl': None})
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:11434') as c:
            self.assertEqual((await c.post('/api/show', json={'name': 'x'})).status_code, 200)
        self.assertEqual(self.calls, [s.LLAMA + '/api/show'])
        await s.clear_other_domain('llama')
        self.assertFalse(any('/api/ps' in call for call in self.calls))

    async def test_event_relays_use_their_own_pool_and_stop_at_the_cap(self):
        relayed = []
        def swap(req):
            relayed.append(str(req.url))
            return httpx.Response(200, content=self.events, headers={'content-type': 'text/event-stream'})
        s.RT.relay_http = httpx.AsyncClient(transport=httpx.MockTransport(swap))
        self.addAsyncCleanup(s.RT.relay_http.aclose)
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as lan:
            r = await lan.get('/api/events')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(relayed, [s.LLAMA + '/api/events'])
            self.assertFalse(any(call.endswith('/api/events') for call in self.calls), 'Relays never take inference connections')
            s.RT.relays.update(object() for _ in range(s.RELAYS))
            r = await lan.get('/api/events')
            self.assertEqual(r.status_code, 503)
            self.assertIn('Close another llama-swap tab', r.json()['error']['message'])
            self.assertEqual(len(relayed), 1)
        s.RT.relays.clear()

    async def test_a_slow_body_on_the_swap_passthrough_never_holds_up_admission(self):
        held = asyncio.Event()
        async def slow_body():
            yield b'{'
            await held.wait()
            yield b'}'
        async with httpx.AsyncClient(transport=self.transport, base_url='http://test:9292') as lan:
            slow = asyncio.create_task(lan.post('/api/models/unload', content=slow_body()))
            await asyncio.sleep(0.2)
            chat = lan.post('/v1/chat/completions', json={'model': MODEL, 'stream': False, 'messages': [{'role': 'user', 'content': 'hi'}]})
            try:
                r = await asyncio.wait_for(chat, 2)
            finally:
                held.set()
                await slow
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(s.LLAMA + '/v1/chat/completions', self.calls)

    def head_holding(self, llama_ready, ollama_loaded):
        """The head's llama-swap serving llama_ready and its Ollama holding ollama_loaded."""
        def upstream(req):
            self.calls.append(str(req.url))
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': m, 'state': 'ready'} for m in llama_ready]})
            if req.url.path == '/api/ps': return httpx.Response(200, json={'models': [{'name': m, 'model': m} for m in ollama_loaded]})
            return httpx.Response(200, json={'ok': True})
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def admitted(self, model, domain):
        ident, _ = await s.enter_request(model, domain=domain)
        await s.finish_request(ident)

    async def test_a_warm_ollama_request_leaves_llama_swap_loaded(self):
        self.head_holding([MODEL], ['qwen3:32b'])
        await self.admitted('qwen3:32b', 'ollama')
        self.assertFalse(any(call.endswith('/api/models/unload') for call in self.calls), self.calls)
        self.head_holding([MODEL], ['qwen3:latest'])
        await self.admitted('qwen3', 'ollama')
        self.assertFalse(any(call.endswith('/api/models/unload') for call in self.calls), self.calls)

    async def test_a_cold_ollama_request_still_frees_llama_swap_memory(self):
        self.head_holding([MODEL], [])
        await self.admitted('qwen3:32b', 'ollama')
        self.assertIn(s.LLAMA + '/api/models/unload', self.calls)

    async def test_a_warm_llama_request_leaves_ollama_loaded(self):
        self.head_holding([MODEL], ['qwen3:32b'])
        await self.admitted(MODEL, 'llama')
        self.assertFalse(any(call.endswith('/api/generate') for call in self.calls), self.calls)

    async def test_a_cold_llama_load_still_frees_ollama_memory(self):
        self.head_holding([], ['qwen3:32b'])
        await self.admitted(MODEL, 'llama')
        self.assertIn(s.OLLAMA + '/api/generate', self.calls)

    async def test_typical_load_seconds_prefers_measurements_then_profiles_and_never_makes_one_up(self):
        self.assertEqual(s.typical_load_seconds(MODEL), 324)
        self.assertIsNone(s.typical_load_seconds('unknown-model'))
        for seconds in (200, 210, 220): s.DB.record_load(MODEL, seconds)
        self.assertEqual(s.typical_load_seconds(MODEL), 210)
        models = (await self.client.get('/bridge/model-deck/state')).json()['models']
        self.assertEqual({m['id']: m['typicalLoadSeconds'] for m in models}, {MODEL: 210, SINGLE: 126})

    async def test_times_an_older_server_took_give_way_to_the_first_true_one(self):
        """Until 2.3.13 a load was timed until its runtime's check passed: DeepSeek counted 5 s 21 times and once the 33 s it needs."""
        def older(*seconds):
            s.DB.execute('DELETE FROM load_times')
            s.DB.load_times.clear()
            for n in seconds: s.DB.execute('INSERT INTO load_times(model,seconds,at) VALUES(?,?,?)', (MODEL, n, 1))
            return s.typical_load_seconds(MODEL)
        self.assertEqual(older(5, 5, 5, 5, 33), 33)
        self.assertEqual(older(462, 455, 470), 470)
        self.assertEqual(older(5, 6, 5, 2), 324)  # 105 GiB in 6 s: no disk here reads that fast.
        s.DB.record_load(MODEL, 28)
        self.assertEqual(s.typical_load_seconds(MODEL), 28)
        s.DB.record_load(MODEL, 1, answered=False)
        self.assertEqual(s.typical_load_seconds(MODEL), 28)

    def test_a_database_of_an_older_server_gains_the_mark_and_keeps_its_loads(self):
        path = Path(self.tmp.name) / 'older.sqlite'
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE load_times (id INTEGER PRIMARY KEY AUTOINCREMENT, model TEXT NOT NULL, seconds INTEGER NOT NULL, at INTEGER NOT NULL)')
            db.execute("INSERT INTO load_times(model,seconds,at) VALUES('m',40,7)")
        for _ in range(2):
            store = s.Store(path)
            self.assertEqual(store.typical_load_seconds('m'), 40)
        self.assertEqual(store.load_history()['m'][:2], (7, 7))
        # The server before this one still writes its rows after a step back.
        store.execute('INSERT INTO load_times(model,seconds,at) VALUES(?,?,?)', ('m', 50, 8))
        store.record_load('m', 60)
        self.assertEqual(store.typical_load_seconds('m'), 60)

    async def test_standalone_load_does_not_follow_head_memory(self):
        with patch.object(s, 'swap_base', return_value='standalone'), patch.object(s, 'available_gib') as memory, patch.object(s, 'watch_load_logs', AsyncMock()):
            s.begin_load(MODEL)
            self.assertEqual(s.load_progress()['source'], 'time')
            memory.assert_not_called()
            s.end_load(MODEL, record=False)

    async def test_load_progress_combines_memory_time_and_logs_without_going_backwards(self):
        readings = iter([200.0, 200.0, 200.0, 150.0, 120.0, 200.0])
        with patch.object(s, 'available_gib', lambda: next(readings, 200.0)), patch.object(s, 'watch_load_logs', AsyncMock()):
            self.assertIsNone(s.load_progress())
            load = s.begin_load(MODEL)
            self.assertEqual(load['typical'], 324)
            self.assertEqual(s.load_progress()['fraction'], 0.0)
            load['began'] -= 162
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source'], p['elapsedSeconds']), (0.5, 'time', 162))
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source']), (0.5, 'time'))
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source']), (0.762, 'memory'))
            load['log'] = 1.0
            p = s.load_progress(); self.assertEqual((p['fraction'], p['source']), (0.99, 'log'))
            load['log'] = 0.0; load['began'] -= 100000
            self.assertEqual(s.load_progress()['fraction'], 0.99)
            self.assertEqual((p['model'], p['typicalSeconds']), (MODEL, 324))
            self.assertNotIn('leaseId', p)
            self.assertTrue(s.begin_load(MODEL) is load)
            self.assertGreaterEqual(s.end_load(MODEL), 100000)
        self.assertIsNone(s.load_progress()); self.assertIsNone(s.RT.load)
        self.assertEqual(len(s.DB.query('SELECT id FROM load_times')), 1)
        self.assertIsNone(s.end_load(MODEL))

    async def test_a_load_nobody_has_timed_shows_only_what_is_known(self):
        with patch.dict(s.PROFILES[MODEL], typicalLoadSeconds=None), patch.object(s, 'available_gib', lambda: 200.0), patch.object(s, 'watch_load_logs', AsyncMock()):
            load = s.begin_load(MODEL)
            load['began'] -= 40
            self.assertEqual(s.load_progress(), {'model': MODEL, 'fraction': 0, 'elapsedSeconds': 40, 'typicalSeconds': 0, 'source': 'time'})
            state = (await self.client.get('/bridge/model-deck/state')).json()
            # The iPhone app reads both as numbers and drops the whole state over a null.
            self.assertEqual((state['loading']['fraction'], state['loading']['typicalSeconds']), (0, 0))
            self.assertIsNone({m['id']: m['typicalLoadSeconds'] for m in state['models']}[MODEL])
            load['log'] = .3
            self.assertEqual((s.load_progress()['fraction'], s.load_progress()['source']), (.3, 'log'))
            s.end_load(MODEL, record=False)

    async def test_llama_swap_log_hints_are_optional_and_never_fail_a_load(self):
        load = s.begin_load(MODEL)
        for _ in range(20): await asyncio.sleep(0.005)
        self.assertEqual(load['log'], 0.4)
        self.assertEqual(s.load_progress()['source'], 'log')
        s.end_load(MODEL, record=False)
        self.assertIsNone(s.RT.events_task)
        self.events = b'\x00garbage'
        with patch.object(s.RT.http, 'send', AsyncMock(side_effect=httpx.ConnectError('down'))):
            load = s.begin_load(MODEL)
            for _ in range(10): await asyncio.sleep(0.005)
        self.assertIsNone(load['log']); self.assertIsNotNone(s.load_progress())
        s.end_load(MODEL, record=False)

    async def test_streams_pass_through_unchanged_and_cold_loads_are_measured(self):
        lines = sse({'choices': [{'index': 0, 'delta': {'content': 'Hi'}}]}, {'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 1}}, b'data: [DONE]\n\n')
        raw = b''.join(lines); self.chunks = [raw[:50], raw[50:]]
        ident, deadline = await s.enter_request(MODEL)
        self.assertTrue(s.RT.requests[ident]['cold'])
        out = b''.join([chunk async for chunk in s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline)])
        self.assertEqual(out, raw)
        self.assertEqual(len(s.DB.query('SELECT id FROM load_times')), 1)
        with patch.object(s, 'running', AsyncMock(return_value=[MODEL])): ident, deadline = await s.enter_request(MODEL)
        out = b''.join([chunk async for chunk in s.stream_upstream('/v1/chat/completions', {'model': MODEL}, s.LLAMA, ident, deadline, as_sse=False)])
        self.assertEqual(out, raw)
        self.assertEqual(len(s.DB.query('SELECT id FROM load_times')), 1)
        self.assertFalse(s.RT.requests)

    async def test_requests_get_the_configured_time_limit(self):
        with patch.object(s, 'REQUEST_SECONDS', 90), patch.object(s, 'running', AsyncMock(return_value=[MODEL])):
            ident, deadline = await s.enter_request(MODEL)
        self.assertLessEqual(abs(deadline - (s.now() + 90)), 1)
        await s.finish_request(ident)

    async def test_alerts_are_posted_once_per_kind_with_title_and_priority_and_never_raise(self):
        posts = []
        def sink(req):
            posts.append((str(req.url), req.headers.get('Title'), req.headers.get('Priority'), req.headers.get('Authorization'), req.content))
            return httpx.Response(200, json={'id': 'x'})
        client = httpx.AsyncClient(transport=httpx.MockTransport(sink))
        with patch.dict(s.SETTINGS, {'alertUrl': 'https://ntfy.example/model-deck-test'}), patch.object(s, 'ALERT_TOKEN', 'tk_secret'), patch.object(s.RT, 'http', client):
            await s.quarantine('fixture-1')
            await s.quarantine('fixture-2')
            self.assertIsNotNone(s.alert('boot.recovery-failed', 'The model services did not answer.'))
            with patch.object(s, 'available_gib', return_value=10.0), patch.object(s, 'MEMORY_SETTLE_SECONDS', 0), patch.object(s, 'largest_process', return_value='1 2 llama-server'):
                self.assertFalse(await s.settle_memory())
            await asyncio.sleep(0.05)
            self.assertEqual(len(posts), 3)
            self.assertEqual(posts[0][:4], ('https://ntfy.example/model-deck-test', 'Model Deck', 'high', 'Bearer tk_secret'))
            self.assertTrue(posts[0][4].startswith(b'quarantine: Cleanup failed (fixture-1)'))
            self.assertEqual(posts[1][2], None); self.assertTrue(posts[1][4].startswith(b'boot.recovery-failed: '))
            self.assertTrue(posts[2][4].startswith(b'cleanup.memory-slow: '))
            s.RT.alerted.clear()
            with patch.object(s, 'orphaned_backends', return_value=[4242]), patch.object(s.os, 'kill', lambda pid, sig: None):
                s.kill_orphaned_backends()
            await asyncio.sleep(0.05)
            self.assertTrue(posts[-1][4].startswith(b'cleanup.orphan-killed: '))
            s.RT.alerted.clear()
            with patch.object(client, 'post', AsyncMock(side_effect=httpx.ConnectError('down'))):
                with self.assertLogs('model-deck', level='WARNING') as logs:
                    task = s.alert('quarantine', 'again', 'high'); await task
            self.assertIn('could not be delivered', '\n'.join(logs.output)); self.assertNotIn('ntfy.example', '\n'.join(logs.output))
        await client.aclose()
        self.assertIsNone(s.alert('quarantine', 'silent', 'high'))
        self.assertEqual(len(posts), 4)

    async def test_start_and_stop_send_low_priority_alerts(self):
        posts = []; real = httpx.AsyncClient
        def sink(req):
            if str(req.url) == 'https://ntfy.example/t': posts.append((req.headers.get('Priority'), req.content))
            return httpx.Response(200, json={})
        with patch.dict(s.SETTINGS, {'alertUrl': 'https://ntfy.example/t'}), patch.object(s, 'unload', AsyncMock(return_value=True)), \
                patch.object(s.httpx, 'AsyncClient', lambda **kw: real(transport=httpx.MockTransport(sink))):
            async with s.lifespan(s.app): await asyncio.sleep(0.02)
        self.assertEqual([p[0] for p in posts], ['low', 'low'])
        self.assertTrue(posts[0][1].startswith(b'server.start: ') and posts[1][1].startswith(b'server.stop: '))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))

    async def test_the_stop_alert_holds_a_stop_for_at_most_its_limit(self):
        real = httpx.AsyncClient
        async def sink(req):
            if req.content.startswith(b'server.stop: '): await asyncio.Event().wait()  # ntfy never answers
            return httpx.Response(200, json={})
        with patch.dict(s.SETTINGS, {'alertUrl': 'https://ntfy.example/t'}), patch.object(s, 'STOP_ALERT_SECONDS', 0.2), \
                patch.object(s, 'unload', AsyncMock(return_value=True)), \
                patch.object(s.httpx, 'AsyncClient', lambda **kw: real(transport=httpx.MockTransport(sink))):
            async with s.lifespan(s.app):
                await asyncio.sleep(0.02)
                began = time.monotonic()
        self.assertLess(time.monotonic() - began, 1)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))


def free_ports(count):
    """Local ports nothing listens on right now, for listeners a test starts."""
    sockets = [socket.socket() for _ in range(count)]
    for sock in sockets: sock.bind(('127.0.0.1', 0))
    ports = [sock.getsockname()[1] for sock in sockets]
    for sock in sockets: sock.close()
    return ports


class Endless(httpx.AsyncByteStream):
    """llama-swap's event stream as a browser sees it: one event, then nothing until the stream is closed."""
    def __init__(self): self.closed = asyncio.Event()
    async def __aiter__(self):
        yield b'data: {"type":"modelStatus","data":"{}"}\n\n'
        await self.closed.wait()
    async def aclose(self): self.closed.set()


class StayInMemoryTests(unittest.TestCase):
    def locked(self, limit, platform='linux'):
        """The flags the server locked its memory with, on a host with this limit."""
        flags = []
        with (patch.object(s.sys, 'platform', platform), patch('resource.getrlimit', return_value=(limit, limit)),
              patch('ctypes.CDLL', return_value=SimpleNamespace(mlockall=lambda given: flags.append(given) or 0))):
            s.stay_in_memory()
        return flags

    def test_the_server_locks_its_memory_only_where_that_cannot_refuse_it_more(self):
        self.assertEqual(self.locked(resource.RLIM_INFINITY), [7])  # MCL_CURRENT, MCL_FUTURE and MCL_ONFAULT.
        self.assertEqual(self.locked(8 << 20), [])
        self.assertEqual(self.locked(resource.RLIM_INFINITY, 'darwin'), [])


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    """serve() on real local listeners: a stop closes every listener at once, each finishes the requests it is serving,
    and the application shuts down after the last of them."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        api, gateway, ollama = free_ports(3)
        self.ports = {'api': api, 'gateway': gateway, 'ollama': ollama}
        support.configure(self.tmp.name, api={'host': '127.0.0.1', 'port': api}, gateway={'host': '127.0.0.1', 'port': gateway},
                          ollamaGateway={'host': '127.0.0.1', 'port': ollama}, alertUrl='https://ntfy.example/t')
        self.calls, self.raised, self.streams = [], [], []
        self.health_delay = 0
        real = httpx.AsyncClient
        self.browser = real(timeout=10, trust_env=False)
        self.addAsyncCleanup(self.browser.aclose)
        async def idle(): await asyncio.Event().wait()
        # Cleanups run last in, first out, so a server a test leaves running is stopped before these are undone.
        for p in (patch.object(s, 'RT', s.Runtime()), patch.object(s, 'tick', idle), patch.object(s, 'unload', AsyncMock(return_value=True)),
                  patch.object(s.signal, 'raise_signal', self.raised.append),
                  patch.object(s.httpx, 'AsyncClient', lambda **kw: real(transport=httpx.MockTransport(self.upstream)))):
            p.start()
            self.addCleanup(p.stop)

    async def upstream(self, req):
        """llama-swap and ntfy behind the server, recording what reached them and when."""
        self.calls.append((req.url.path, req.content[:12], time.monotonic()))
        if req.url.path == '/health':
            await asyncio.sleep(self.health_delay)
            self.calls.append(('/health answered', b'', time.monotonic()))
            return httpx.Response(200, json={'status': 'ok'})
        if req.url.path == '/api/events':
            self.streams.append(Endless())
            return httpx.Response(200, stream=self.streams[-1], headers={'content-type': 'text/event-stream'})
        return httpx.Response(200, json={'running': [], 'data': [], 'models': []})

    async def serving(self):
        """serve() running, with every listener accepting connections."""
        server = asyncio.create_task(s.serve())
        self.addAsyncCleanup(self.finish, server)
        deadline = time.monotonic() + 5
        for port in self.ports.values():
            while True:
                try:
                    reader, writer = await asyncio.open_connection('127.0.0.1', port)
                    writer.close(); await writer.wait_closed()
                    break
                except OSError:
                    self.assertLess(time.monotonic(), deadline, f'nothing listens on {port}')
                    await asyncio.sleep(0.02)
        return server

    async def finish(self, server):
        if not server.done():
            server.cancel()
            with contextlib.suppress(BaseException): await server

    async def refused(self, port):
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
        except OSError:
            return True
        writer.close()
        with contextlib.suppress(OSError): await writer.wait_closed()
        return False

    def stop(self):
        """What systemd sends to stop the service."""
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    async def test_an_idle_stop_takes_a_fraction_of_a_second(self):
        server = await self.serving()
        began = time.monotonic()
        self.stop()
        await asyncio.wait_for(server, 2)
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(self.raised, [signal.SIGTERM])  # then the process ends as SIGTERM asks
        self.assertTrue(s.RT.http.is_closed)

    async def test_a_stop_closes_every_listener_at_once_and_lets_their_requests_finish(self):
        server = await self.serving()
        self.health_delay = 0.8
        slow = asyncio.create_task(self.browser.get(f'http://127.0.0.1:{self.ports["gateway"]}/health'))
        while not any(path == '/health' for path, _, _ in self.calls): await asyncio.sleep(0.01)
        began = time.monotonic()
        self.stop()
        closing = {name: None for name in self.ports}
        while not all(closing.values()):
            for name, port in self.ports.items():
                if closing[name] is None and await self.refused(port): closing[name] = time.monotonic() - began
            self.assertLess(time.monotonic() - began, 0.6, f'listeners still open: {closing}')
            await asyncio.sleep(0.01)
        self.assertFalse(slow.done())  # the owner API closed while the gateway's request was still running
        self.assertEqual((await slow).status_code, 200)
        await asyncio.wait_for(server, 2)
        answered = next(t for path, _, t in self.calls if path == '/health answered')
        stopped = next(t for path, body, t in self.calls if body.startswith(b'server.stop'))
        self.assertGreater(stopped, answered)  # the application shut down after the last request
        self.assertEqual(self.raised, [signal.SIGTERM])

    async def test_a_stop_ends_the_llama_swap_event_streams_it_relays(self):
        server = await self.serving()
        received = []
        async def browser():
            async with self.browser.stream('GET', f'http://127.0.0.1:{self.ports["gateway"]}/api/events') as reply:
                async for chunk in reply.aiter_bytes(): received.append(chunk)
        stream = asyncio.create_task(browser())
        while not received: await asyncio.sleep(0.01)
        began = time.monotonic()
        self.stop()
        await asyncio.wait_for(stream, 2)
        await asyncio.wait_for(server, 2)
        self.assertLess(time.monotonic() - began, 1)
        self.assertTrue(self.streams[0].closed.is_set())
        self.assertFalse(s.RT.relays)


GRANDCHILD = '''
import subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
print(child.pid, flush=True)
sys.stdin.read()
print('running' if child.poll() is None else 'ended', flush=True)
child.terminate()
child.wait()
'''


@unittest.skipIf(os.name == 'nt', 'POSIX signals')
class ProcessGuardTests(unittest.TestCase):
    """Board #132: the run never signals a process it did not start (tests/support.py), even when a test lets the
    server's orphan cleanup act on a process table that names one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        support.configure(self.tmp.name)

    def test_the_run_only_signals_processes_it_started(self):
        parent = subprocess.Popen([sys.executable, '-c', GRANDCHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end, parent)
        foreign = int(parent.stdout.readline())  # a real process this run did not start: its parent did
        refused, printed = len(support.REFUSED), io.StringIO()
        self.assertTrue(support.started_here(parent.pid))
        for pid in (foreign, 0, -1, os.getpid()): self.assertFalse(support.started_here(pid), pid)
        with contextlib.redirect_stderr(printed):
            for attempt in (lambda: os.kill(foreign, signal.SIGKILL), lambda: os.killpg(foreign, signal.SIGKILL),
                            lambda: subprocess.run(['kill', '-9', str(foreign)]), lambda: subprocess.run(f'true; kill -9 {foreign}', shell=True),
                            lambda: subprocess.run(['/bin/sh', '-c', f'kill -9 {foreign}'])):
                with self.assertRaises(PermissionError): attempt()
            # The server's orphan cleanup, given a process table that names it as an orphaned llama-server.
            with patch.object(s, 'orphaned_backends', return_value=[foreign]):
                self.assertEqual(s.kill_orphaned_backends(), [foreign])
        os.kill(foreign, 0)  # asking whether it exists signals nothing
        self.assertEqual(len(support.REFUSED), refused + 6)
        self.assertEqual(printed.getvalue().count('The test run refused'), 6)
        parent.stdin.close()
        self.assertEqual(parent.stdout.readline().strip(), 'running')

    def test_a_process_the_run_started_can_be_signalled_until_it_is_reaped(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(self.end, child)
        os.kill(child.pid, signal.SIGTERM)
        self.assertEqual(child.wait(10), -signal.SIGTERM)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(PermissionError):
            os.kill(child.pid, signal.SIGTERM)  # reaped: the number may name someone else's process now
        async def spawned():
            proc = await asyncio.create_subprocess_exec(sys.executable, '-c', 'import time; time.sleep(60)')
            proc.kill()
            return await asyncio.wait_for(proc.wait(), 10)
        self.assertEqual(asyncio.run(spawned()), -signal.SIGKILL)

    def end(self, process):
        if process.stdin and not process.stdin.closed: process.stdin.close()
        try: process.wait(10)
        except subprocess.TimeoutExpired: process.kill(); process.wait()
        if process.stdout: process.stdout.close()

    def test_orphaned_backends_are_server_binaries_left_to_init_or_systemd(self):
        table = ('    PID    PPID COMMAND\n      1       0 systemd\n    900       1 systemd\n   1200     900 llama-swap\n'
                 '   1300    1200 llama-server\n   1400       1 llama-server\n   1500     900 ds4-server\n   1600       1 python3\n'
                 '   1700    1600 llama-server\n')
        with patch.object(s.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout=table, stderr='')) as ps, \
                patch.object(s, 'started_by_llama_swap', lambda pid: True):
            self.assertEqual(sorted(support.REAL['orphaned_backends']()), [1400, 1500])
        self.assertEqual(ps.call_args.args[0], ['ps', '-eo', 'pid,ppid,comm'])
        self.assertEqual(s.orphaned_backends(), [])  # every other test sees no process table at all


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_defaults_fill_the_server_and_the_head_runtime(self):
        loaded = support.configure(self.tmp.name)
        settings, head = loaded.settings, loaded.fleet.head
        self.assertEqual((settings['api'], settings['gateway']), ({'host': '127.0.0.1', 'port': 9410}, {'host': '0.0.0.0', 'port': 9292}))
        self.assertEqual(settings['limits']['loadTimeoutSeconds'], 1200)
        self.assertIsNone(settings['tuningReview']); self.assertIsNone(settings['orchestratorUrl'])
        self.assertEqual(head['swapUrl'], 'http://127.0.0.1:9293')
        self.assertEqual(head['llamaSwap']['unit'], 'llama-swap.service')
        self.assertEqual(head['memory']['budgetGiB'], 112)
        self.assertTrue(head['llamaServer'].endswith('/home/llama.cpp/build/bin/llama-server'))
        self.assertEqual(loaded.fleet.by_id['worker'], {**support.PARTNER, 'folder': 'model-deck'})
        self.assertEqual(loaded.profiles[SINGLE]['context'], 131072)
        self.assertNotIn('tools', loaded.profiles[SINGLE])
        self.assertTrue(loaded.catalog[SINGLE]['tools'])

    def test_invalid_settings_name_the_field(self):
        for server, pattern in (({'api': {'host': '127.0.0.1', 'port': 9292}}, 'different ports'), ({'stateDir': 'relative'}, 'stateDir'),
                                ({'publicApiBase': 'ftp://x'}, 'publicApiBase'), ({'limits': {'loadSeconds': 1}}, 'limits'),
                                ({'tuningReview': {'claudeBinary': 'claude'}}, 'tuningReview'), ({'unknown': 1}, 'unknown')):
            with self.subTest(server=server), self.assertRaisesRegex(support.config.ConfigError, pattern):
                support.configure(self.tmp.name, **server)
        for head, pattern in (({'ssh': 'owner@192.0.2.1'}, 'server runs on the head'), ({'llamaSwap': {'unit': 'bad unit'}}, 'unit'),
                              ({'memory': {'budgetGiB': -1}}, 'positive'), ({'vllmImage': 'image; rm -rf /'}, 'vllmImage')):
            with self.subTest(head=head), self.assertRaisesRegex(support.config.ConfigError, pattern):
                support.configure(self.tmp.name, head=head)
        with self.assertRaisesRegex(support.config.ConfigError, 'only set on the head'):
            support.configure(self.tmp.name, machines=[support.HEAD, {**support.PARTNER, 'vllmImage': 'x'}])

    def test_catalog_entries_are_validated(self):
        good = support.CATALOG['models'][SINGLE]
        for entry, pattern in (({**good, 'engine': 'magic'}, 'engine'), ({**good, 'profile': {**good['profile'], 'nodes': 0}}, 'nodes'),
                               ({**good, 'surprise': True}, 'profile and optionally'), ({**good, 'storage': {'paths': ['/abs'], 'launcherSha256': 'a' * 64}}, 'storage'),
                               ({'profile': {**good['profile'], 'sourceModel': 'missing'}}, 'sourceModel')):
            with self.subTest(entry=entry), self.assertRaisesRegex(support.config.ConfigError, pattern):
                support.configure(self.tmp.name, catalog={'models': {SINGLE: entry}})

    def test_a_ninfer_artifact_lists_only_efforts_its_template_takes(self):
        digest, entry = next(iter(support.CATALOG['ninferArtifacts'].items()))
        wrong = {**entry, 'effortLevels': ['low', 'medium', 'high', 'xhigh']}
        with self.assertRaisesRegex(support.config.ConfigError, r'lists high, which NInfer.s templates refuse; use only low, medium, xhigh'):
            support.configure(self.tmp.name, catalog={'models': {}, 'ninferArtifacts': {digest: wrong}})
        support.configure(self.tmp.name, catalog={'models': {}, 'ninferArtifacts': {digest: entry}})

    def test_shipped_examples_load(self):
        folder = Path(support.ROOT)
        shutil.copy(folder / 'config.example.json', Path(self.tmp.name) / 'config.json')
        (Path(self.tmp.name) / 'catalog.json').write_text('{"models": {}, "recipes": {}, "ninferArtifacts": {}}')
        one = support.config.load(Path(self.tmp.name) / 'config.json', Path('/home/owner'))
        self.assertEqual([m['id'] for m in one.fleet.machines], ['head'])
        loaded = support.config.load(folder / 'config.fleet.example.json', Path('/home/owner'))
        self.assertEqual(loaded.settings['catalog'], str(folder / 'catalog.example.json'))
        self.assertTrue(loaded.profiles)
        self.assertEqual(loaded.fleet.head['llamaSwap']['profilesDir'], '/home/owner/model-deck/profiles')


if __name__ == '__main__':
    unittest.main()
