import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
import test_deck as fixture
from support import s, MODEL, Chunks, sse
from model_deck_server.state import DeckStore, Trace
from model_deck_server.insights import Capture, preview


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DeckStore(Path(self.tmp.name) / 'deck.sqlite')
        self.trace = Trace(self.db, 'a' * 24, 'small', 'personal', seal=s.seal)
    def tearDown(self): self.tmp.cleanup()

    def test_native_progress_includes_cache_and_preserves_exact_count(self):
        self.trace.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
        self.trace.event({'prompt_progress': {'total': 8192, 'processed': 4096, 'cache': 1536, 'time_ms': 2500}})
        self.assertEqual(self.trace.data['promptProgress']['processed'], 4096)
        self.assertEqual(self.trace.data['promptTokens'], 8192)
        self.assertEqual(self.trace.data['promptTps'], 1024)
        before = self.trace.data['promptProgress']
        for p in [dict(total=0, processed=0, cache=0, time_ms=1), dict(total=10, processed=11, cache=0, time_ms=1), dict(total=10, processed=2, cache=3, time_ms=1), dict(total=10, processed=float('nan'), cache=0, time_ms=1)]:
            self.trace.event({'prompt_progress': p})
            self.assertEqual(self.trace.data['promptProgress'], before)

    def test_utf8_chunks_assemble_response_and_terminal_usage(self):
        self.trace.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
        raw = b''.join(sse({'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'snow ☃'}}]}, {'choices': [{'index': 0, 'delta': {'content': ' done'}, 'finish_reason': 'stop'}]}, {'usage': {'prompt_tokens': 44, 'completion_tokens': 5}}, b'data: [DONE]\n\n'))
        for byte in raw: self.trace.feed(bytes([byte]))
        self.trace.finish('completed')
        row = self.db.get('requests', self.trace.data['id'])
        self.assertNotIn('snow', json.dumps(row))
        round = s.unseal(self.db.get('request_details', self.trace.data['id'])['sealed'])['rounds'][0]
        self.assertEqual(round['response']['choices'][0]['message']['content'], 'snow ☃ done')
        self.assertEqual(row['completionTokens'], 5)
        self.assertEqual(row['generatedChunks'], 2)
        self.assertEqual(row['responseBytes'], len(raw))

    def test_customer_cannot_capture_payload_even_after_source_mutation(self):
        t = Trace(self.db, 'b' * 24, 'small', 'customer', seal=s.seal)
        t.data['source'] = 'personal'
        t.begin('/v1/chat/completions', {'messages': [{'content': 'CUSTOMER_CANARY'}]}, 'vllm')
        t.event({'choices': [{'message': {'content': 'PRIVATE_OUTPUT'}}]})
        t.finish('completed')
        row = self.db.get('requests', 'b' * 24)
        self.assertNotIn('sealed', row)
        self.assertNotIn('CANARY', json.dumps(row))
        self.assertFalse(row['detailsAvailable'])

    def test_rounds_reset_prefill_and_assemble_split_tool_calls(self):
        t = self.trace
        t.begin('/v1/chat/completions', {'stream': True}, 'vllm')
        t.event({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_one', 'function': {'name': 'web_fetch', 'arguments': '{"url":'}}]}}]})
        t.event({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '"https://example.org"}'}}]}, 'finish_reason': 'tool_calls'}]})
        first = t.data['ttftMs']
        t.begin('/v1/chat/completions', {'stream': True, 'messages': [{'role': 'tool', 'content': 'TOOL_RESULT'}]}, 'vllm')
        self.assertEqual(t.data['status'], 'processing'); self.assertIsNone(t.data['promptProgress'])
        t.phase('processing'); t.event({'choices': [{'delta': {'content': 'Final answer'}}]})
        t.finish('completed')
        rounds = s.unseal(self.db.get('request_details', t.data['id'])['sealed'])['rounds']
        self.assertEqual(len(rounds), 2)
        tool = rounds[0]['response']['choices'][0]['message']['tool_calls'][0]
        self.assertEqual(json.loads(tool['function']['arguments']), {'url': 'https://example.org'})
        self.assertEqual(rounds[1]['request']['messages'][0]['content'], 'TOOL_RESULT')
        self.assertEqual(t.data['ttftMs'], first)

    def test_ollama_and_anthropic_native_protocols(self):
        for path, events, expected in [
            ('/api/generate', [{'response': 'Hel'}, {'response': 'lo', 'done': True, 'eval_count': 2}], 'Hello'),
            ('/v1/messages', [{'type': 'message_start', 'message': {'role': 'assistant', 'content': [], 'usage': {'input_tokens': 12}}}, {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}, {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'Hello'}}, {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 2}}], 'Hello'),
        ]:
            t = Trace(self.db, 'c' * 24, 'small', 'personal', seal=s.seal)
            t.begin(path, {'stream': True}, 'ollama' if path.startswith('/api/') else 'llama.cpp')
            for event in events: t.feed((json.dumps(event) + '\n').encode())
            t.finish('completed')
            response = t.capture.rounds[0]['response']
            self.assertEqual(response.get('response') or response['content'][0]['text'], expected)
            self.assertEqual(t.data['completionTokens'], 2)

    def test_large_payloads_redact_keys_omit_images_and_bound_storage(self):
        value = {'api_key': 'KEY_CANARY', 'messages': [{'content': [{'image_url': {'url': 'data:image/png;base64,' + 'a' * 100000}}, {'text': '☃' * 100000}]}]}
        result, clipped = preview(value)
        self.assertTrue(clipped); self.assertNotIn('KEY_CANARY', json.dumps(result))
        self.assertNotIn('aaaaaa', json.dumps(result)); self.assertIn('inline image/png omitted', json.dumps(result))
        c = Capture()
        for i in range(10):
            c.begin('/v1/chat/completions', {'stream': True, **value}, 'vllm')
            for j in range(10): c.event({'choices': [{'delta': {'content': '☃' * 100000}}]})
        self.assertEqual(len(c.rounds), 6)
        self.assertLess(len(json.dumps(c.public()).encode()), 1024 * 1024)
        self.assertTrue(all(r['responseTruncated'] for r in c.rounds))

    def test_retention_preserves_session_metadata_and_removes_previews(self):
        self.trace.begin('/v1/chat/completions', {'messages': ['PRIVATE']}, 'vllm')
        self.trace.finish('completed')
        with self.db.connect() as db:
            db.execute('UPDATE requests SET updated=0')
            db.execute('UPDATE request_details SET updated=0')
        self.db.prune()
        self.assertIsNotNone(self.db.get('requests', self.trace.data['id'])); self.assertFalse(self.db.all('request_details'))


class InsightsGuardTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown
    finish = fixture.DeckGuardTests.finish

    async def test_chat_inspection_lives_only_in_memory_and_is_owner_scoped(self):
        chat = await self.finish(self.deck.new_chat(MODEL)['id'], {'content': 'OWNER_PROMPT_CANARY', 'max_tokens': 24})
        ident = chat['messages'][-1]['id']; path = '/bridge/model-deck/requests/' + ident
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail['endpoint'], detail['httpStatus'], detail['chatId']), ('/v1/chat/completions', 200, chat['id']))
        round = detail['details']['rounds'][0]
        self.assertEqual(round['request'], self.payloads[-1])
        self.assertEqual(round['response']['choices'][0]['message']['content'], 'OK')
        listing = (await self.client.get('/bridge/model-deck/requests')).json()
        self.assertEqual([r['id'] for r in listing['requests']], [ident]); self.assertNotIn('OWNER_PROMPT_CANARY', json.dumps(listing))
        later = (await self.client.get('/bridge/model-deck/requests', params={'since': listing['serverTime']})).json()
        self.assertEqual(later['requests'], [])
        self.assertIsNone(self.deck.db.get('requests', ident)); self.assertFalse(self.deck.db.all('request_details'))
        self.assertEqual((await self.client.get(path, headers={'Authorization': 'Bearer other-' + 'x' * 40})).status_code, 401)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
            self.assertEqual((await lan.get(path)).status_code, 404)
        await self.deck.close(); s.RT.deck = None; self.deck = s.deck_runtime()
        self.assertEqual((await self.client.get(path)).status_code, 404)

    async def test_nonstream_lan_body_status_and_response_preserved(self):
        payload = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'LAN_CANARY'}], 'stream': False}
        answer = {'id': 'answer', 'choices': [{'message': {'role': 'assistant', 'content': 'LAN_RESPONSE'}}], 'usage': {'prompt_tokens': 6, 'completion_tokens': 3}}
        original = s.RT.http._transport
        async def handler(req):
            if req.url.path == '/v1/chat/completions': return httpx.Response(200, json=answer)
            return await original.handle_async_request(req)
        with patch.object(s.RT.http, '_transport', httpx.MockTransport(handler)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292') as lan:
                r = await lan.post('/v1/chat/completions', json=payload, headers={'Authorization': 'Bearer NEVER_CAPTURE_THIS_HEADER'})
        self.assertEqual(r.json(), answer)
        row = self.deck.db.all('requests')[0]
        round = s.unseal(self.deck.db.get('request_details', row['id'])['sealed'])['rounds'][0]
        self.assertEqual(round['response'], answer); self.assertFalse(round['stream'])
        self.assertEqual(round['request']['messages'], payload['messages'])
        self.assertNotIn('NEVER_CAPTURE_THIS_HEADER', json.dumps(round))

    async def test_clear_history_during_stream_cannot_restore_payload(self):
        ident = 'a' * 24
        self.deck.trace_start(ident, MODEL, 'personal', False)
        t = self.deck.traces[ident]
        t.begin('/v1/chat/completions', {'stream': True, 'messages': ['SECRET']}, 'vllm')
        await self.client.delete('/bridge/model-deck/requests')
        t.event({'choices': [{'delta': {'content': 'late secret'}}]}); t.finish('completed')
        self.assertIsNone(t.capture); self.assertIsNone(self.deck.db.get('requests', ident))
        self.assertEqual((await self.client.get('/bridge/model-deck/requests/' + ident)).status_code, 404)

    async def test_observation_failure_never_changes_inference(self):
        with patch('model_deck_server.state.Trace.begin', side_effect=RuntimeError('observer unavailable')):
            chat = await self.finish(self.deck.new_chat(MODEL)['id'], {'content': 'Diagnostic'})
        self.assertEqual(chat['messages'][-1]['content'], 'OK')
        self.assertFalse(s.RT.requests)

    async def test_backend_error_is_terminal_with_http_status(self):
        original = s.RT.http._transport
        async def handler(req):
            if req.url.path == '/v1/chat/completions': return httpx.Response(400, json={'error': 'private runtime stack'})
            return await original.handle_async_request(req)
        with patch.object(s.RT.http, '_transport', httpx.MockTransport(handler)):
            chat = await self.finish(self.deck.new_chat(MODEL)['id'], {'content': 'Diagnostic'})
        row = self.deck.traces[chat['messages'][-1]['id']].data
        self.assertEqual(row['httpStatus'], 400); self.assertEqual(row['status'], 'failed')
        self.assertFalse(s.RT.requests)
