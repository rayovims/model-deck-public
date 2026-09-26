"""A LAN client that hangs up releases its request and closes its trace, whatever phase it was in."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import test_deck as fixture
from support import s, MODEL, SINGLE

PROFILE = {'id': SINGLE, 'name': SINGLE, 'concurrency': 2, 'nodes': 1, 'memoryGiB': 4, 'context': 8192}


class Client:
    """One request on the LAN gateway, driven as uvicorn would: the body first, then a disconnect once the client hangs up."""
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.sent = False
        self.hangup = asyncio.Event()
        self.messages = []

    def scope(self):
        return {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1', 'method': 'POST',
                'scheme': 'http', 'path': '/v1/chat/completions', 'raw_path': b'/v1/chat/completions', 'root_path': '',
                'query_string': b'', 'headers': [(b'host', b'fixture:9292'), (b'content-type', b'application/json')],
                'client': ('192.0.2.50', 50000), 'server': ('fixture', 9292)}

    async def receive(self):
        if not self.sent:
            self.sent = True
            return {'type': 'http.request', 'body': self.body, 'more_body': False}
        await self.hangup.wait()
        return {'type': 'http.disconnect'}

    async def send(self, message):
        self.messages.append(message)

    def start(self):
        return asyncio.create_task(s.app(self.scope(), self.receive, self.send))


class HangUpTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown

    def runtime(self):
        """An upstream that keeps the ready model's prompt until the test lets go, so a request stays in prompt processing."""
        self.gate = asyncio.Event(); self.payloads = []
        async def upstream(req):
            path = req.url.path
            if path == '/v1/models': return httpx.Response(200, json={'data': [{'id': m, 'name': m} for m in (MODEL, SINGLE)]})
            if path == '/running': return httpx.Response(200, json={'running': [{'model': SINGLE, 'state': 'ready'}]})
            if path == '/api/ps': return httpx.Response(200, json={'models': []})
            if path == '/v1/chat/completions':
                self.payloads.append(json.loads(req.content))
                await self.gate.wait()
                return httpx.Response(200, content=b'data: [DONE]\n\n', headers={'content-type': 'text/event-stream'})
            raise AssertionError((req.method, path))
        return httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def wait_until(self, predicate):
        for _ in range(500):
            if predicate(): return
            await asyncio.sleep(.01)
        self.fail('condition not reached')

    async def test_hangup_during_prompt_processing_closes_the_trace_while_admission_is_busy(self):
        await s.RT.http.aclose(); s.RT.http = self.runtime()
        with patch.object(s, 'require_model', AsyncMock(return_value=PROFILE)), patch.object(s, 'clear_other_domain', AsyncMock()):
            client = Client({'model': SINGLE, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
            call = client.start()
            await self.wait_until(lambda: self.payloads)
            ident, = s.RT.requests
            trace = self.deck.traces[ident]
            self.assertEqual(trace.data['status'], 'processing')
            # Another admission is holding the slots lock at the moment the client hangs up.
            release = asyncio.Event()
            async def hold():
                async with s.RT.slots: await release.wait()
            holder = asyncio.create_task(hold())
            await self.wait_until(lambda: s.RT.lock.locked())
            client.hangup.set()
            await asyncio.wait_for(call, 2)
            self.assertNotIn(ident, s.RT.requests)
            release.set(); await holder
            await self.wait_until(lambda: trace.terminal)
            self.assertEqual(trace.data['status'], 'cancelled')
            self.assertEqual(self.deck.db.get('requests', ident)['status'], 'cancelled')
            await self.wait_until(lambda: not s.RT.detached)
        self.gate.set()

    async def test_hangup_while_queued_withdraws_the_request(self):
        await s.RT.http.aclose(); s.RT.http = self.runtime()
        with patch.object(s, 'require_model', AsyncMock(return_value=PROFILE)), patch.object(s, 'clear_other_domain', AsyncMock()):
            holder, _ = await s.enter_request(MODEL)  # A cold start on another model keeps the machine to itself.
            client = Client({'model': SINGLE, 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
            call = client.start()
            await self.wait_until(lambda: any(v.get('queued') for v in s.RT.requests.values()))
            ident = next(k for k, v in s.RT.requests.items() if v.get('queued'))
            self.assertEqual(self.deck.traces[ident].data['status'], 'queued')
            client.hangup.set()
            await asyncio.wait_for(call, 5)
            self.assertNotIn(ident, s.RT.requests)
            self.assertEqual(self.deck.db.get('requests', ident)['status'], 'cancelled')
            self.assertEqual(client.messages[0]['status'], 499)
            self.assertEqual(list(s.RT.requests), [holder])
            await s.finish_request(holder, True)
        self.gate.set()

    async def test_a_trace_left_without_a_request_is_closed_by_the_sweep(self):
        orphan, _ = await s.enter_request(MODEL)
        live, _ = await s.enter_request(MODEL)
        s.RT.requests.pop(orphan)  # A release that never reached its trace step.
        for ident in (orphan, live): self.deck.traces[ident].data['updatedAt'] -= 10
        self.deck.close_orphaned_traces()
        self.assertEqual((self.deck.traces[orphan].data['status'], self.deck.traces[orphan].data['error']),
                         ('cancelled', 'The server lost track of this request.'))
        self.assertEqual(self.deck.db.get('requests', orphan)['status'], 'cancelled')
        self.assertEqual(self.deck.traces[live].data['status'], 'processing')
        await s.finish_request(live, True)
        self.assertEqual(self.deck.traces[live].data['status'], 'completed')


if __name__ == '__main__':
    unittest.main()
