"""Model residency: several models stay loaded while each machine's admission lane stays the authority."""
import asyncio
import contextlib
import itertools
import json
import math
import shlex
import secrets
import time
from urllib.parse import quote

import httpx

from .capabilities import gguf_metadata
from helpers.deck_transfer import inside
from .store import Conflict


class Unreached(Conflict):
    """An unload whose machine refused the connection: its runtime was never asked, so nothing changed."""

class Answering(Conflict):
    """A load or unload refused because a request is running on its machine."""


HOST_RESERVE_GIB = 4.0
# How long a machine may stay silent after an unload before it is locked. A request-driven eviction's deadline is
# hours away, and while it waits no other model loads anywhere.
UNLOAD_READ_SECONDS = 30
# How long an unloaded model's memory may take to come back before another selected model is unloaded for it. A
# launcher across several Sparks stops the ones it reaches over SSH, and those free theirs after the model is gone here.
SETTLE_SECONDS, SPARKS_SETTLE_SECONDS = 4, 30
# How long a load waits for that before it is answered. Ownlight ends the call that asks for it after 20 seconds.
RECLAIM_SECONDS = 15
# How long a model that passed llama-swap's check may take for its first answer.
FIRST_ANSWER_SECONDS = 300
UNLOADED_EARLY = 'This model was unloaded before its first answer.'
# How far past its estimate a loaded model may be measured. Beyond that the memory is some other program's.
OVER_ESTIMATE = 1.2
MEMORY = ("import json,pathlib;m={l.split()[0]:int(l.split()[1])/1048576 for l in pathlib.Path('/proc/meminfo').read_text().splitlines() "
          "if l.startswith(('MemTotal:','MemAvailable:'))};print(json.dumps([m['MemAvailable:'],m['MemTotal:']]))")


def memory_reserve(profile, catalog, card=False):
    """Memory a loaded model must leave free on its machine: a catalog model may name its own, NInfer keeps GPU
    headroom in its allocator and has host RAM checked separately, a runtime on a PC head's graphics card
    leaves one GiB for the desktop, and every other runtime keeps four GiB."""
    reserve = catalog.get(profile.get('id'), {}).get('memoryReserveGiB')
    if reserve is not None:
        return reserve
    return 1.0 if card or 'ninferDevice' in profile else HOST_RESERVE_GIB


def make_room(short, models, holds):
    """The fewest of these models that free what each machine is short of, idle ones first, then the least memory
    freed; none when all of them together would not. Beyond 12 models the search stops at its best so far."""
    def fits(chosen):
        return all(sum(m['estimatedGiB'] for m in chosen if machine in holds[m['id']]) >= gib for machine, gib in short.items())

    def rank(chosen):
        return len(chosen), sum(m['active'] > 0 for m in chosen), sum(m['estimatedGiB'] * len(holds[m['id']]) for m in chosen)
    if not fits(models): return []
    best = sorted(models, key=lambda m: rank([m]))
    for model in list(best):
        if fits(rest := [m for m in best if m is not model]): best = rest
    sizes = (itertools.combinations(models, n) for n in range(1, len(best) + 1))
    best = min((c for c in [best, *itertools.islice(itertools.chain.from_iterable(sizes), 4096)] if fits(c)), key=rank)
    return [m['id'] for m in models if m in best]


def joined(names):
    return ', '.join(names[:-1]) + ' and ' + names[-1] if names[1:] else names[0]


class MemoryChoice(Conflict):
    def __init__(self, plan):
        super().__init__('Choose which loaded models to unload, then try again.')
        self.memory_choice = plan


class WouldUnload(Conflict):
    """A change refused because the runtime that restarts with it would stop loaded models. Agreeing takes all their ids."""
    def __init__(self, words, models):
        super().__init__(words)
        self.unloads = models


class ResidentModels:
    unanswered = None  # The model whose first answer a load waits for, and the task that asks it.

    @property
    def resident_models(self):
        return self.s.SETTINGS['residentModels']

    def touch_resident(self, model):
        if self.resident_models and model:
            self.db.put('settings', 'resident:' + model, {'lastUsed': time.time()})

    def on_card(self, machine):
        """Whether a machine is a PC head, whose models live on a graphics card and not in memory the system shares."""
        return machine == 'head' and self.s.FLEET.head['kind'] == 'linux-pc'

    def resident_requirement(self, model):
        """Qualified budgets include context/runtime headroom; GGUF adds KV sizing.

        Unknown GGUF layouts keep the existing conservative single-model lane.
        A small file alone is never taken as evidence of a small context cache.
        """
        row = self.db.get('profiles', model)
        card = self.on_card((row or {}).get('machine', 'head'))
        need = max(0 if card else 12.0, self.s.memory_need(model))
        # A model the owner registered has no download to read, and its row names what it needs.
        if not row or row.get('sourceModel') or not row.get('artifactId') or row['engine'] != 'llama.cpp':
            return need
        artifact = self.db.get('artifacts', row.get('artifactId', ''))
        try:
            first = next(f['name'] for f in artifact['files'] if f['name'].endswith('.gguf') and 'mmproj' not in f['name'].lower())
            # A model that lives only on Macs or PCs is read from its metadata mirror on the head.
            meta = gguf_metadata(inside(inside(self.metadata_root(artifact), artifact['id']), first))
            arch = meta['general.architecture']
            def number(key):
                value = meta[arch + '.' + key]
                if type(value) is not int or not 0 < value < 1000000:
                    raise ValueError('Invalid memory metadata')
                return value
            layers = number('block_count')
            heads = number('attention.head_count')
            kv_heads = number('attention.head_count_kv')
            width = number('embedding_length') // heads
            key_width = meta.get(arch + '.attention.key_length', width)
            value_width = meta.get(arch + '.attention.value_length', width)
            if any(type(v) is not int or not 0 < v < 1000000 for v in (key_width, value_width)):
                raise ValueError('Invalid attention dimensions')
            # CPU uses f16; GPU profiles use q8_0, including block overhead.
            element_bytes = 2 if row.get('cpu') else 1.0625
            cache = layers * kv_heads * (key_width + value_width) * row['profile']['context'] * element_bytes / 1024**3
            weights = artifact['total'] / 1024**3
            # Unified memory also holds the operating system; a graphics card only needs room for llama.cpp's buffers.
            return max(need, weights * 1.15 + cache * 1.2 + (1.5 if card else 12))
        except (OSError, ValueError, KeyError, TypeError, StopIteration, ZeroDivisionError):
            # The model's own machine's budget; a PC declares none, so its profile's estimate stands.
            budget = self.s.FLEET.by_id[row.get('machine', 'head')]['memory'].get('budgetGiB')
            return max(need, budget) if budget else need

    def listed_requirement(self, model):
        """resident_requirement for the listings, which are asked for every few seconds: a GGUF's header is read again
        only after a profile or download changed."""
        version = self.db.version('profiles', 'artifacts')
        kept = self.requirements.get(model)
        if not kept or kept[0] != version:
            kept = self.requirements[model] = (version, self.resident_requirement(model))
        return kept[1]

    async def spark_memory(self, spark):
        """GiB free and installed on one Spark, read now, or None when it does not answer in time."""
        if spark is self.s.FLEET.head: return self.s.model_memory(spark['kind']) or ()
        try:
            return tuple(json.loads(await self.command('ssh', '-oBatchMode=yes', '-oConnectTimeout=4', spark['ssh'],
                                                       'python3 -c ' + shlex.quote(MEMORY), timeout=8)))
        except (Conflict, OSError, ValueError, TypeError):
            return None

    async def resident_memory(self, nodes):
        """Fresh, bounded per-node memory; never use the telemetry cache to admit."""
        if reason := self.s.FLEET.too_many({'nodes': nodes}): raise Conflict(reason)
        sparks = self.s.FLEET.sparks[:nodes]
        values = await asyncio.gather(*(self.spark_memory(m) for m in sparks))
        if silent := [m['label'] for m, v in zip(sparks, values) if v is None]:
            raise Conflict(f"{' and '.join(silent)} did not answer, so its free memory is unknown. Check that it is on and connected, then try again."
                           if len(silent) == 1 else
                           f"{' and '.join(silent)} did not answer, so their free memory is unknown. Check that they are on and connected, then try again.")
        if any(len(v) != 2 or any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 for n in v) for v in values):
            raise Conflict('Available model memory could not be verified.')
        return values

    def resident_admission(self, ident):
        """A load or unload needs its own machine to itself and no other load anywhere; the other machines keep serving."""
        entries = self.s.RT.requests
        own = entries.get(ident)
        if not own:
            raise Conflict('Model residency requires admission.')
        self.s.assert_lane(own.get('machine', 'head'))
        beside = [v for v in self.s.lane_entries(own.get('machine', 'head'), exclude=ident).values() if not v.get('queued')]
        elsewhere = [v for k, v in entries.items() if k != ident and not v.get('queued') and (v.get('cold') or v.get('deckControl'))]
        if elsewhere: raise Conflict('Another model is loading or a model operation is running. Wait for it to finish, then try again.')
        if beside: raise Answering(self.answering_words(own.get('machine', 'head'), exclude=ident))
        if own.get('cancelRequested'):
            raise Conflict('Cancellation is in progress.')

    def answering(self, model):
        """How many requests this model is answering now."""
        return sum(v.get('model') == model and not v.get('queued') and not v.get('deckControl')
                   for v in self.s.lane_entries(self.s.lane_of(self.s.machine_of(model))).values())

    def answering_words(self, lane, exclude=None):
        """Why nothing can be loaded or unloaded on this lane now: which models hold it, and what to do."""
        entries = list(self.s.lane_entries(lane, exclude=exclude).values())
        running = [v for v in entries if not v.get('queued')] or entries
        names = self.model_names(dict.fromkeys(v.get('model', '') for v in running))
        state = 'waiting to answer' if running[0].get('queued') else 'answering'
        many = len(running) > 1
        requests = f'{len(running)} requests' if many else 'a request'
        where, there = (f' on {self.s.machine_name(lane)}', ' there') if lane else ('', '')
        return (f"{joined(names)} {'are' if names[1:] else 'is'} {state} {requests}{where}, "
                f"and no model{there} can be loaded, unloaded or changed until {'they finish' if many else 'it finishes'}. "
                f"Wait for {'them' if many else 'it'} or stop {'them' if many else 'it'}, then try again.")

    def model_names(self, models):
        listed = {m['id']: m['name'] for m in self.s.RT.catalog}
        return [(self.db.get('profiles', m) or {}).get('name') or listed.get(m, m) or 'Another model' for m in models]

    def serving_machine(self, model):
        return self.s.sentence_start(self.s.machine_name(self.s.machine_of(model)))

    async def still_loaded(self, model, deadline=None):
        """Whether model runs now, read from its own machine's llama-swap: admission lists the standalone machines from
        their last answers, which can lag a refresh behind, and an unload must see its machine as it is. A machine that
        stops answering after its unload was asked may still run the model, so it is read again for UNLOAD_READ_SECONDS
        (or until deadline, if sooner) and never read as unloaded."""
        until = time.time() + UNLOAD_READ_SECONDS
        # A second before the deadline, so this refusal, which names the machine, ends the operation and not its timeout.
        if deadline is not None: until = min(deadline - 1, until)
        while True:
            try:
                entries = await self.s.swap_entries(self.s.swap_base(model))
                break
            except (httpx.HTTPError, ValueError):
                if time.time() >= until:
                    raise Conflict(f'{self.serving_machine(model)} did not answer after its unload; its models may still be running.')
                await asyncio.sleep(.25)
        return model in [r.get('model', r.get('id', r.get('model_id', 'unknown'))) if isinstance(r, dict) else str(r) for r in entries]

    async def unload_resident(self, model, deadline, ident):
        self.resident_admission(ident)
        profile = await self.s.require_model(model)
        free = {r['id']: r.get('memoryAvailableGiB') for r in self.s.RT.machines}
        try:
            response = await self.s.RT.http.post(self.s.swap_base(model) + '/api/models/unload/' + quote(model, safe=''),
                                                 timeout=max(1, deadline - time.time()))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise Unreached(f'{self.serving_machine(model)} did not answer, so nothing was unloaded. Check that it is awake, then retry.')
        response.raise_for_status()
        while await self.still_loaded(model, deadline):
            if time.time() >= deadline:
                raise Conflict('The selected model has not finished unloading.')
            await asyncio.sleep(.25)
        self.gives_back(self.machine_ids(profile), free)

    def gives_back(self, machines, free=None):
        """A model just ended on these machines, which had this much free with it. Its memory may return after it is gone
        (reclaimed_memory)."""
        ends = time.time() + (SPARKS_SETTLE_SECONDS if len(machines) > 1 else SETTLE_SECONDS)
        self._freeing = getattr(self, '_freeing', {}) | {m: (ends, (free or {}).get(m)) for m in machines}

    async def stop(self, model):
        """Unload what an operation left half done. It must be gone afterwards."""
        response = await self.s.RT.http.post(self.s.swap_base(model) + '/api/models/unload/' + quote(model, safe=''), timeout=180)
        response.raise_for_status()
        if await self.still_loaded(model): raise RuntimeError('Model still running')
        await self.read_again(self.s.machine_of(model))
        self.gives_back(self.machine_ids(self.s.qualified_profiles().get(model, {})))

    async def ready_now(self, model):
        """Whether the model's own machine lists it as ready at this moment."""
        return any(r.get('model') == model and r.get('state') == 'ready' for r in await self.s.swap_entries(self.s.swap_base(model)))

    async def first_answer(self, model, deadline):
        """Ask a model that was just started for one token. Its runtime may pass llama-swap's check before the weights are in
        memory (SGLang and vLLM list their models, oMLX reads the weights for the first request), and only then is it known
        what the load took and what it leaves free. A refusal is an answer too, from a model that does not chat; False for
        a 500, which says nothing about the load. No other model can be loaded meanwhile, so the wait has its own limit."""
        if self.capabilities(model).get('speech'): return True
        async def ask():
            while True:
                response = await self.s.RT.http.post(self.s.swap_base(model) + '/v1/chat/completions', timeout=None,
                                                     json={'model': model, 'messages': [{'role': 'user', 'content': 'Hi'}], 'max_tokens': 1, 'stream': False})
                if response.status_code != 503: return response
                await asyncio.sleep(1)
        asking = asyncio.create_task(ask())
        self.unanswered = (model, asking)
        try:
            # At least 1 GiB/s for a runtime that reads its weights only now.
            limit = max(FIRST_ANSWER_SECONDS, self.s.memory_need(model))
            ended, _ = await asyncio.wait({asking}, timeout=max(1, min(limit, deadline - 1 - time.time())))
        finally:
            self.unanswered = None
            asking.cancel()
        if not ended: raise Conflict('This model said it was ready but did not answer in time, so it was unloaded. Check its runtime, then try again.')
        if asking.cancelled(): raise Conflict(UNLOADED_EARLY)
        response = asking.result()
        if response.status_code in (502, 504, 507) or not response.is_success and not await self.ready_now(model):
            raise Conflict('This model stopped before its first answer, often because its machine ran out of memory. '
                           'Unload another model or use a smaller context, then try again.')
        return response.status_code != 500

    async def stop_waiting(self, model):
        """A person unloads a model ('' for all) whose first answer is still awaited: its load ends now and unloads it.
        So does the wait of every request for it, or the next in line would load it again. True when nothing else was to
        be unloaded."""
        if not self.unanswered or model not in ('', self.unanswered[0]): return False
        loading, asking = self.unanswered
        requests = self.s.RT.requests
        load = {k for k, v in requests.items() if v.get('model') == loading and not v.get('queued')}
        ended = asking.cancel()
        while True:
            for v in requests.values():
                if v.get('queued') and v['model'] == loading: v['refused'] = UNLOADED_EARLY
            if not load & requests.keys(): return ended and model == loading
            await asyncio.sleep(.1)

    async def machine_memory(self, profile):
        """Fresh memory readings for the machines this profile loads on: a standalone machine by its helper, the Sparks by node count."""
        machine = self.s.FLEET.by_id[profile.get('machine', 'head')]
        if machine['role'] == 'standalone':
            reading = await self.machine_helper(machine['id'], 'telemetry', timeout=10)
            if 'ninferDevice' in profile:
                card = next((c for c in reading.get('gpus', []) if c['index'] == profile['ninferDevice']), None)
                if not card or '5090' not in card.get('name', ''):
                    raise Conflict('The selected RTX 5090 is unavailable. Choose a reported GPU in runtime settings.')
                if reading.get('systemMemoryAvailableGiB', 0) < HOST_RESERVE_GIB:
                    raise Conflict('NInfer needs more free system memory. Reduce its host KV cache or unload another model.')
                values = [(card['memoryTotalGiB'] - card['memoryUsedGiB'], card['memoryTotalGiB'])]
            else:
                values = [(reading.get('memoryAvailableGiB'), reading.get('memoryTotalGiB'))]
            if any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 for n in values[0]):
                raise Conflict('Available model memory could not be verified.')
            return values
        return await self.resident_memory(profile['nodes'])

    async def reclaimed_memory(self, profile, need):
        """machine_memory, read again while a model that just ended there still gives its memory back: the next one must
        not find that memory in use, nor ask for another model's."""
        memory, now = await self.machine_memory(profile), time.time()
        freeing = [getattr(self, '_freeing', {}).get(m, (0, None)) for m in self.machine_ids(profile)]
        until, moved = min(max(ends for ends, _ in freeing), now + RECLAIM_SECONDS), now
        had = [free if was is None else was for (_, was), (free, _) in zip(freeing, memory)]
        while any(free < need for free, _ in memory) and time.time() < until:
            begun = all(free > was + .5 for (ends, _), was, (free, _) in zip(freeing, had, memory) if ends > now)
            if begun and time.time() >= moved + SETTLE_SECONDS: break
            await asyncio.sleep(.5)
            before, memory = memory, await self.machine_memory(profile)
            if any(free > was + .5 for (free, _), (was, _) in zip(memory, before)): moved = time.time()
        return memory

    def held(self, profile, profiles, holds, memory):
        """What each loaded model holds where profile loads, in GiB: its estimate, or what the readings say when that is
        more. An estimate too low by a few GiB would say that unloading everything makes too little room."""
        most = json.loads(self.s.DB.setting('deck.most-free', '{}'))
        estimates = {m: self.resident_requirement(m) for m, p in profiles.items() if not p.get('uncatalogued')}
        over = {}
        for machine, (free, total) in zip(self.machine_ids(profile), memory):
            there = [m for m in profiles if machine in holds[m]]
            if machine in most and there and estimates.keys() >= set(there):
                over[machine] = (min(most[machine], total) - free) / sum(estimates[m] for m in there)
        return {m: gib * min(OVER_ESTIMATE, max(1, min((over[x] for x in holds[m] if x in over), default=1))) for m, gib in estimates.items()}

    def still_short(self, profile, memory, need, covered=()):
        """'<machine> still needs N GiB' for each machine short of need, leaving out the indexes in covered."""
        return '; '.join(f'{name} still needs {need - free:.1f} GiB' for i, (name, (free, _)) in enumerate(zip(self.machine_names(profile), memory))
                         if free < need and i not in covered)

    def machine_ids(self, profile):
        return [m['id'] for m in self.s.FLEET.machines_of(profile)]

    def machine_names(self, profile):
        return [m['label'] for m in self.s.FLEET.machines_of(profile)]

    async def residency_snapshot(self, model, ident):
        # Each machine's llama-swap answers for itself; the other machines' models never compete for this memory.
        entries = await self.s.swap_entries(self.s.swap_base(model))
        if any(r.get('model') == model and r.get('state') == 'ready' for r in entries):
            # A ready model serves requests side by side; only loads and unloads need the machine to themselves.
            profile = await self.s.require_model(model)
            return profile, entries, {model: profile}, [], 0, []
        if self.s.RT.requests.get(ident, {}).get('noAutoLoad'):
            raise Conflict('This model is no longer loaded. Choose Load in the model picker before sending a message.')
        if ident: self.resident_admission(ident)
        profile = await self.s.require_model(model)
        if any(r.get('state') != 'ready' for r in entries):
            raise Conflict('Another model is still starting or stopping. Retry when it is ready.')
        offered = {m['id']: m for m in await self.s.catalog()}
        # A model the machine runs without a Model Deck profile still holds memory, but Model Deck cannot unload it.
        profiles = {r['model']: offered.get(r['model']) or {'id': r['model'], 'name': r['model'], 'nodes': 1, 'machine': profile.get('machine', 'head'), 'uncatalogued': True}
                    for r in entries}
        if 'ninferDevice' in profile:
            reading = await self.machine_helper(profile['machine'], 'telemetry', timeout=10)
            if reading.get('systemMemoryAvailableGiB', 0) < HOST_RESERVE_GIB + profile.get('ninferHostKvMiB', 8192) / 1024:
                raise Conflict('NInfer needs room for its host KV cache. Reduce that cache or unload another model first.')
        need = self.resident_requirement(model)
        memory = await self.reclaimed_memory(profile, need)
        if any(total - memory_reserve(profile, self.s.CATALOG, self.on_card(profile.get('machine', 'head'))) < need for _, total in memory):
            raise Conflict('This context needs too much memory. Use a smaller context or a profile that runs on more Sparks.')
        # What is loaded and how, never when it was last used: every finished request moves that, and a pending choice
        # must survive a busy gateway.
        fingerprint = [(r['model'], r.get('cmd')) for r in entries]
        return profile, entries, profiles, memory, need, sorted(fingerprint)

    async def prepare_resident(self, model, ident, choice=None):
        """Read-only consent check under admission, before saving a chat or loading.

        A short-lived ticket binds the selection to the model and resident snapshot.
        Browser memory estimates never grant physical admission. Without ident, while other requests hold the machine,
        only the question comes of it.
        """
        profile, entries, profiles, memory, need, fingerprint = await self.residency_snapshot(model, ident)
        owned = self.s.RT.requests[ident] if ident else {}
        if model in profiles or all(free >= need for free, _ in memory):
            owned['residentUnload'] = []
            return
        machines = self.machine_ids(profile)
        short = {machine: need - free for machine, (free, _) in zip(machines, memory) if free < need}
        holds = {m: self.machine_ids(p) for m, p in profiles.items()}
        candidates = [r['model'] for r in entries if short.keys() & set(holds[r['model']]) and not profiles[r['model']].get('uncatalogued')]
        if not candidates:
            stray = next((r['model'] for r in entries if profiles[r['model']].get('uncatalogued')), None)
            if stray:
                raise Conflict(f"Loaded model {stray} is not in the Model Deck catalog, so Model Deck cannot unload it. "
                               f"Unload it on {self.s.machine_name(profile.get('machine', 'head'))}, then retry.")
            raise Conflict('Other processes are using the memory this model needs. Free memory or choose a smaller profile.')
        tickets = getattr(self, '_residency_tickets', {})
        self._residency_tickets = tickets = {k:v for k,v in tickets.items() if v['expires'] > time.time()}
        selected = choice.get('models') if isinstance(choice, dict) else None
        ticket = tickets.pop(choice.get('token', ''), None) if isinstance(choice, dict) and isinstance(choice.get('token'), str) else None
        if (ticket and ticket['model'] == model and ticket['fingerprint'] == fingerprint
                and ticket['need'] == need and isinstance(selected, list) and selected
                and all(isinstance(m, str) for m in selected) and len(set(selected)) == len(selected)
                and set(selected) <= set(candidates)):
            # A choice must include a model on each machine that needs memory.
            covered = {i for i, machine in enumerate(machines) if any(machine in holds[m] for m in selected)}
            if all(free >= need or i in covered for i,(free,_) in enumerate(memory)):
                owned['residentUnload'] = list(selected)
                owned['residentSnapshot'] = fingerprint
                return
            raise Conflict(self.still_short(profile, memory, need, covered) + '. Also choose a model that runs there.')
        if len(tickets) >= 100: tickets.pop(next(iter(tickets)))
        token = secrets.token_hex(24)
        tickets[token] = {'expires': time.time() + 300, 'model': model, 'fingerprint': fingerprint, 'need': need}
        held = self.held(profile, profiles, holds, memory)
        models = [{'id': m, 'name': profiles[m].get('name', m), 'nodes': profiles[m]['nodes'], 'machine': profiles[m].get('machine', 'head'),
                   'machines': self.machine_names(profiles[m]), 'active': self.answering(m), 'estimatedGiB': round(held[m], 1)} for m in candidates]
        raise MemoryChoice({'token': token, 'model': model, 'name': profile.get('name', model),
            'requiredGiB': need, 'machines': [{'name': name, 'availableGiB': free, 'neededGiB': max(0, need-free)} for name,(free,_) in zip(self.machine_names(profile), memory)],
            'models': models, 'suggested': make_room(short, [{**m, 'estimatedGiB': held[m['id']]} for m in models], holds)})

    async def ensure_resident(self, model, deadline, ident):
        profile, entries, candidate_profiles, memory, need, fingerprint = await self.residency_snapshot(model, ident)
        if model in candidate_profiles:
            if ident in self.s.RT.requests: self.s.RT.requests[ident]['cold'] = False
            self.touch_resident(model)
            return
        if 'residentUnload' not in self.s.RT.requests[ident]:
            await self.prepare_resident(model, ident)
            profile, entries, candidate_profiles, memory, need, fingerprint = await self.residency_snapshot(model, ident)
        if self.s.RT.requests[ident].get('residentSnapshot', fingerprint) != fingerprint:
            raise Conflict('The loaded models changed. Retry and review what to unload.')
        candidates = list(self.s.RT.requests[ident].pop('residentUnload', []))
        if any(m not in candidate_profiles for m in candidates):
            raise Conflict('The loaded models changed. Choose models to unload again.')
        machines, holds = self.machine_ids(profile), {m: self.machine_ids(candidate_profiles[m]) for m in candidates}
        if any(free < need for free, _ in memory) and not candidates:
            raise Conflict('Available memory changed. Retry and choose models to unload.')
        # The model may have ended since this request was let in beside a job, as one that needs no load.
        self.jobs.refuse(self.s.lane_of(profile.get('machine', 'head')))
        if not self.s.RT.requests[ident].get('deckControl'): self.s.RT.requests[ident]['cold'] = True  # No job takes the card from here on.
        started = False
        unloading = None
        self.s.DB.set_setting('deck.residency-pending', model)
        try:
            # Only the exact selected residents may be stopped, and only where memory is short. No fallback eviction.
            while victim := next((m for m in candidates if any(free < need and machine in holds[m] for machine, (free, _) in zip(machines, memory))), None):
                self.resident_admission(ident)
                unloading = victim
                try:
                    await self.unload_resident(victim, deadline, ident)
                except Unreached:
                    unloading = None  # Never asked, so there is nothing of it to clean up.
                    raise
                unloading = None
                candidates.remove(victim)
                self.s.DB.audit('deck.resident-unloaded-by-choice', detail=victim + ' for ' + model)
                # The targeted unload waits for process exit. Allow delayed kernel
                # reclamation before deciding another idle model must be evicted.
                until = time.time() + (SPARKS_SETTLE_SECONDS if len(holds[victim]) > 1 else SETTLE_SECONDS)
                while True:
                    last = time.time() >= until
                    try:
                        memory = await self.machine_memory(profile)
                    except Conflict:
                        if last: raise  # One missed answer is usually a dropped connection.
                    if last or all(free >= need for free, _ in memory): break
                    if time.time() >= deadline: raise TimeoutError()
                    await asyncio.sleep(.5)
            if any(free < need for free, _ in memory):
                self.s.DB.set_setting('deck.most-free', '{}')  # It may have promised this room.
                raise Conflict(f'The selected models did not free enough memory ({self.still_short(profile, memory, need)}). '
                               'Retry to choose additional models; no other model was unloaded.')
            self.resident_admission(ident)
            self.s.begin_load(model)
            started = True
            response = await self.s.RT.http.get(self.s.swap_base(model) + '/upstream/' + quote(model, safe='') + '/v1/models',
                                                timeout=max(1, deadline - time.time()))
            if not response.is_success or not response.json().get('data'):
                raise Conflict('This model could not start. Check its runtime and context.')
            # From here on a load that somebody pressed holds up nobody but those who wait for this model.
            if self.s.RT.requests[ident].get('deckControl'): self.s.RT.requests[ident]['up'] = True
            answered = await self.first_answer(model, deadline)
            if any(free < memory_reserve(profile, self.s.CATALOG, self.on_card(profile.get('machine', 'head'))) for free, _ in await self.machine_memory(profile)):
                raise Conflict('This model left too little free memory. Use a smaller context.')
            self.s.end_load(model, answered=answered)
            self.touch_resident(model)
            self.s.DB.set_setting('deck.residency-pending', '')
            self.s.RT.requests[ident]['cold'] = False
        except BaseException:
            async def cleanup():
                try:
                    for target in ([unloading] if unloading else []) + ([model] if started else []):
                        # Keep ownership through cleanup even if the request was cancelled.
                        await self.stop(target)
                    self.s.DB.set_setting('deck.residency-pending', '')
                except BaseException:
                    await self.s.quarantine('resident-model-cleanup', self.s.machine_of(model))
            cleanup_task = asyncio.create_task(cleanup())
            while not cleanup_task.done():
                with contextlib.suppress(asyncio.CancelledError): await asyncio.shield(cleanup_task)
            self.s.end_load(record=False)
            raise
