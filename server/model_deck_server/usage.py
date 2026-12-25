"""The usage ledger's owner view: tokens per day, what the same tokens would cost from a cloud provider, and the GPU
energy the machines drew.

Cloud prices come from OpenRouter's public model endpoints, read once a day: the model maker's own endpoint when
OpenRouter lists one, otherwise the price most of its providers charge. Power is each machine's own GPU reading, so it
leaves out the rest of the machine.
"""
import asyncio
import re
import time
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, available_timezones

import httpx

from .state import number, usage_counts, usage_rates
from .store import Conflict

OPENROUTER = 'https://openrouter.ai/api/v1/models/'
CLOUD_ID = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}/[a-z0-9][a-z0-9._:-]{0,95}')
PRICE_AGE = 24 * 3600
POWER_INTERVAL = 15
POWER_GAP = 60  # A longer gap between readings is not counted: the server or a machine was down.
COLUMNS = ('requests', 'input', 'output', 'cached', 'cache_unknown', 'decode_rate_sum', 'decode_rate_count', 'prompt_rate_sum', 'prompt_rate_count')
RATES = ('decode_tokens', 'decode_ms', 'prefill_tokens', 'prefill_ms')
DEFAULTS = {'since': None, 'timeZone': 'UTC', 'electricityCentsPerKwh': None, 'cloudModels': {}}


def per_million(value):
    return round(float(value) * 1_000_000, 6)


def endpoint_price(cloud_id, endpoints):
    """The price to compare against: the maker's own endpoint, or the price most providers charge."""
    def price(e):
        p = e['pricing']
        return (per_million(p['prompt']), per_million(p['completion']), per_million(p.get('input_cache_read') or p['prompt']))
    if not endpoints:
        raise Conflict(f'OpenRouter lists no providers for {cloud_id} right now.')
    author = cloud_id.split('/')[0]
    maker = [e for e in endpoints if (e.get('tag') or '').split('/')[0] == author]
    if maker:
        chosen, basis = price(maker[0]), 'maker'
        provider = maker[0]['provider_name']
    else:
        chosen, _ = Counter(price(e) for e in endpoints).most_common(1)[0]
        basis, provider = 'common', None
    return {'input': chosen[0], 'output': chosen[1], 'cached': chosen[2], 'provider': provider, 'basis': basis}


def cloud_cost(row, price):
    """Dollars for one ledger total at a cloud price: low prices the input whose cache share is unknown as cached,
    high as uncached."""
    uncached = max(0, row['input'] - row['cached'] - row['cache_unknown'])
    known = uncached * price['input'] + row['cached'] * price['cached'] + row['output'] * price['output']
    return ((known + row['cache_unknown'] * price['cached']) / 1e6, (known + row['cache_unknown'] * price['input']) / 1e6)


def rate_sums(row):
    """A ledger row's decode and prefill tokens and milliseconds. An hour counted before the ledger kept them has only
    a sum of per-request rates and carries none: one 2.8 million tok/s lump among 99 replies at 45 makes their mean
    28,528, and time rebuilt from it keeps every range that holds the hour absurd."""
    if row.get('decode_tokens') is not None:
        return {k: row[k] for k in RATES}
    return dict.fromkeys(RATES, 0)


def summed(rows):
    total = dict.fromkeys(COLUMNS + RATES, 0)
    for row in rows:
        for key in COLUMNS:
            total[key] += row[key]
        for key, value in rate_sums(row).items():
            total[key] += value
    return total


def split(rows, key):
    parts = {}
    for row in rows:
        parts.setdefault(key(row), []).append(row)
    return parts


def figures(rows, energy, prices, cloud_models, cents):
    total = summed(rows)
    low = high = 0.0
    priced = unpriced = 0
    for model, own in split(rows, lambda r: r['model']).items():
        part = summed(own)
        price = prices.get(cloud_models.get(model))
        if price:
            a, b = cloud_cost(part, price)
            low, high, priced = low + a, high + b, priced + 1
        else:
            unpriced += part['input'] + part['output']
    joules = sum(e['joules'] for e in energy)
    kwh = joules / 3_600_000
    return {'requests': total['requests'], 'inputTokens': total['input'], 'outputTokens': total['output'],
            'cachedTokens': total['cached'], 'cacheUnknownTokens': total['cache_unknown'],
            'decodeTps': total['decode_tokens'] * 1000 / total['decode_ms'] if total['decode_ms'] else None,
            'promptTps': total['prefill_tokens'] * 1000 / total['prefill_ms'] if total['prefill_ms'] else None,
            'cloudCost': {'low': low, 'high': high} if priced else None, 'unpricedTokens': unpriced,
            'energyKwh': kwh, 'energySeconds': sum(e['seconds'] for e in energy),
            'powerCost': kwh * cents / 100 if cents is not None and energy else None}


def report(rows, energy, settings, prices, names, now, live=(), watts=None):
    """The owner's usage view. rows are ledger rows, live the in-flight requests as (model, client, trace data);
    days follow settings['timeZone']."""
    zone = ZoneInfo(settings['timeZone'])
    hour = int(now) // 3600 * 3600
    rows = rows + [dict(zip(('hour', 'model', 'client', *COLUMNS, *RATES), (hour, model, client, *usage_counts(data), *usage_rates(data))))
                   for model, client, data in live]
    dates = {}

    def day(stamp):
        if stamp not in dates:
            dates[stamp] = datetime.fromtimestamp(stamp, zone).date()
        return dates[stamp]

    today = day(now)
    since = date.fromisoformat(settings['since']) if settings['since'] else None
    cloud_models, cents = settings['cloudModels'], settings['electricityCentsPerKwh']
    # The ledger only grows, so each day and each model takes its own rows and never looks through all of them.
    counted, drawn = split(rows, lambda r: day(r['hour'])), split(energy, lambda e: day(e['hour']))

    def period(keep):
        kept = [r for d, own in counted.items() if keep(d) for r in own]
        result = figures(kept, [e for d, own in drawn.items() if keep(d) for e in own], prices, cloud_models, cents)
        result['byModel'] = sorted(({'model': m, 'name': names.get(m, m), 'cloudModel': cloud_models.get(m), **figures(own, [], prices, cloud_models, cents)}
                                    for m, own in split(kept, lambda r: r['model']).items()), key=lambda r: -(r['inputTokens'] + r['outputTokens']))
        result['byClient'] = sorted(({'client': c, **figures(own, [], prices, cloud_models, cents)}
                                     for c, own in split(kept, lambda r: r['client']).items()), key=lambda r: -(r['inputTokens'] + r['outputTokens']))
        return result

    first = since or today - timedelta(days=29)
    days = [first + timedelta(days=n) for n in range((today - first).days + 1)]
    return {'serverTime': now, 'today': today.isoformat(), 'settings': settings,
            'prices': prices, 'wattsNow': watts,
            'periods': {'today': period(lambda d: d == today),
                        'since': period(lambda d: d >= since) if since else None,
                        'all': period(lambda d: True)},
            'days': [{'date': d.isoformat(), **figures(counted.get(d, []), drawn.get(d, []), prices, cloud_models, cents)} for d in days]}


def validated(current, data):
    """The owner's usage settings with data's changes applied. A null cloud model removes that model's price."""
    result = {**current, 'cloudModels': dict(current['cloudModels'])}
    if 'since' in data:
        since = data['since']
        if since is not None:
            try:
                date.fromisoformat(since)
            except (TypeError, ValueError):
                raise Conflict('Enter the date to count from as YYYY-MM-DD, or leave it empty.')
        result['since'] = since
    if 'timeZone' in data:
        if data['timeZone'] not in available_timezones():
            raise Conflict('Choose a time zone from the IANA list, such as America/New_York.')
        result['timeZone'] = data['timeZone']
    if 'electricityCentsPerKwh' in data:
        cents = data['electricityCentsPerKwh']
        if cents is not None and not (number(cents) and 0 < cents <= 500):
            raise Conflict('Enter the electricity price in cents per kWh, between 0 and 500, or leave it empty.')
        result['electricityCentsPerKwh'] = cents
    for model, cloud in (data.get('cloudModels') or {}).items():
        if not isinstance(model, str) or not 0 < len(model) <= 128:
            raise Conflict('Name the local model by its id.')
        if cloud is None:
            result['cloudModels'].pop(model, None)
        elif not isinstance(cloud, str) or not CLOUD_ID.fullmatch(cloud):
            raise Conflict('Enter the OpenRouter model id, such as z-ai/glm-5.3-flash.')
        else:
            result['cloudModels'][model] = cloud
    if len(result['cloudModels']) > 64:
        raise Conflict('Price at most 64 models.')
    return result


class UsageLedger:
    def usage_settings(self):
        return {**DEFAULTS, **(self.db.get('settings', 'usage') or {})}

    def usage_prices(self):
        return self.db.get('settings', 'usage-prices') or {'checkedAt': None, 'error': None, 'models': {}}

    async def fetch_price(self, cloud_id):
        try:
            response = await self.s.RT.http.get(OPENROUTER + cloud_id + '/endpoints', headers={'User-Agent': 'ModelDeck/1.0'}, timeout=20)
        except httpx.HTTPError as exc:
            raise Conflict(f'OpenRouter could not be reached ({type(exc).__name__}). Prices are read again within the hour.')
        if response.status_code == 404:
            raise Conflict(f'OpenRouter has no model {cloud_id}. Use the id from its page on openrouter.ai, such as z-ai/glm-5.3-flash.')
        if not response.is_success:
            raise Conflict(f'OpenRouter answered HTTP {response.status_code} for {cloud_id}. Prices are read again within the hour.')
        try:
            data = response.json()['data']
            return {'name': data['name'], **endpoint_price(cloud_id, data['endpoints'])}
        except (ValueError, KeyError, TypeError):
            raise Conflict(f'OpenRouter answered for {cloud_id} without prices this server can read.')

    async def refresh_prices(self, cloud_ids):
        """Read today's price for each cloud model and return why that failed, if it did. A failure keeps the prices
        already read, and the usage view shows the reason beside them."""
        stored = self.usage_prices()
        models = {k: v for k, v in stored['models'].items() if k in set(self.usage_settings()['cloudModels'].values()) | set(cloud_ids)}
        try:
            for cloud_id in cloud_ids:
                models[cloud_id] = await self.fetch_price(cloud_id)
        except Conflict as exc:
            self.db.put('settings', 'usage-prices', {**stored, 'models': models, 'error': str(exc)})
            return str(exc)
        self.db.put('settings', 'usage-prices', {'checkedAt': time.time(), 'error': None, 'models': models})
        return None

    async def save_usage_settings(self, data):
        current = self.usage_settings()
        updated = validated(current, data)
        added = sorted(set(updated['cloudModels'].values()) - set(self.usage_prices()['models']))
        failure = added and await self.refresh_prices(added)
        if failure:
            raise Conflict(failure)
        self.db.put('settings', 'usage', updated)
        return await self.usage_report()

    async def usage_report(self):
        names = {row['id']: row['name'] for row in self.db.all('profiles') if row.get('name')}
        names.update({m['id']: m['name'] for m in self.s.RT.catalog if m.get('name') and m['name'] != m['id']})
        live = [(t.data['model'], t.client, {**t.data, **t.round_totals()}) for t in self.traces.values()
                if not t.terminal and t.data['model'] != '—']
        watts = [m['powerWatts'] for m, at in self.s.last_readings().values()
                 if time.time() - at < POWER_GAP and m.get('online') and number(m.get('powerWatts'))]
        stored, chosen = self.usage_prices(), self.usage_settings()
        # Beside the event loop: every running answer would stand still for as long as the ledger takes.
        result = await asyncio.to_thread(lambda: report(self.db.usage_rows(), self.db.energy_rows(), chosen, stored['models'], names, time.time(),
                                                        live, sum(watts) if watts else None))
        return {**result, 'pricesCheckedAt': stored['checkedAt'], 'priceError': stored['error']}

    async def sample_power(self):
        """Add the GPU energy each machine drew since its last reading, from the same readings the Machines view uses."""
        await self.s.telemetry()
        for machine in self.s.FLEET.standalone:
            # One that is off or asleep is left alone, and counts again once something else has found it awake.
            if self.s.reachable(machine['id']):
                self.s.schedule_standalone_probe(machine['id'])
        for ident, (machine, at) in self.s.last_readings().items():
            watts, last = machine.get('powerWatts'), self.power_last.get(ident)
            if not machine.get('online') or not number(watts):
                self.power_last.pop(ident, None)
                continue
            if last and 0 < at - last[0] <= POWER_GAP:
                await asyncio.to_thread(self.db.add_energy, int(at) // 3600 * 3600, ident, (last[1] + watts) / 2 * (at - last[0]), at - last[0])
            if not last or at > last[0]:
                self.power_last[ident] = (at, watts)

    def usage_tick(self):
        """Background work for the ledger: a power reading every POWER_INTERVAL seconds and the daily price check."""
        now = time.time()
        if now - self.power_sampled >= POWER_INTERVAL and (self.power_task is None or self.power_task.done()):
            self.power_sampled = now
            self.power_task = asyncio.create_task(self.sample_power())
        prices = self.usage_prices()
        wanted = sorted(set(self.usage_settings()['cloudModels'].values()))
        due = wanted and now - (prices['checkedAt'] or 0) >= PRICE_AGE and now - self.prices_tried >= 3600
        if due and (self.price_task is None or self.price_task.done()):
            self.prices_tried = now
            self.price_task = asyncio.create_task(self.refresh_prices(wanted))
