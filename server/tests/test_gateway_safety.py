"""What a web page, a client that leaves early and a small machine must not be able to do to the gateway."""
import asyncio
import contextlib
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx

import support
import test_server
from model_deck_server import fleet
from model_deck_server import responses
from support import SINGLE, s


class GatewaySafetyTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_server.GatewayTests.asyncSetUp
    asyncTearDown = test_server.GatewayTests.asyncTearDown

    async def request(self, method, raw, headers=(), body=b'', send=None):
        """One request as uvicorn hands it over: the path already decoded, the original beside it."""
        sent = []
        incoming = [{'type': 'http.request', 'body': body, 'more_body': False}]

        async def receive():
            if incoming:
                return incoming.pop()
            await asyncio.Event().wait()

        async def keep(message):
            sent.append(message)
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.4'}, 'http_version': '1.1', 'method': method, 'scheme': 'http',
                 'path': unquote(raw), 'raw_path': raw.encode(), 'query_string': b'', 'root_path': '', 'client': ('192.0.2.50', 5),
                 'server': ('192.0.2.10', 9292), 'headers': [(b'host', b'192.0.2.10:9292'), *headers]}
        await asyncio.wait_for(s.app(scope, receive, send or keep), 5)
        return sent[0]['status'] if sent else None

    async def test_dot_segments_never_reach_llama_swap(self):
        for path in ('/ui/../unload', '/ui/..%2funload', '/ui/%2e%2e/unload', '/ui/%252e%252e/unload', '/api/..%2funload',
                     f'/ui/..%2fupstream/{SINGLE}/v1/models', '/ui/..%2flogs'):
            with self.subTest(path=path):
                self.calls.clear()
                self.assertEqual(await self.request('GET', path), 404)
                self.assertFalse(self.calls)

    async def test_captured_request_bodies_are_not_served(self):
        self.assertEqual(await self.request('GET', '/api/captures/1'), 404)

    async def test_a_form_on_another_website_cannot_run_a_model(self):
        body = b'{"model":"%s","messages":[{"role":"user","content":"hi"}]}' % SINGLE.encode()
        foreign = [(b'origin', b'http://elsewhere.example'), (b'sec-fetch-site', b'cross-site'), (b'content-type', b'text/plain')]
        self.assertEqual(await self.request('POST', '/v1/chat/completions', foreign, body), 403)

    async def test_an_unreadable_body_is_a_bad_request(self):
        for body in (b'{bad', b'[1]'):
            with self.subTest(body=body):
                self.assertEqual(await self.request('POST', '/v1/chat/completions', [(b'content-type', b'application/json')], body), 400)

    async def test_a_client_that_leaves_before_the_first_byte_releases_its_lane(self):
        async def gone(message):
            raise OSError('the client went away')
        turn = ('{"model":"%s","stream":true,"max_tokens":10,"input":"hi","messages":[{"role":"user","content":"hi"}]}' % SINGLE).encode()
        for path in ('/v1/chat/completions', '/v1/messages', '/v1/responses'):
            with self.subTest(path=path), patch.object(s, 'admit_lan', AsyncMock(wraps=s.admit_lan)) as admitted:
                with contextlib.suppress(Exception):
                    await self.request('POST', path, [(b'content-type', b'application/json')], turn, gone)
                admitted.assert_awaited_once()
                self.assertFalse(s.RT.requests)

    async def test_a_stalled_llama_swap_page_does_not_hold_admission(self):
        reached = asyncio.Event()

        async def stall(*_, **__):
            reached.set()
            await asyncio.Event().wait()
        with patch.object(s.RT.http, 'request', stall):
            page = asyncio.create_task(self.request('GET', '/ui/'))
            await asyncio.wait_for(reached.wait(), 2)
            async with asyncio.timeout(1):
                async with s.RT.lock:
                    pass
            page.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await page


class HeadMemoryTests(unittest.TestCase):
    def head(self, reading, kind='dgx-spark', memory=None):
        row = {'id': 'head', 'name': 'Head', 'label': 'Head', 'kind': kind, 'role': 'head', **({'memory': memory} if memory else {})}
        with patch.object(fleet, 'model_memory', lambda _: reading):
            return fleet.machine(row, 'machines[0]', '/home/owner')['memory']

    def test_a_spark_keeps_its_figures(self):
        self.assertEqual(self.head((110, 121.7)), fleet.HEAD_MEMORY)

    def test_a_linux_pc_is_sized_by_its_graphics_card(self):
        found = self.head((30.1, 31.8), 'linux-pc')
        self.assertEqual((found['totalGiB'], found['budgetGiB'], found['idleMinAvailableGiB']), (31, 29, 25))

    def test_a_linux_pc_without_a_readable_card_says_so(self):
        with self.assertRaisesRegex(fleet.RegistryError, 'needs an NVIDIA card and its driver'):
            self.head(None, 'linux-pc')

    def test_an_idle_figure_the_machine_can_never_reach_is_refused(self):
        with self.assertRaisesRegex(fleet.RegistryError, 'idleMinAvailableGiB is 96, and this computer has 63 GiB'):
            self.head((58, 62.6), memory={'idleMinAvailableGiB': 96})

    def test_graphics_memory_adds_the_cards_and_ignores_a_spark(self):
        for printed, found in (('30000, 32607\n1024, 32607\n', (31024 / 1024, 65214 / 1024)), ('[N/A], [N/A]\n', None)):
            with patch.object(fleet.subprocess, 'run', return_value=unittest.mock.Mock(stdout=printed)):
                self.assertEqual(support.REAL['model_memory']('linux-pc'), found)


class OrphanTests(unittest.TestCase):
    def test_only_llama_swaps_own_processes_count(self):
        listing = 'PID PPID COMMAND\n10 1 llama-server\n11 1 llama-server\n'
        with patch.object(s.subprocess, 'run', return_value=unittest.mock.Mock(stdout=listing)), \
                patch.object(s, 'started_by_llama_swap', lambda pid: pid == 10):
            self.assertEqual(support.REAL['orphaned_backends'](), [10])


class SharedCardTests(unittest.IsolatedAsyncioTestCase):
    """A PC head's models share a graphics card with the desktop."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        support.configure(self.tmp.name)

    async def settled(self, kind, exited):
        with patch.dict(s.FLEET.head, {'kind': kind}), patch.object(s, 'available_gib', lambda: 9.5), \
                patch.object(s, 'IDLE_MIN_AVAILABLE_GIB', 25), patch.object(s, 'runtimes_exited', lambda: exited), \
                patch.object(s, 'kill_orphaned_backends', lambda: []), patch.object(s, 'alert', lambda *_: None):
            return await s.settle_memory(limit=0)

    async def test_a_pc_is_free_once_its_runtime_has_exited(self):
        self.assertTrue(await self.settled('linux-pc', True))
        self.assertFalse(await self.settled('linux-pc', False))

    async def test_a_spark_still_waits_for_its_memory(self):
        self.assertFalse(await self.settled('dgx-spark', True))

    def test_llama_swap_itself_is_not_a_runtime(self):
        with patch.object(s, 'started_by_llama_swap', lambda pid: pid in (5, 6)):
            for rows, exited in (({5: (1, 'llama-swap'), 7: (1, 'llama-server')}, True), ({5: (1, 'llama-swap'), 6: (5, 'docker')}, False)):
                with patch.object(s, 'processes', lambda: rows):
                    self.assertEqual(s.runtimes_exited(), exited)

    def test_a_small_model_needs_only_what_it_uses(self):
        deck = s.deck_runtime()
        with patch.object(s, 'memory_need', lambda _: 2.2):
            self.assertEqual(deck.resident_requirement('small'), 12.0)
            with patch.dict(s.FLEET.head, {'kind': 'linux-pc'}):
                self.assertEqual(deck.resident_requirement('small'), 2.2)


class ResponsesInputTests(unittest.TestCase):
    def test_a_plain_string_is_one_user_message(self):
        chat, _ = responses.chat_request(responses.decode(b'{"model":"m","input":"hello"}', '', 1000), 100, [])
        self.assertEqual(chat['messages'], [{'role': 'user', 'content': 'hello'}])
