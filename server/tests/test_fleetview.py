"""The fleet view: each standalone machine's llama-swap answers, read beside requests instead of in front of them."""
import asyncio
import time
import unittest
from unittest.mock import patch

import httpx

import support  # noqa: F401  (puts the server package on the path)
from model_deck_server import fleetview

# Hosts under .invalid: nothing here can reach a real machine.
MAC = {'id': 'm3-ultra', 'name': 'Mac Studio M3 Ultra', 'swapUrl': 'http://mac.invalid:9293'}
PC = {'id': 'dual-5090', 'name': 'Dual RTX 5090 desktop', 'swapUrl': 'http://pc.invalid:9293'}


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class FleetViewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.views = {}
        self.awake = {MAC['id']: True, PC['id']: True}
        self.models = {'mac.invalid': [{'id': 'mac-model'}], 'pc.invalid': [{'id': 'pc-model'}]}
        self.pc = 'serving'  # serving, dropped (the connection hangs), timeout (the connection is given up) or error
        self.asked, self.timeouts, self.pc_asked_at = [], [], []
        self.dropped = asyncio.Event()  # never set: a dropped connection never answers
        self.clock = Clock()

        async def upstream(req):
            host = req.url.host
            self.asked.append((host, req.url.path))
            self.timeouts.append(req.extensions.get('timeout'))
            if host == 'pc.invalid':
                if req.url.path == '/running': self.pc_asked_at.append(self.clock.t)
                if self.pc == 'dropped':
                    await self.dropped.wait()
                if self.pc == 'timeout': raise httpx.ConnectTimeout('The connection was dropped.')
                if self.pc == 'error': return httpx.Response(503, text='busy')
            if req.url.path == '/running': return httpx.Response(200, json={'running': [{'model': m['id'], 'state': 'ready'} for m in self.models[host]]})
            if req.url.path == '/v1/models': return httpx.Response(200, json={'object': 'list', 'data': self.models[host]})
            raise AssertionError(str(req.url))
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.patches = [patch.object(fleetview, 'now', self.clock)]
        for p in self.patches: p.start()

    async def asyncTearDown(self):
        await fleetview.close(self.views)
        await self.http.aclose()
        for p in reversed(self.patches): p.stop()

    def listed(self, path='/v1/models', key='data'):
        return fleetview.listed(self.http, [MAC, PC], lambda ident: self.awake[ident], self.views, path, key)

    async def settle(self):
        """Let the reads in flight finish."""
        tasks = [v.task for v in self.views.values() if v.task is not None and not v.task.done()]
        if tasks: await asyncio.wait(tasks, timeout=2)

    async def test_a_dropped_connection_never_holds_up_a_list(self):
        self.pc = 'dropped'
        with patch.object(fleetview, 'FIRST', 0.05):
            began = time.monotonic()
            first = await self.listed()
            waited = time.monotonic() - began
            began = time.monotonic()
            again = [await self.listed('/running', 'running') for _ in range(20)]
            later = time.monotonic() - began
        self.assertEqual(first, [{'id': 'mac-model'}])
        self.assertEqual(again[-1], [{'model': 'mac-model', 'state': 'ready'}])
        self.assertLess(waited, 1)  # Only the first list waits, and only FIRST seconds, for a machine's first answer.
        self.assertLess(later, 0.05)  # Twenty more lists while the PC's read still hangs: none of them waits.
        self.assertEqual(sorted(path for host, path in self.asked if host == 'pc.invalid'), ['/running', '/v1/models'])  # One read in flight.
        self.assertIsNone(self.views[PC['id']].serving)

    async def test_an_awake_machine_with_its_runtime_stopped_reads_as_not_serving_within_the_connect_timeout(self):
        for failure in ('timeout', 'error'):
            with self.subTest(failure=failure):
                self.views.clear(); self.timeouts.clear()
                self.pc = failure
                self.assertEqual(await self.listed(), [{'id': 'mac-model'}])
                view = self.views[PC['id']]
                self.assertEqual((view.serving, view.rows, view.failures), (False, {}, 1))
                self.assertEqual((fleetview.serving(self.views, PC['id']), fleetview.serving(self.views, MAC['id'])), (False, True))
                # A dropped connection is given up after CONNECT seconds, not the reply's READ.
                self.assertEqual({(t['connect'], t['read']) for t in self.timeouts}, {(fleetview.CONNECT, fleetview.READ)})
                self.assertLess(fleetview.CONNECT, fleetview.READ)

    async def test_a_machine_that_keeps_failing_is_asked_less_often_until_it_answers(self):
        self.pc = 'timeout'
        for _ in range(200):  # 100 seconds of lists every half second
            self.assertEqual(await self.listed(), [{'id': 'mac-model'}])
            await self.settle()
            self.clock.t += 0.5
        gaps = [b - a for a, b in zip(self.pc_asked_at, self.pc_asked_at[1:])]
        self.assertEqual(gaps, [0.5, 5.0, 10.0, 20.0, 30.0, 30.0])  # One miss is retried at once, then 5, 10, 20 and 30 seconds.
        self.pc = 'serving'
        while not fleetview.serving(self.views, PC['id']):
            await self.listed()
            await self.settle()
            self.clock.t += 0.5
        self.assertLessEqual(self.clock.t - 1000.0, 100 + fleetview.BACKOFF_MAX + 1)
        self.assertEqual(await self.listed(), [{'id': 'mac-model'}, {'id': 'pc-model'}])
        self.assertEqual((self.views[PC['id']].failures, self.views[PC['id']].retry), (0, 0.0))

    async def test_a_machine_down_for_weeks_is_still_asked_every_backoff_max_seconds(self):
        self.pc = 'timeout'
        self.views[PC['id']] = view = fleetview.View()
        view.failures, view.serving = 100_000, False  # Five weeks of misses 30 seconds apart: 2 ** failures outgrows a float.
        for _ in range(200):  # 100 seconds of lists every half second
            self.assertEqual(await self.listed(), [{'id': 'mac-model'}])
            await self.settle()
            self.assertIsNone(view.task.exception())
            self.clock.t += 0.5
        gaps = [b - a for a, b in zip(self.pc_asked_at, self.pc_asked_at[1:])]
        self.assertEqual(gaps, [fleetview.BACKOFF_MAX] * 3)
        self.assertEqual(fleetview.backoff(view.failures), fleetview.BACKOFF_MAX)
        self.pc = 'serving'
        with self.assertLogs('model-deck', 'INFO') as logs:
            while not fleetview.serving(self.views, PC['id']):
                await self.listed()
                await self.settle()
                self.clock.t += 0.5
        self.assertEqual(logs.output, ['INFO:model-deck:Dual RTX 5090 desktop: llama-swap answers again.'])
        self.assertEqual((view.failures, view.retry), (0, 0.0))

    async def test_an_old_answer_is_listed_at_once_and_read_again_in_the_background(self):
        self.assertEqual(await self.listed(), [{'id': 'mac-model'}, {'id': 'pc-model'}])
        self.models['mac.invalid'] = [{'id': 'mac-model-2'}]
        self.asked.clear()
        self.assertEqual(await self.listed(), [{'id': 'mac-model'}, {'id': 'pc-model'}])
        await self.settle()
        self.assertEqual(self.asked, [])  # A fresh answer is not read again.
        self.clock.t += fleetview.REFRESH
        self.assertEqual(await self.listed(), [{'id': 'mac-model'}, {'id': 'pc-model'}])  # The old answer, at once,
        await self.settle()
        self.assertEqual(sorted(self.asked), [('mac.invalid', '/running'), ('mac.invalid', '/v1/models'),
                                              ('pc.invalid', '/running'), ('pc.invalid', '/v1/models')])  # while one read asks for both lists,
        self.assertEqual(await self.listed(), [{'id': 'mac-model-2'}, {'id': 'pc-model'}])  # and the next list has the new one.
        self.assertEqual(await self.listed('/running', 'running'), [{'model': 'mac-model-2', 'state': 'ready'}, {'model': 'pc-model', 'state': 'ready'}])

    async def test_a_machine_its_helper_cannot_reach_is_not_asked(self):
        self.awake[PC['id']] = False
        self.assertEqual(await self.listed(), [{'id': 'mac-model'}])
        await self.settle()
        self.assertEqual({host for host, _ in self.asked}, {'mac.invalid'})
        self.assertFalse(fleetview.serving(self.views, PC['id']))
        self.awake[PC['id']] = True
        self.assertEqual(await self.listed(), [{'id': 'mac-model'}, {'id': 'pc-model'}])  # Asked as soon as it is reachable again.

    async def test_refresh_reads_now_and_close_stops_reads_in_flight(self):
        await self.listed()
        self.models['mac.invalid'] = []
        await fleetview.refresh(self.http, [MAC, PC], lambda ident: True, self.views)
        self.assertEqual(await self.listed(), [{'id': 'pc-model'}])
        self.pc = 'dropped'
        self.clock.t += fleetview.REFRESH
        await self.listed()
        task = self.views[PC['id']].task
        self.assertFalse(task.done())
        await fleetview.close(self.views)
        self.assertTrue(task.cancelled())
        self.assertTrue(self.views[PC['id']].serving)  # A stopped read changes nothing.


if __name__ == '__main__':
    unittest.main()
