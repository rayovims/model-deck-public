"""Opt-in preparation through the existing scoped fleet controls."""
import asyncio
import re
import time

import httpx

from .workspace import TaskError


def wake_option(data, default=False):
    value = data.get('wakeSleeping', default)
    if type(value) is not bool:
        raise TaskError('Choose whether to wake sleeping computers.')
    return value


def model_computers(fleet, model):
    ident = model.get('machine', 'head')
    ids = [ident]
    if model.get('nodes', 1) > 1:
        group = next((g for g in fleet.get('groups', []) if ident in g['members']), None)
        ids = group['members'] if group else [ident]
    aliases = {'spark-1': 'head', 'spark-2': 'worker'}
    return [m for m in fleet.get('machines', []) if m['id'] in ids or aliases.get(m['id']) in ids]


def asleep(machine):
    return (machine.get('power') or {}).get('state') in ('asleep', 'waking')


def label(machine):
    return machine.get('label') or machine.get('name') or 'The model computer'


def loaded(fleet, model):
    return model['id'] in fleet.get('running', []) and model.get('status') == 'loaded'


class Readiness:
    def __init__(self, controller):
        self.c = controller
        self.lock = asyncio.Lock()
        self.wake_timeout = 150
        self.load_timeout = 900
        self.settle_timeout = 30
        self.interval = 2

    def check(self, fleet, coordinator, workers, wake, eligible=()):
        self.c.check_team(fleet, coordinator, workers, require_loaded=False)
        selected = [coordinator, *workers]
        candidates = set(eligible)
        for model in fleet.get('models', []):
            if model['id'] not in selected:
                continue
            for machine in model_computers(fleet, model):
                if asleep(machine):
                    if not wake:
                        raise TaskError(label(machine) + ' is asleep. Enable “Wake sleeping computers if needed” or wake it in Machines.')
                    if not (machine.get('power') or {}).get('control'):
                        raise TaskError(label(machine) + ' cannot be woken by ' + self.c.product + '. Wake it manually in Machines, then retry.')
                    candidates.add(model['id'])
                elif not machine.get('online', False):
                    raise TaskError(label(machine) + ' is not ready. Check its connection in Machines, then retry.')
            if not loaded(fleet, model) and not (wake and model['id'] in candidates):
                raise TaskError('Load the selected models in Library, then try again.')
        return list(candidates)

    async def post(self, path, body):
        try:
            response = await self.c.http.post(self.c.config['guardUrl'].rstrip('/') + '/bridge/model-deck/' + path,
                headers={'Authorization': 'Bearer ' + self.c.api_key}, json=body)
            data = response.json()
            if not isinstance(data, dict):
                raise TaskError(self.c.unexpected_answer())
            if response.is_error:
                error = data.get('error', {})
                if data.get('memoryChoice') or isinstance(error, dict) and error.get('memoryChoice'):
                    raise TaskError('The selected model needs more memory. Load it in Library and choose which models may be unloaded, then retry.')
                message = error.get('message') if isinstance(error, dict) else error
                raise TaskError(str(message or 'The fleet rejected this operation. Check Machines and Library, then retry.')[:2000])
            return data
        except (httpx.HTTPError, ValueError):
            raise TaskError('The fleet operation could not be confirmed. Check Machines and Library before retrying.')

    def progress(self, row, phase, message):
        if row.get('preparation') != message:
            self.c.save(row, status='running', phase=phase, preparation=message)
            self.c.store.event(row['id'], 'preparation', message)

    async def prepare(self, row):
        selected = [row['coordinator'], *row['workers']]
        fleet = await self.c.fleet()
        eligible = self.check(fleet, row['coordinator'], row['workers'], row.get('wakeSleeping', False), row.get('wakeModels', []))
        models = [m for m in fleet['models'] if m['id'] in selected]
        if all(loaded(fleet, m) and not any(asleep(pc) for pc in model_computers(fleet, m)) for m in models):
            self.c.save(row, preparation='')
            return
        # Serialize preparation across conversations and coding jobs. Inference
        # still runs concurrently, and the server admits every power/load call.
        async with self.lock:
            fleet = await self.c.fleet()
            eligible = self.check(fleet, row['coordinator'], row['workers'], row.get('wakeSleeping', False), row.get('wakeModels', []))
            models = [m for m in fleet['models'] if m['id'] in selected]
            machines = {m['id']: m for model in models for m in model_computers(fleet, model) if asleep(m)}
            for ident, machine in machines.items():
                self.c.check_team(await self.c.fleet(), row['coordinator'], row['workers'], require_loaded=False)
                if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,31}', ident):
                    raise TaskError('This computer has an invalid registry identity. Check Machines.')
                self.progress(row, 'waking', 'Waking ' + label(machine) + '…')
                if (machine.get('power') or {}).get('state') != 'waking':
                    await self.post('machines/' + ident + '/wake', {})
                deadline = time.monotonic() + self.wake_timeout
                while True:
                    fleet = await self.c.fleet()
                    # Until the computer returns, validate the saved selection
                    # and current reservation state. Its live catalog can lag
                    # behind telemetry by a probe; never load a cached entry.
                    self.c.check_team({**fleet, 'models': models}, row['coordinator'], row['workers'], require_loaded=False)
                    current = next((m for m in fleet.get('machines', []) if m['id'] == ident), None)
                    expected = {m['id'] for m in models if ident in [pc['id'] for pc in model_computers(fleet, m)]}
                    live = {m['id'] for m in fleet['models'] if not m.get('sleepingCatalog')}
                    if current and current.get('online') and not asleep(current) and (current.get('power') or {}).get('state') != 'sleeping' and expected <= live:
                        break
                    if time.monotonic() >= deadline or current and (current.get('power') or {}).get('note') and current['power']['state'] == 'asleep':
                        raise TaskError(label(machine) + ' did not wake. Check its power and Wake-on-LAN setting in Machines, then retry.')
                    await asyncio.sleep(self.interval)
            for model_id in selected:
                deadline = time.monotonic() + self.load_timeout
                operation, settled = None, None
                while True:
                    fleet = await self.c.fleet()
                    self.check(fleet, row['coordinator'], row['workers'], row.get('wakeSleeping', False), eligible)
                    model = next(m for m in fleet['models'] if m['id'] == model_id)
                    if loaded(fleet, model):
                        break
                    if model_id not in eligible:
                        raise TaskError('Load the selected models in Library, then retry.')
                    name = model.get('name') or 'the selected model'
                    self.progress(row, 'loading-model', 'Preparing ' + name + ' after waking its computer…')
                    if operation:
                        current = next((op for op in fleet.get('operations', []) if op['id'] == operation), None)
                        if current and current['status'] in ('failed', 'cancelled'):
                            raise TaskError('Model preparation failed. ' + current.get('error', 'Check Library and retry.'))
                        if current and current['status'] == 'completed':
                            # Telemetry can trail the operation by a probe.
                            settled = settled or time.monotonic() + self.settle_timeout
                            if time.monotonic() >= settled:
                                raise TaskError('The load of ' + name + ' finished, but the ' + self.c.product +
                                                ' server does not list it as loaded. Check it in Library, then retry.')
                    elif not fleet.get('loading') and not any(op['status'] in ('queued', 'running') for op in fleet.get('operations', [])):
                        # No unload selection: memory pressure stops here for
                        # the owner to resolve in Library. Never evict a model.
                        if not fleet.get('residentModels'):
                            raise TaskError('Load the selected model in Library, then retry. Automatic preparation requires resident model controls.')
                        result = await self.post('models/load', {'model': model_id})
                        operation = result.get('id')
                        if not operation:
                            raise TaskError('Model loading was not confirmed. Check Library before retrying.')
                    if time.monotonic() >= deadline:
                        raise TaskError('Model preparation timed out. Check its load progress in Library, then retry.')
                    await asyncio.sleep(self.interval)
            self.check(await self.c.fleet(), row['coordinator'], row['workers'], False)
            self.c.save(row, preparation='')
