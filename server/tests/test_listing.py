"""What the keyless LAN gateway tells of the fleet: where each model runs, what it needs, and each machine's figures."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, SINGLE, HEAD, PARTNER, MAC, PC
from model_deck_server import power
from model_deck_server.state import add_usage

SPARKS = [{**PARTNER, 'id': f'spark-{n}', 'name': f'DGX Spark {n}', 'label': f'Spark {n}', 'ssh': f'owner@192.0.2.{10 + n}'} for n in (3, 4)]
WIDE, ON_MAC = 'deck-' + '4' * 16, 'deck-' + '5' * 16


class ListingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name).resolve(), machines=[HEAD, PARTNER, *SPARKS, MAC, PC], resident=True)
        self.hosts = {'head': None, **{m['id']: m['ssh'] for m in (PARTNER, *SPARKS, MAC, PC)}}
        spark = {'online': True, 'memoryTotalGiB': 121.7, 'memoryAvailableGiB': 11.4, 'temperature': 63.0, 'gpuUtilization': 96.0, 'powerWatts': 71.5,
                 'gpuMemoryMiBByPort': {'50064': 101000}, 'fabricMbps': 200000}
        self.readings = {'head': spark, 'worker': spark, 'spark-3': {**spark, 'gpuUtilization': 0.0}, 'spark-4': {'online': True, 'memoryTotalGiB': 121.7},
                         'm3-ultra': {'online': True, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 90.5, 'powerWatts': float('nan'), 'gpuUtilization': 41,
                                      'stoppedRuntimes': [], 'activity': ['owner is signed in']}}
        self.asked, self.sleeping = [], asyncio.Event()

        async def read(cmd):
            machine = next((ident for ident, host in self.hosts.items() if host in cmd), 'head')
            self.asked.append(machine)
            if machine not in self.readings:
                await self.sleeping.wait()  # A connection to a machine that is asleep: silence until it gives up.
                return {'online': False}
            return dict(self.readings[machine])

        def upstream(req):
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path == '/v1/models':
                ids = [ON_MAC] if req.url.host == '192.0.2.21' else [MODEL, SINGLE, WIDE]
                return httpx.Response(200, json={'data': [{'id': i, 'name': i} for i in ids]})
            raise AssertionError((req.method, str(req.url)))
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'read_machine', side_effect=read), patch.object(s, 'FIRST_READING_SECONDS', .3),
                        patch.object(power, 'send_magic_packets')]
        *_, self.packets = [p.start() for p in self.patches]
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.deck = s.deck_runtime()
        for ident, machine, nodes in ((WIDE, 'head', 4), (ON_MAC, 'm3-ultra', 1)):
            self.deck.db.put('profiles', ident, {'id': ident, 'name': 'Registered by hand', 'engine': 'llama.cpp', 'machine': machine, 'artifactId': None,
                                                 'profile': {'context': 8192, 'nodes': nodes, 'memoryGiB': 28}})
        self.lan = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292')

    async def asyncTearDown(self):
        self.sleeping.set()
        await self.settled()
        await self.deck.close()
        await self.lan.aclose(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def settled(self):
        """Every reading on its way has landed, but for a machine that is asleep."""
        tasks = [e['task'] for ident, e in s.RT.standalone.items() if e['task'] and (ident in self.readings or self.sleeping.is_set())] + [s.RT.machines_task]
        await asyncio.gather(*(t for t in tasks if t))

    async def machines(self):
        rows = (await self.lan.get('/ownlight/machines')).json()['machines']
        self.assertEqual([m['id'] for m in rows], ['head', 'worker', 'spark-3', 'spark-4', 'm3-ultra', 'dual-5090'])
        return {m['id']: m for m in rows}

    def idle(self):
        self.readings = {ident: {**reading, 'gpuUtilization': 0.0} for ident, reading in self.readings.items()}

    def later(self, seconds):
        """Every reading so far is this much older."""
        s.RT.machines_at -= seconds
        for group in s.RT.worked_at: s.RT.worked_at[group] -= seconds
        for entry in s.RT.standalone.values():
            entry['due'] -= seconds
            entry['at'] -= seconds if entry['at'] else 0

    async def test_each_machine_gives_the_figures_it_has_and_nothing_private(self):
        before = time.time()
        response = await self.lan.get('/model-deck/machines')
        rows = {m['id']: m for m in response.json()['machines']}
        spark = {'online': True, 'powerWatts': 71.5, 'gpuUtilization': 96.0, 'temperatureC': 63.0, 'memoryTotalGiB': 121.7, 'memoryAvailableGiB': 11.4}
        read = {ident: row.pop('readAt') for ident, row in rows.items() if 'readAt' in row}
        self.assertEqual(rows, {'head': {'id': 'head', 'name': 'DGX Spark 1', **spark}, 'worker': {'id': 'worker', 'name': 'DGX Spark 2', **spark},
                                'spark-3': {'id': 'spark-3', 'name': 'DGX Spark 3', **spark, 'gpuUtilization': 0.0},
                                'spark-4': {'id': 'spark-4', 'name': 'DGX Spark 4', 'online': True, 'memoryTotalGiB': 121.7},
                                'm3-ultra': {'id': 'm3-ultra', 'name': 'Mac Studio M3 Ultra', 'online': True, 'gpuUtilization': 41, 'memoryTotalGiB': 256.0, 'memoryAvailableGiB': 90.5},
                                'dual-5090': {'id': 'dual-5090', 'name': 'Dual RTX 5090 desktop', 'online': False}})
        self.assertEqual(set(read), set(rows) - {'dual-5090'})  # The PC has not answered yet, so nothing is claimed about when it was read.
        self.assertTrue(all(before <= at <= time.time() for at in read.values()))
        for private in ('owner', '192.0.2', '50064', 'signed in', 'ssh'): self.assertNotIn(private, response.text)
        listing = (await self.lan.get('/ownlight/models')).json()
        self.assertEqual(listing['machines'], (await self.lan.get('/ownlight/machines')).json()['machines'])
        self.assertIs(listing['features']['machineReadings'], True)

    async def test_a_sleeping_machine_delays_nobody_and_is_not_woken(self):
        started = time.monotonic()
        for _ in range(20):
            rows = await self.machines()
            self.assertEqual((rows['dual-5090'], rows['head']['online']), ({'id': 'dual-5090', 'name': PC['name'], 'online': False}, True))
        self.assertLess(time.monotonic() - started, 2)  # The first answer waited a moment for it, and no other did.
        self.assertEqual(self.asked.count('dual-5090'), 1)
        for quiet in (16, 31):  # Once it is known to be silent it is asked every 30 seconds, as from an owner's page.
            self.sleeping.set(); await self.settled(); self.sleeping.clear()
            self.assertEqual((s.RT.power['dual-5090']['state'], s.reachable('dual-5090')), ('asleep', False))
            self.asked.clear()
            self.later(quiet - 4)
            await self.machines()
            self.assertNotIn('dual-5090', self.asked)
            self.later(4)
            for _ in range(5): self.assertFalse((await self.machines())['dual-5090']['online'])
            self.assertEqual(self.asked.count('dual-5090'), 1)
        self.packets.assert_not_called()

    async def test_a_lan_client_alone_keeps_the_readings_fresh_at_the_servers_own_pace(self):
        self.assertFalse(self.deck.watched())  # No owner page is open.
        self.idle()
        first = await self.machines()
        await self.settled()
        for _ in range(20): await self.machines()
        self.assertEqual(sorted(self.asked), sorted(self.hosts))
        self.asked.clear()
        self.readings['worker'] = {**self.readings['worker'], 'powerWatts': 12.0}
        self.readings['m3-ultra'] = {**self.readings['m3-ultra'], 'powerWatts': 150.0}
        self.later(9)
        await self.machines()
        self.assertEqual(self.asked, [])
        self.later(6.5)
        for _ in range(5): await self.machines()
        await self.settled()
        self.assertEqual(sorted(self.asked), ['head', 'm3-ultra', 'spark-3', 'spark-4', 'worker'])
        rows = await self.machines()
        self.assertEqual((rows['worker']['powerWatts'], rows['m3-ultra']['powerWatts']), (12.0, 150.0))
        self.assertGreater(rows['worker']['readAt'], first['worker']['readAt'])
        s.RT.requests['one'] = {'model': MODEL, 'machine': 'head'}  # Once a request runs the readings follow it.
        self.asked.clear()
        self.later(3.5)
        await self.machines(); await self.settled()
        self.assertEqual(sorted(self.asked), ['head', 'm3-ultra', 'spark-3', 'spark-4', 'worker'])
        s.RT.requests.clear()  # The power still falls for a moment after it.
        self.asked.clear()
        self.later(3.5)
        await self.machines(); await self.settled()
        self.assertEqual(sorted(self.asked), ['head', 'm3-ultra', 'spark-3', 'spark-4', 'worker'])
        self.later(9)
        await self.machines(); await self.settled()
        self.asked.clear()
        self.later(5)
        await self.machines()
        self.assertEqual(self.asked, [])

    async def test_a_gpu_at_work_for_a_client_of_its_own_is_followed_too(self):
        self.idle()
        await self.machines(); await self.settled()
        self.readings['spark-3'] = {**self.readings['spark-3'], 'gpuUtilization': 97.0}
        self.later(16)
        await self.machines(); await self.settled()
        self.asked.clear()
        self.later(3.5)
        await self.machines(); await self.settled()
        self.assertEqual(sorted(self.asked), ['head', 'spark-3', 'spark-4', 'worker'])  # The Mac, idle, is left alone.
        s.RT.requests.clear()

    async def test_each_model_says_where_it_runs_and_what_it_needs_there(self):
        rows = {m['id']: m for m in (await self.lan.get('/ownlight/models')).json()['models']}
        await support.read_fleet()
        s.RT.catalog_at = 0
        rows = {m['id']: m for m in (await self.lan.get('/ownlight/models')).json()['models']}
        self.assertEqual({i: (m['machine'], m['machineName'], m['machines'], m['memoryGiB']) for i, m in rows.items()},
                         {WIDE: ('head', '4 DGX Sparks', ['head', 'worker', 'spark-3', 'spark-4'], 28.0), MODEL: ('head', 'DGX Spark pair', ['head', 'worker'], 105.0),
                          SINGLE: ('head', 'DGX Spark 1', ['head'], 80.0), ON_MAC: ('m3-ultra', 'Mac Studio M3 Ultra', ['m3-ultra'], 28.0)})
        # A released Ownlight reads these and skips what it does not know.
        self.assertLessEqual({'id', 'name', 'machine', 'machineName', 'status', 'context', 'defaults', 'capabilities', 'typicalLoadSeconds', 'addedAt',
                              'addedFrom', 'lastLoadedAt', 'recentLoads'}, set(rows[MODEL]))
        self.sleeping.set()  # The owner's state waits for a machine's first reading.
        with patch.object(self.deck, 'disk_state', AsyncMock(return_value=[])): state = await self.deck.state()
        self.assertEqual({m['id']: m['machines'] for m in state['models']}, {i: m['machines'] for i, m in rows.items()})

    async def test_average_speeds_are_tokens_over_time_and_left_out_when_never_measured(self):
        with self.deck.db.connect() as db:
            for tokens, ms in ((3000, 1000), (1000, 3000)):
                add_usage(db, {'model': WIDE, 'startedAt': time.time() - tokens * 10, 'decodeTokenSum': 100, 'decodeMsSum': 4000, 'prefillTokenSum': tokens, 'prefillMsSum': ms}, 'api')
            add_usage(db, {'model': SINGLE, 'startedAt': time.time(), 'decodeTokenSum': 90, 'decodeMsSum': 3000, 'prefillTokenSum': 0, 'prefillMsSum': 0}, 'api')
        self.sleeping.set()
        with patch.object(self.deck, 'disk_state', AsyncMock(return_value=[])): state = await self.deck.state()
        for models in ((await self.lan.get('/ownlight/models')).json()['models'], state['models']):
            rows = {m['id']: {k: v for k, v in m.items() if k.startswith('average')} for m in models}
            self.assertEqual((rows[WIDE], rows[SINGLE], rows[MODEL]), ({'averagePrefillTps': 1000.0, 'averageDecodeTps': 25.0}, {'averageDecodeTps': 30.0}, {}))


if __name__ == '__main__':
    unittest.main()
