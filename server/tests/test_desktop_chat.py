"""Desktop chat keeps gateway admission, but never creates conversation records."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import test_responses as fixture
from model_deck_server.residency import MemoryChoice
from support import s, MODEL, Conflict, sse


class DesktopChatTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.GatewayTests.asyncTearDown

    async def test_catalog_reports_early_load_failure_without_observing_backend_loading(self):
        deck=s.deck_runtime()
        models=await s.catalog()
        model=next(m for m in models if m['id']==MODEL)
        model={**model,'status':'unloaded'}
        operation={'id':'load-op','kind':'load','model':MODEL,'status':'running','startedAt':1798000000.0,'error':None}
        deck.operations['load-op']=operation
        async def read():
            with patch.object(s,'catalog',AsyncMock(return_value=[model])):
                response=await self.lan.get('/model-deck/models')
            self.assertEqual(response.status_code,200)
            return response.json()['models'][0]
        self.assertEqual((await read())['status'],'loading')
        operation.update(status='failed',error='A fixture load was refused by the server.')
        failed=await read()
        self.assertEqual((failed['status'],failed['error']),('failed',operation['error']))
        model['status']='ready'
        ready=await read()
        self.assertEqual(ready['status'],'ready')
        self.assertNotIn('error',ready,'an earlier failed operation cannot hide a currently loaded model')
        model['status']='unloaded'
        deck.operations['unload-op']={'id':'unload-op','kind':'unload','model':MODEL,'status':'completed'}
        unloaded=await read()
        self.assertEqual(unloaded['status'],'unloaded')
        self.assertNotIn('error',unloaded,'a later control supersedes the old load failure')
        deck.operations.pop('unload-op')
        deck.operations['unload-all']={'id':'unload-all','kind':'unload','model':'','status':'completed'}
        cleared=await read()
        self.assertEqual(cleared['status'],'unloaded')
        self.assertNotIn('error',cleared,'Unload all also supersedes the old per-model failure')

    async def asyncSetUp(self):
        await fixture.GatewayTests.asyncSetUp(self)
        resident = patch.dict(s.SETTINGS, residentModels=True)
        resident.start()
        self.patches.append(resident)

    async def test_capabilities_advertise_privacy_and_resident_load_choices(self):
        for resident in (True, False):
            with patch.dict(s.SETTINGS, residentModels=resident):
                response = await self.lan.get('/model-deck/models')
                old = await self.lan.get('/ownlight/models')
            self.assertEqual(old.json(), response.json(), 'released desktop apps ask for the old path')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['features']['ephemeralChat'], resident)
            self.assertEqual(response.json()['features']['loadUnloadChoice'], resident)
            self.assertTrue(response.json()['models'])

    async def test_legacy_mode_refuses_private_chat_before_admission_but_keeps_normal_lan_chat(self):
        deck = s.deck_runtime()
        with patch.dict(s.SETTINGS, residentModels=False), \
                patch.object(s, 'admit_lan', AsyncMock(wraps=s.admit_lan)) as admission:
            for stream in (True, False):
                response = await self.lan.post('/v1/chat/completions', headers={'X-Ownlight-Chat': 'ephemeral'},
                                               json={'model': MODEL, 'stream': stream, 'messages': [{'role': 'user', 'content': 'private'}]})
                self.assertEqual(response.status_code, 409, response.text)
            admission.assert_not_awaited()
        self.assertFalse(self.sent)
        self.assertFalse(s.RT.requests)
        self.assertFalse(deck.db.all('requests'))
        self.assertFalse(deck.db.all('request_details'))
        with patch.dict(s.SETTINGS, residentModels=False), patch.object(s, 'clear_other_domain', AsyncMock()):
            response = await self.lan.post('/v1/chat/completions',
                                           json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': 'ordinary'}]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(deck.db.all('requests')), 1)

    async def test_private_rejections_do_not_save_request_rows_and_header_does_not_bypass_quarantine(self):
        deck = s.deck_runtime()
        headers = {'X-Ownlight-Chat': 'ephemeral'}
        invalid = await self.lan.post('/v1/chat/completions', headers=headers, content=b'broken json')
        self.assertEqual(invalid.status_code, 400)
        self.assertIn('valid JSON', invalid.json()['error']['message'])
        self.assertFalse(deck.db.all('requests'))
        s.DB.set_setting('quarantine', '1')
        response = await self.lan.post('/v1/chat/completions', headers=headers,
                                       json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': 'private'}]})
        self.assertEqual(response.status_code, 409)
        self.assertIn('recovery', response.json()['error']['message'])
        self.assertFalse(self.sent)
        self.assertFalse(s.RT.requests)
        self.assertFalse(deck.db.all('requests'))
        self.assertFalse(deck.db.all('request_details'))
        ordinary = await self.lan.post('/v1/chat/completions', headers={'X-Ownlight-Chat': 'other-client'}, content=b'broken json')
        self.assertEqual(ordinary.status_code, 409)
        self.assertEqual(len(deck.db.all('requests')), 1)
        other_endpoint = await self.lan.post('/v1/responses', headers=headers, content=b'broken json')
        self.assertEqual(other_endpoint.status_code, 409)
        self.assertEqual(len(deck.db.all('requests')), 2, 'the marker only applies to the advertised chat endpoint')

    async def test_a_private_nonstreaming_backend_error_keeps_a_row_without_its_words(self):
        deck = s.deck_runtime()
        with patch.object(deck, 'ensure_resident', AsyncMock()), patch.object(s, 'clear_other_domain', AsyncMock()), \
                patch.object(s.RT.http, 'post', AsyncMock(return_value=httpx.Response(400, json={'error': 'private backend details'}))):
            response = await self.lan.post('/v1/chat/completions', headers={'X-Ownlight-Chat': 'ephemeral'},
                                           json={'model': MODEL, 'stream': False, 'messages': [{'role': 'user', 'content': 'private'}]})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('private backend details', response.text)
        self.assertFalse(s.RT.requests)
        trace, = deck.traces.values()
        self.assertIsNone(trace.capture)
        self.assertTrue(trace.terminal)
        # The owner's history shows it ran and failed, without its words.
        self.assertEqual([(r['ephemeral'], r['detailsAvailable']) for r in deck.db.all('requests')], [(True, False)])
        self.assertFalse(deck.db.all('request_details'))

    async def test_load_forwards_only_the_choice_and_uses_model_from_the_path(self):
        choice = {'token': 'server-ticket', 'models': ['loaded-one', 'loaded-two']}
        operation = {'id': 'operation', 'kind': 'load', 'model': MODEL, 'status': 'running'}
        deck = s.deck_runtime()
        with patch.dict(s.SETTINGS, residentModels=True), patch.object(deck, 'start_control', AsyncMock(return_value=operation)) as load:
            for payload, expected in ((None, {'model': MODEL}), ({}, {'model': MODEL}),
                                      ({'model': 'must-not-override', 'unloadChoice': choice, 'force': True},
                                       {'model': MODEL, 'unloadChoice': choice})):
                kwargs = {} if payload is None else {'json': payload}
                response = await self.lan.post('/api/models/load/' + MODEL, **kwargs)
                self.assertEqual((response.status_code, response.json()), (202, operation))
                load.assert_awaited_with('load', expected)

    async def test_load_rejects_non_object_body_before_control(self):
        with patch.dict(s.SETTINGS, residentModels=True), patch.object(s.deck_runtime(), 'start_control', AsyncMock()) as load:
            for raw in (b'[]', b'null', b'"text"', b'broken json'):
                response = await self.lan.post('/api/models/load/' + MODEL, content=raw)
                self.assertEqual(response.status_code, 400 if raw == b'broken json' else 409)
            load.assert_not_awaited()

    async def test_load_returns_exact_server_choice_and_other_refusal(self):
        choice = {'token': 'not-a-client-estimate', 'requiredGiB': 108,
                  'machines': [{'name': 'Fixture machine', 'availableGiB': 6, 'neededGiB': 108}],
                  'models': [{'id': 'loaded', 'name': 'Resident model', 'estimatedGiB': 105}]}
        for failure in (MemoryChoice(choice), Conflict('Other processes are using the memory this model needs. Free memory or choose a smaller profile.')):
            with patch.dict(s.SETTINGS, residentModels=True), patch.object(s.deck_runtime(), 'start_control', AsyncMock(side_effect=failure)):
                response = await self.lan.post('/api/models/load/' + MODEL)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()['error']['message'], str(failure))
            if isinstance(failure, MemoryChoice):
                self.assertEqual(response.json()['error']['memoryChoice'], choice)
                self.assertEqual(response.json()['error']['code'], 'unload_required')
            self.assertFalse(self.sent, 'a refused load must not send inference')

    async def test_progress_requires_an_opt_in_and_keeps_chat_private(self):
        deck = s.deck_runtime()
        self.chunks = sse({'choices': [], 'prompt_progress': dict(total=8192, processed=6144, cache=4096, time_ms=500)},
                          {'choices': [{'delta': {'content': 'hi'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        with patch.object(deck, 'engine', return_value='llama.cpp'), patch.object(deck, 'ensure_resident', AsyncMock()), patch.object(s, 'clear_other_domain', AsyncMock()):
            for enabled in (False, True):
                headers = {'X-Ownlight-Chat': 'ephemeral', 'X-Ownlight-Progress': str(int(enabled))}
                response = await self.lan.post('/v1/chat/completions', headers=headers,
                                               json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
                self.assertEqual(response.status_code, 200)
                self.assertEqual('prompt_progress' in response.text, enabled)
                trace = deck.traces[response.headers['x-ownlight-request']]
                self.assertIsNone(trace.capture)
                self.assertEqual(trace.data['promptProgress']['processed'], 6144)
        self.assertFalse(deck.db.all('request_details'))

    async def test_progress_reaches_any_client_that_asks_and_no_other(self):
        """Ownlight's metering sits in front of the chat-completions agents and asks for the frames on their behalf."""
        deck = s.deck_runtime()
        self.chunks = sse({'choices': [], 'prompt_progress': dict(total=8192, processed=6144, cache=4096, time_ms=500)},
                          {'choices': [{'delta': {'content': 'hi'}, 'finish_reason': 'stop'}]}, b'data: [DONE]\n\n')
        with patch.object(deck, 'engine', return_value='llama.cpp'), patch.object(deck, 'ensure_resident', AsyncMock()), patch.object(s, 'clear_other_domain', AsyncMock()):
            for headers, asked in (({'X-Ownlight-Progress': '1'}, True), ({'X-Model-Deck-Progress': '1'}, True), ({}, False), ({'X-Ownlight-Progress': '0'}, False)):
                response = await self.lan.post('/v1/chat/completions', headers=headers,
                                               json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
                frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: {')]
                self.assertEqual([f['prompt_progress'] for f in frames if 'prompt_progress' in f],
                                 [dict(total=8192, processed=6144, cache=4096, time_ms=500)] if asked else [], headers)
                self.assertEqual([f['choices'][0]['delta'] for f in frames if f['choices']], [{'content': 'hi'}])
                self.assertEqual(deck.traces[response.headers['x-ownlight-request']].data['promptProgress']['processed'], 6144)

    async def test_an_ephemeral_stream_keeps_a_row_without_its_words_and_counts_tokens(self):
        prompt = 'DESKTOP-PRIVATE-PROMPT'
        answer = 'DESKTOP-PRIVATE-ANSWER'
        self.chunks = sse({'choices': [{'index': 0, 'delta': {'content': answer}, 'finish_reason': 'stop'}],
                           'usage': {'prompt_tokens': 4, 'completion_tokens': 2, 'total_tokens': 6}}, b'data: [DONE]\n\n')
        deck = s.deck_runtime()
        with patch.object(deck, 'ensure_resident', AsyncMock()), patch.object(s, 'clear_other_domain', AsyncMock()):
            response = await self.lan.post('/v1/chat/completions', headers={'X-Ownlight-Chat': 'ephemeral'},
                                           json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': prompt}]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(answer, response.text)
        trace, = deck.traces.values()
        self.assertIsNone(trace.capture)
        self.assertFalse(trace.data['detailsAvailable'])
        self.assertTrue(trace.terminal)
        self.assertFalse(s.RT.requests)
        self.assertEqual((trace.data['promptTokens'], trace.data['completionTokens']), (4, 2))
        # One history row says it ran; no row anywhere holds what was said.
        rows = deck.db.all('requests')
        self.assertEqual([(r['ephemeral'], r['detailsAvailable']) for r in rows], [(True, False)])
        self.assertFalse(deck.db.all('request_details'))
        self.assertTrue(deck.db.usage_rows(), 'token usage still reaches the ledger')
        metadata = json.dumps(trace.data) + json.dumps(rows) + json.dumps(deck.db.usage_rows())
        for private in (prompt, answer):
            self.assertNotIn(private, metadata)

    async def test_ephemeral_nonstreaming_reply_and_normal_lan_history(self):
        deck = s.deck_runtime()
        reply = {'choices': [{'message': {'role': 'assistant', 'content': 'private answer'}}],
                 'usage': {'prompt_tokens': 3, 'completion_tokens': 2}}
        with patch.object(deck, 'ensure_resident', AsyncMock()), patch.object(s, 'clear_other_domain', AsyncMock()), \
                patch.object(s.RT.http, 'post', AsyncMock(return_value=httpx.Response(200, json=reply))):
            for header in ('ephemeral', 'other-client'):
                response = await self.lan.post('/v1/chat/completions', headers={'X-Ownlight-Chat': header},
                                               json={'model': MODEL, 'stream': False, 'messages': [{'role': 'user', 'content': 'private prompt'}]})
                self.assertEqual(response.status_code, 200, response.text)
        private, normal = deck.traces.values()
        self.assertIsNone(private.capture)
        self.assertIsNotNone(normal.capture)
        # Both are in the owner's history; only the ordinary one keeps its words.
        rows = {r['id']: r for r in deck.db.all('requests')}
        self.assertEqual(set(rows), {private.data['id'], normal.data['id']})
        self.assertEqual((rows[private.data['id']]['detailsAvailable'], rows[normal.data['id']]['detailsAvailable']), (False, True))
        self.assertTrue(deck.db.get('request_details', normal.data['id']))
        self.assertFalse(deck.db.get('request_details', private.data['id']))

    async def test_stale_loaded_model_never_autoloads_from_a_chat_message(self):
        with patch.object(s, 'running', AsyncMock(return_value=[])), \
                patch.object(s.deck_runtime(), 'ensure_resident', AsyncMock()) as prepare:
            response = await self.lan.post('/v1/chat/completions', headers={'X-Ownlight-Chat': 'ephemeral'},
                                           json={'model': MODEL, 'stream': True, 'messages': [{'role': 'user', 'content': 'private'}]})
        self.assertEqual(response.status_code, 409)
        self.assertIn('no longer loaded', response.json()['error']['message'])
        prepare.assert_not_awaited()
        self.assertFalse(self.sent)
        self.assertFalse(s.RT.requests)
        self.assertFalse(s.deck_runtime().db.all('requests'))


if __name__ == '__main__':
    unittest.main()
