"""Many made-up fleets and orders of events: loads, answers to the memory question, requests, unloads, programs that take
memory, machines that fall silent, runtimes that fail. A few rules must hold through all of it.

DECK_FLEETS=5000 tries more fleets, DECK_SEED=17 one of them, with what happened."""
import asyncio
import heapq
import itertools
import json
import os
import random
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

import support
from support import s, Conflict
from model_deck_server import fleetview
from model_deck_server.residency import MemoryChoice
from test_residency import FOURTH, THIRD

TOTAL = {'head': 121.7, 'worker': 121.7, 'spark-3': 121.7, 'spark-4': 121.7, 'm3-ultra': 256.0}


class JumpingClock(asyncio.SelectorEventLoop):
    """A loop that goes to its next timer instead of waiting for it, unless a thread is at work."""
    def __init__(self):
        super().__init__()
        self.at, self.threads = 1_800_000_000.0, 0
        self._clock_resolution = 1e-6  # The system's is too fine to add to a time of this size.

    def time(self):
        return self.at

    def run_in_executor(self, executor, func, *args):
        self.threads += 1
        future = super().run_in_executor(executor, func, *args)
        future.add_done_callback(lambda _: setattr(self, 'threads', self.threads - 1))
        return future

    def _run_once(self):
        while self._scheduled and self._scheduled[0]._cancelled:
            heapq.heappop(self._scheduled)._scheduled = False
            self._timer_cancelled_count -= 1
        if not self._ready and self._scheduled and not self.threads:
            self.at = max(self.at, self._scheduled[0]._when)
        super()._run_once()


class World:
    def __init__(self, seed, root):
        self.random = r = random.Random(seed)
        self.said, self.broken = [], []
        sparks = [support.HEAD, support.PARTNER, THIRD, FOURTH][:r.choice((1, 2, 4))]
        macs = [support.MAC][:r.randint(0, 1)]
        support.configure(root, machines=sparks + macs, groups=[support.PAIR] if len(sparks) > 1 else [], resident=True)
        self.machines = [m['id'] for m in sparks + macs]
        self.other = {m: r.uniform(4.5, 9) for m in self.machines}
        # Exact: every model holds what its profile says, and nothing else moves or fails. Steady: only the first is not so.
        self.kind = r.choice(('exact', 'steady', 'wild', 'wild'))
        self.exact, self.steady = self.kind == 'exact', self.kind != 'wild'
        self.models = {}
        for n in range(r.randint(3, 8)):
            machine = 'm3-ultra' if macs and r.random() < .35 else 'head'
            nodes = 1 if machine != 'head' else r.choice([n for n in (1, 1, 2, 4) if n <= len(sparks)])
            need = round(r.uniform(12, 108 if machine == 'head' else 235), r.randint(0, 2))
            # Now and then one that fits only a machine with nothing else on it, by a hair.
            if r.random() < .15: need = TOTAL[machine] - max(self.other[m['id']] for m in (macs if machine != 'head' else sparks[:nodes])) - r.uniform(.001, .06)
            self.models[f'deck-{n:016x}'] = SimpleNamespace(
                machine=machine, nodes=nodes, need=need, holds=need if self.exact else need * r.uniform(.6, 1.19),
                seconds=r.uniform(1, 400), fault=None if self.steady or r.random() < .7 else r.choice(('start', 'first', 'warming', 'never', 'mute')),
                late=0 if self.steady else r.choice((0, 0, r.uniform(0, 12))))
        self.running, self.lingering, self.silent = {}, Counter(), set()
        self.consents, self.answering, self.starts = {}, Counter(), Counter()

    def say(self, *words):
        self.said.append(f'{asyncio.get_running_loop().at - 1_800_000_000:7.1f}  ' + ' '.join(map(str, words)))

    def broke(self, *words):
        self.say('BROKEN', *words)
        self.broken.append(' '.join(map(str, words)))

    def on(self, ident):
        model = self.models[ident]
        return [model.machine] if model.machine != 'head' else [m['id'] for m in s.FLEET.sparks[:model.nodes]]

    def free(self, machine):
        held = sum(self.models[m].holds for m in [*self.running, *self.lingering.elements()] if machine in self.on(m))
        return max(0.0, TOTAL[machine] - self.other[machine] - held)

    # ---------- The machines ----------
    async def upstream(self, request):
        machine = 'head' if request.url.host == httpx.URL(s.LLAMA).host else 'm3-ultra'
        path = request.url.path
        if path == '/api/ps': return httpx.Response(200, json={'models': []})
        await asyncio.sleep(.002)
        if machine in self.silent: raise self.random.choice((httpx.ConnectError, httpx.ReadTimeout))('No answer.')
        here = [m for m, model in self.models.items() if model.machine == machine]
        if path == '/running':
            return httpx.Response(200, json={'running': [{'model': m, 'state': self.running[m], 'cmd': 'serve ' + m} for m in here if m in self.running]})
        if path == '/v1/models':
            value = lambda m: {'ready': 'loaded', None: 'unloaded'}.get(self.running.get(m), 'loading')
            return httpx.Response(200, json={'data': [{'id': m, 'name': m, 'status': {'value': value(m)}} for m in here]})
        if path.startswith('/api/models/unload/'): return await self.stop(path.rpartition('/')[2])
        if path == '/api/models/unload':
            for m in [m for m in here if m in self.running]: await self.stop(m)
            return httpx.Response(200, text='OK')
        ident = json.loads(request.content)['model'] if path == '/v1/chat/completions' else path.split('/')[2]
        if ident not in self.running:
            if not await self.start(ident): return httpx.Response(500, text='upstream command exited prematurely')
        if path != '/v1/chat/completions': return httpx.Response(200, json={'data': [{'id': ident}]})
        model = self.models[ident]
        if model.fault == 'first':
            self.running.pop(ident, None)
            return httpx.Response(502, text='')
        if model.fault == 'mute': await asyncio.sleep(1e6)
        if model.fault == 'never' or model.fault == 'warming' and self.random.random() < .8:
            return httpx.Response(503, json={'error': 'Loading model'})
        return httpx.Response(200, json={'choices': []})

    async def start(self, ident):
        model = self.models[ident]
        self.starts[ident] += 1
        self.say('starts', ident, {m: round(self.free(m), 2) for m in self.on(ident)}, 'needs', model.need)
        if not any(ident == wanted for wanted, _ in self.consents.values()): self.broke('nobody asked for', ident)
        for machine in self.on(ident):
            # Another program may take memory between the reading and the start.
            if self.steady and self.free(machine) < model.need: self.broke(ident, 'starts on', machine, 'with', self.free(machine), 'GiB free and needs', model.need)
        self.running[ident] = 'starting'
        await asyncio.sleep(model.seconds)
        if model.fault == 'start' or self.running.get(ident) != 'starting':
            self.running.pop(ident, None)
            return False
        self.running[ident] = 'ready'
        return True

    async def stop(self, ident):
        self.say('stops', ident)
        if not any(ident in may for _, may in self.consents.values()): self.broke(ident, 'was unloaded and nobody agreed to it')
        if self.answering[ident]: self.broke(ident, 'was unloaded while it answered')
        if self.running.get(ident) == 'ready': self.running[ident] = 'stopping'
        await asyncio.sleep(self.random.uniform(.05, 1.5))
        if self.running.pop(ident, None) and self.models[ident].late:
            self.lingering[ident] += 1
            asyncio.get_running_loop().call_later(self.models[ident].late, lambda: self.lingering.subtract([ident]))
        return httpx.Response(200, text='OK')

    async def command(self, *args, **kwargs):
        machine = next(m['id'] for m in s.FLEET.partners if m['ssh'] in args)
        await asyncio.sleep(.05)
        if machine in self.silent: raise Conflict('The machine operation failed. Check the runtime and retry.')
        return json.dumps([self.free(machine), TOTAL[machine]])

    async def helper(self, machine, action, *args, **kwargs):
        await asyncio.sleep(.05)
        if machine in self.silent: raise Conflict('Mac Studio M3 Ultra did not answer.')
        return {'online': True, 'memoryAvailableGiB': self.free(machine), 'memoryTotalGiB': TOTAL[machine]}

    # ---------- The people ----------
    def question(self, plan):
        """The rules for what the question says: enough, never more than needed, and nothing when nothing would do."""
        ident = plan['model']
        labels = {m['label']: m['id'] for m in s.FLEET.machines}
        short = {labels[m['name']]: m['neededGiB'] for m in plan['machines'] if m['neededGiB'] > 0}
        offered = [m['id'] for m in plan['models']]
        self.say('question for', ident, {m: round(g, 3) for m, g in short.items()}, 'offers', {m: self.models[m].need for m in offered}, 'suggests', plan['suggested'])
        if not set(plan['suggested']) <= set(offered): self.broke('a suggestion that is not offered', plan['suggested'])
        def enough(chosen):
            return all(sum(self.models[m].holds for m in chosen if machine in self.on(m)) >= gib - 1e-6 for machine, gib in short.items())
        plan['enough'] = enough
        if not self.exact: return
        if plan['suggested'] and not enough(plan['suggested']): self.broke('the suggestion is not enough', plan['suggested'])
        if not plan['suggested'] and enough(offered): self.broke('nothing is suggested though', offered, 'would do')
        for n in range(1, len(plan['suggested'])):
            if fewer := next((c for c in itertools.combinations(offered, n) if enough(c)), None): self.broke('fewer would do', fewer, plan['suggested'])

    def answer(self, plan):
        r, offered = self.random, [m['id'] for m in plan['models']]
        chosen = r.choice((plan['suggested'], plan['suggested'], plan['suggested'], offered, r.sample(offered, r.randint(1, len(offered))), None))
        return {'token': plan['token'], 'models': chosen} if chosen else None

    async def control(self, kind, ident, agreed=(), enough=False, **data):
        turn = object()
        self.consents[turn] = (ident if kind == 'load' else None, {ident, *agreed})
        try:
            operation = await self.deck.start_control(kind, {'model': ident, **data})
            while operation['status'] == 'running': await asyncio.sleep(.5)
            self.say(kind, ident, operation['status'], operation['error'] or '')
            if self.exact and enough and operation['status'] != 'completed' and 'did not free enough' in (operation['error'] or ''):
                self.broke('the agreed models were not enough for', ident)
            if operation['status'] == 'completed' and not self.silent and (self.running.get(ident) == 'ready') != (kind == 'load') and not self.others_at_work(turn):
                self.broke(kind, ident, 'completed, and it is', self.running.get(ident))
        except MemoryChoice as question:
            self.question(question.memory_choice)
            return question.memory_choice
        except (Conflict, httpx.HTTPError) as refused:
            self.say(kind, ident, 'refused:', refused)
        finally:
            del self.consents[turn]

    def others_at_work(self, turn):
        return any(other is not turn for other in self.consents)

    async def person_loads(self, ident):
        plan = await self.control('load', ident)
        for _ in range(3):
            if not plan or not (choice := self.answer(plan)): return
            await asyncio.sleep(self.random.choice((0, 3, 40, 400)))
            self.say('answers', choice['models'])
            plan = await self.control('load', ident, choice['models'], plan['enough'](choice['models']), unloadChoice=choice)

    async def person_unloads(self, ident):
        await self.control('unload', ident)

    async def app_asks(self, ident):
        turn, admitted = object(), None
        self.consents[turn] = (ident, {ident})
        try:
            admitted, deadline = await s.enter_request(ident, wait=self.random.random() < .5)
            await self.deck.ensure_resident(ident, deadline, admitted)
            s.RT.requests[admitted]['cold'] = False
            self.answering[ident] += 1
            began = self.starts[ident]
            self.say('answers a request:', ident)
            await asyncio.sleep(self.random.uniform(1, 200))
            self.answering[ident] -= 1
            if self.running.get(ident) != 'ready' or self.starts[ident] != began: self.broke(ident, 'did not last its request')
        except MemoryChoice as question: self.question(question.memory_choice)
        except (Conflict, httpx.HTTPError) as refused: self.say('a request for', ident, 'refused:', refused)
        finally:
            if admitted: await s.finish_request(admitted)
            del self.consents[turn]

    async def app_hangs_up(self, ident):
        with_it = asyncio.create_task(self.app_asks(ident))
        await asyncio.sleep(self.random.uniform(0, 60))
        if not self.answering[ident]: with_it.cancel()
        await asyncio.gather(with_it, return_exceptions=True)

    async def program_moves(self, ident):
        machine = self.random.choice(self.machines)
        self.other[machine] = self.random.uniform(3, 40)
        self.say('other programs on', machine, 'hold', round(self.other[machine], 1))

    async def machine_sleeps(self, ident):
        machine = self.random.choice(self.machines[1:] or ['head'])
        self.silent.add(machine)
        self.say(machine, 'falls silent')
        await asyncio.sleep(self.random.uniform(1, 90))
        self.silent.discard(machine)
        self.say(machine, 'answers again')

    async def live(self):
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(self.upstream))
        self.deck = s.RT.deck = s.deck_runtime()
        for ident, model in self.models.items():
            self.deck.db.put('profiles', ident, {'id': ident, 'name': ident, 'engine': 'mlx' if model.machine != 'head' else 'vllm', 'machine': model.machine, 'artifactId': None,
                                                 'profile': {'context': 8192, 'nodes': model.nodes, 'memoryGiB': model.need, 'format': 'FP8'}})
        with patch.object(self.deck, 'command', side_effect=self.command), patch.object(self.deck, 'machine_helper', side_effect=self.helper):
            s.note_free([{'id': m, 'memoryAvailableGiB': self.free(m)} for m in self.machines if m != 'm3-ultra'])
            does = [self.person_loads] * 5 + [self.app_asks] * 3 + [self.person_unloads] * 2
            if not self.steady: does += [self.app_hangs_up, self.program_moves, self.machine_sleeps]
            under_way = set()
            for _ in range(self.random.randint(5, 14)):
                for _ in range(self.random.choice((1, 1, 1, 2, 3))):
                    under_way.add(asyncio.create_task(self.random.choice(does)(self.random.choice(list(self.models)))))
                await asyncio.sleep(self.random.choice((0, .2, 5, 600)))
            limit = 2 * s.LOAD_TIMEOUT + 14 * (s.LOAD_TIMEOUT + 600)
            done, stuck = await asyncio.wait(under_way, timeout=limit)
            for task in done: task.result()
            if stuck: self.broke(len(stuck), 'things never ended', s.RT.requests)
            await self.rest()
            await self.deck.close()
        await s.RT.http.aclose()

    async def rest(self):
        """What is left when everything has ended."""
        if s.RT.load or s.RT.requests: self.broke('left behind:', s.RT.load, s.RT.requests)
        if running := [o for o in self.deck.operations.values() if o['status'] == 'running']: self.broke('still running:', running)
        markers = [s.DB.setting(key, '') for key in ('deck.control-pending', 'deck.residency-pending')]
        if any(markers): self.broke('markers left', markers, s.quarantined())
        if s.quarantined() and self.steady: self.broke('locked', s.quarantined())
        if s.quarantined() or s.DB.setting('quarantine') == '1':
            self.say('recovers', s.quarantined())
            self.consents['recovery'] = (None, set(self.models))
            with patch.object(s, 'settle_memory', AsyncMock(return_value=True)): await s.resume_recovery()
            if s.quarantined(): self.broke('stays locked', s.quarantined())
        # A machine that was silent is asked again after at most this long.
        for _ in range(int(fleetview.BACKOFF_MAX // 6) + 2):
            await s.launch_models()
            await asyncio.sleep(6)
        listed = {m['id']: m['status'] for m in await s.launch_models()}
        for ident in self.models:
            truth = {'ready': 'loaded', None: 'unloaded'}.get(self.running.get(ident), 'loading')
            if listed.get(ident) != truth and not (listed.get(ident) == 'failed' and truth == 'unloaded'): self.broke(ident, 'is', truth, 'and listed as', listed.get(ident))
        if starting := {m: state for m, state in self.running.items() if state != 'ready'}: self.broke('still', starting)


class MemoryRules(unittest.TestCase):
    def live(self, seed):
        with tempfile.TemporaryDirectory() as root, asyncio.Runner(loop_factory=JumpingClock) as runner:
            clock = runner.get_loop().time
            with patch.object(time, 'time', clock), patch.object(time, 'monotonic', clock):
                world = World(seed, Path(root).resolve())
                with patch.object(s, 'RT', s.Runtime()), patch.object(s, 'telemetry', AsyncMock(return_value=[])), \
                        patch.object(s, 'model_memory', lambda kind: (world.free('head'), TOTAL['head'])), \
                        patch.object(s, 'read_machine', AsyncMock(return_value={'online': True})):
                    runner.run(world.live())
            return world

    def test_the_rules_hold_for_every_fleet_and_order(self):
        chosen = os.environ.get('DECK_SEED')
        for seed in [int(chosen)] if chosen else range(int(os.environ.get('DECK_FLEETS', '40'))):
            world = self.live(seed)
            if chosen: print('\n'.join(world.said))
            with self.subTest(seed): self.assertEqual(world.broken, [], '\n'.join(['', *world.said]))


if __name__ == '__main__':
    unittest.main()
