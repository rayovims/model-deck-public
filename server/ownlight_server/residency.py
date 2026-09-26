"""Model residency: several models stay loaded while each machine's admission lane stays the authority."""
import asyncio
import contextlib
import json
import math
import shlex
import secrets
import time
from urllib.parse import quote

from .capabilities import gguf_metadata
from helpers.deck_transfer import inside
from .store import Conflict

HOST_RESERVE_GIB = 4.0


def memory_reserve(profile, catalog):
    """Memory a loaded model must leave free on its machine: a catalog model may name its own, NInfer keeps GPU
    headroom in its allocator and has host RAM checked separately, and every other runtime keeps four GiB."""
    reserve = catalog.get(profile.get('id'), {}).get('memoryReserveGiB')
    if reserve is not None:
        return reserve
    return 1.0 if 'ninferDevice' in profile else HOST_RESERVE_GIB


class MemoryChoice(Conflict):
    def __init__(self, plan):
        super().__init__('Choose which loaded models to unload, then try again.')
        self.memory_choice = plan


class ResidentModels:
    @property
    def resident_models(self):
        return self.s.SETTINGS['residentModels']

    def touch_resident(self, model):
        if self.resident_models and model:
            self.db.put('settings', 'resident:' + model, {'lastUsed': time.time()})

    def resident_requirement(self, model):
        """Qualified budgets include context/runtime headroom; GGUF adds KV sizing.

        Unknown GGUF layouts keep the existing conservative single-model lane.
        A small file alone is never taken as evidence of a small context cache.
        """
        need = max(12.0, self.s.memory_need(model))
        row = self.db.get('profiles', model)
        if not row or row.get('sourceModel') or row['engine'] != 'llama.cpp':
            return need
        artifact = self.db.get('artifacts', row.get('artifactId', ''))
        try:
            first = next(f['name'] for f in artifact['files'] if f['name'].endswith('.gguf') and 'mmproj' not in f['name'].lower())
            meta = gguf_metadata(inside(inside(self.root, artifact['id']), first))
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
            return max(need, weights * 1.15 + cache * 1.2 + 12)
        except (OSError, ValueError, KeyError, TypeError, StopIteration, ZeroDivisionError):
            return max(need, self.s.FLEET.head['memory']['budgetGiB'])

    async def resident_memory(self, nodes):
        """Fresh, bounded per-node memory; never use the telemetry cache to admit."""
        from pathlib import Path
        total = next(int(l.split()[1]) / 1048576 for l in Path('/proc/meminfo').read_text().splitlines() if l.startswith('MemTotal:'))
        values = [(self.s.available_gib(), total)]
        if nodes == 2:
            partner = self.s.FLEET.partner
            if not partner:
                raise Conflict('This two-Spark profile needs a partner Spark in the machine registry.')
            code = "import json,pathlib;m={l.split()[0]:int(l.split()[1])/1048576 for l in pathlib.Path('/proc/meminfo').read_text().splitlines() if l.startswith(('MemTotal:','MemAvailable:'))};print(json.dumps([m['MemAvailable:'],m['MemTotal:']]))"
            out = await self.command('ssh', '-oBatchMode=yes', '-oConnectTimeout=4', partner['ssh'],
                                     'python3 -c ' + shlex.quote(code), timeout=8)
            values.append(tuple(json.loads(out)))
        if any(len(v) != 2 or any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 for n in v) for v in values):
            raise Conflict('Available model memory could not be verified.')
        return values

    def resident_admission(self, ident):
        """A load or unload needs its own machine to itself and no other load anywhere; the other machines keep serving."""
        self.s.DB.assert_operator()
        entries = self.s.RT.requests
        own = entries.get(ident)
        if not own:
            raise Conflict('Model residency requires admission.')
        beside = [v for v in self.s.lane_entries(own.get('machine', 'head'), exclude=ident).values() if not v.get('queued')]
        elsewhere = [v for k, v in entries.items() if k != ident and not v.get('queued') and (v.get('cold') or v.get('deckControl'))]
        if beside or elsewhere:
            raise Conflict('Model residency requires the machine to itself.')
        if own.get('cancelRequested'):
            raise Conflict('Cancellation is in progress.')

    async def unload_resident(self, model, deadline, ident):
        self.resident_admission(ident)
        await self.s.require_model(model)
        response = await self.s.RT.http.post(self.s.swap_base(model) + '/api/models/unload/' + quote(model, safe=''),
                                             timeout=max(1, deadline - time.time()))
        response.raise_for_status()
        while model in await self.s.running():
            if time.time() >= deadline:
                raise Conflict('The selected model has not finished unloading.')
            await asyncio.sleep(.25)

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

    def machine_names(self, profile):
        fleet = self.s.FLEET
        machine = fleet.by_id[profile.get('machine', 'head')]
        if machine['role'] == 'standalone':
            return [machine['label']]
        return [m['label'] for m in [fleet.head, fleet.partner][:profile['nodes']]]

    async def residency_snapshot(self, model, ident):
        # Each machine's llama-swap answers for itself; the other machines' models never compete for this memory.
        entries = await self.s.swap_entries(self.s.swap_base(model))
        if any(r.get('model') == model and r.get('state') == 'ready' for r in entries):
            # A ready model serves requests side by side; only loads and unloads need the machine to themselves.
            profile = await self.s.require_model(model)
            return profile, entries, {model: profile}, [], 0, []
        self.resident_admission(ident)
        profile = await self.s.require_model(model)
        if any(r.get('state') != 'ready' for r in entries):
            raise Conflict('Another model is still starting or stopping. Retry when it is ready.')
        profiles = {r['model']: await self.s.require_model(r['model']) for r in entries}
        if 'ninferDevice' in profile:
            reading = await self.machine_helper(profile['machine'], 'telemetry', timeout=10)
            if reading.get('systemMemoryAvailableGiB', 0) < HOST_RESERVE_GIB + profile.get('ninferHostKvMiB', 8192) / 1024:
                raise Conflict('NInfer needs room for its host KV cache. Reduce that cache or unload another model first.')
        memory = await self.machine_memory(profile)
        need = self.resident_requirement(model)
        if any(total - memory_reserve(profile, self.s.CATALOG) < need for _, total in memory):
            raise Conflict('This context needs too much memory. Use a smaller context or a qualified two-Spark profile.')
        fingerprint = [(r['model'], r.get('cmd'), (self.db.get('settings', 'resident:' + r['model']) or {}).get('lastUsed')) for r in entries]
        return profile, entries, profiles, memory, need, sorted(fingerprint)

    async def prepare_resident(self, model, ident, choice=None):
        """Read-only consent check under admission, before saving a chat or loading.

        A short-lived ticket binds the selection to the model and resident snapshot.
        Browser memory estimates never grant physical admission.
        """
        profile, entries, profiles, memory, need, fingerprint = await self.residency_snapshot(model, ident)
        owned = self.s.RT.requests[ident]
        if model in profiles or all(free >= need for free, _ in memory):
            owned['residentUnload'] = []
            return
        candidates = [r['model'] for r in entries if memory[0][0] < need or profiles[r['model']]['nodes'] == 2]
        if not candidates:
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
            if all(free >= need or any(profiles[m]['nodes'] > i for m in selected) for i,(free,_) in enumerate(memory)):
                owned['residentUnload'] = list(selected)
                owned['residentSnapshot'] = fingerprint
                return
        if len(tickets) >= 100: tickets.pop(next(iter(tickets)))
        token = secrets.token_hex(24)
        tickets[token] = {'expires': time.time() + 300, 'model': model, 'fingerprint': fingerprint, 'need': need}
        raise MemoryChoice({'token': token, 'model': model, 'name': profile.get('name', model),
            'requiredGiB': need, 'machines': [{'name': name, 'availableGiB': free, 'neededGiB': max(0, need-free)} for name,(free,_) in zip(self.machine_names(profile), memory)],
            'models': [{'id': m, 'name': profiles[m].get('name', m), 'nodes': profiles[m]['nodes'], 'machine': profiles[m].get('machine', 'head'),
                        'estimatedGiB': self.resident_requirement(m)} for m in candidates]})

    async def ensure_resident(self, model, deadline, ident):
        profile, entries, candidate_profiles, memory, need, fingerprint = await self.residency_snapshot(model, ident)
        if model in candidate_profiles:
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
        if any(free < need for free, _ in memory) and not candidates:
            raise Conflict('Available memory changed. Retry and choose models to unload.')
        started = False
        unloading = None
        self.s.DB.set_setting('deck.residency-pending', model)
        try:
            # Only the exact selected residents may be stopped. No fallback eviction.
            while candidates and any(free < need for free, _ in memory):
                self.resident_admission(ident)
                victim = candidates[0]
                unloading = victim
                await self.unload_resident(victim, deadline, ident)
                unloading = None
                candidates.remove(victim)
                self.s.DB.audit('deck.resident-unloaded-by-choice', detail=victim + ' for ' + model)
                # The targeted unload waits for process exit. Allow delayed kernel
                # reclamation before deciding another idle model must be evicted.
                for _ in range(8):
                    memory = await self.machine_memory(profile)
                    if all(free >= need for free, _ in memory): break
                    if time.time() >= deadline: raise TimeoutError()
                    await asyncio.sleep(.5)
            if any(free < need for free, _ in memory):
                raise Conflict('The selected models did not free enough memory. Retry to choose additional models; no other model was unloaded.')
            self.resident_admission(ident)
            self.s.begin_load(model)
            started = True
            response = await self.s.RT.http.get(self.s.swap_base(model) + '/upstream/' + quote(model, safe='') + '/v1/models',
                                                timeout=max(1, deadline - time.time()))
            if not response.is_success or not response.json().get('data'):
                raise Conflict('This model could not start. Check its runtime and context.')
            if any(free < memory_reserve(profile, self.s.CATALOG) for free, _ in await self.machine_memory(profile)):
                raise Conflict('This model left too little free memory. Use a smaller context.')
            self.s.end_load(model)
            self.touch_resident(model)
            self.s.DB.set_setting('deck.residency-pending', '')
        except BaseException:
            async def cleanup():
                try:
                    for target in ([unloading] if unloading else []) + ([model] if started else []):
                        # Keep ownership through cleanup even if the request was cancelled.
                        response = await self.s.RT.http.post(self.s.swap_base(target) + '/api/models/unload/' + quote(target, safe=''), timeout=180)
                        response.raise_for_status()
                        if target in await self.s.running(): raise RuntimeError('Model still running')
                    self.s.DB.set_setting('deck.residency-pending', '')
                except BaseException:
                    await self.s.quarantine('resident-model-cleanup')
            cleanup_task = asyncio.create_task(cleanup())
            while not cleanup_task.done():
                with contextlib.suppress(asyncio.CancelledError): await asyncio.shield(cleanup_task)
            self.s.end_load(record=False)
            raise
