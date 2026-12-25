import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx

import support
from model_deck_server import server as s
from model_deck_server.state import DeckStore, Trace
from model_deck_server.store import Conflict
from model_deck_server import usage
import test_deck as fixture

GLM = 'glm-5.3-flash-mia-tp2'
PRICE = {'input': 0.15, 'output': 0.5, 'cached': 0.03, 'provider': 'Z.AI', 'basis': 'maker', 'name': 'Z.ai: GLM 5.3 Flash'}
NEW_YORK = ZoneInfo('America/New_York')


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=NEW_YORK).timestamp()


def settings(**changes):
    return {**usage.DEFAULTS, 'timeZone': 'America/New_York', 'cloudModels': {GLM: 'z-ai/glm-5.3-flash'}, **changes}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DeckStore(Path(self.tmp.name) / 'deck.sqlite')

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_chat_counts_in_the_ledger_without_a_request_row(self):
        t = Trace(self.db, 'a' * 24, GLM, 'ownlight', meta={'chatId': 'c' * 24})
        t.begin('/v1/chat/completions', {}, 'tensorfold')
        t.event({'usage': {'prompt_tokens': 1000, 'completion_tokens': 40, 'prompt_tokens_details': {'cached_tokens': 900}}})
        t.finish('completed')
        self.assertFalse(self.db.all('requests'))
        [row] = self.db.usage_rows()
        self.assertEqual((row['client'], row['requests'], row['input'], row['output'], row['cached'], row['cache_unknown']),
                         ('chat', 1, 1000, 40, 900, 0))
        self.assertNotIn('c' * 24, json.dumps(row))

    def test_tool_rounds_total_their_cache_and_a_round_without_one_is_unknown(self):
        t = Trace(self.db, 'a' * 24, GLM, 'personal', meta={'client': 'codex'})
        t.begin('/v1/chat/completions', {}, 'tensorfold')
        t.event({'usage': {'prompt_tokens': 500, 'completion_tokens': 10, 'prompt_tokens_details': {'cached_tokens': 400}}})
        t.begin('/v1/chat/completions', {}, 'tensorfold')
        t.event({'usage': {'prompt_tokens': 700, 'completion_tokens': 20}})
        t.finish('completed')
        [row] = self.db.usage_rows()
        self.assertEqual((row['client'], row['input'], row['output'], row['cached'], row['cache_unknown']), ('codex', 1200, 30, 400, 700))
        self.assertEqual(self.db.all('requests')[0]['totalCacheTokens'], 400)

    def test_the_ledgers_rates_are_tokens_over_time_not_a_mean_of_requests(self):
        for ident, (tokens, ms, prompt, prompt_ms) in zip('ab', ((1001, 33_333.3, 9000, 6000), (13, 40, 2000, 200))):
            t = Trace(self.db, ident * 24, GLM, 'personal', meta={'client': 'codex'})
            t.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
            t.event({'usage': {'completion_tokens': tokens, 'prompt_tokens': prompt},
                     'timings': {'predicted_n': tokens, 'predicted_ms': ms, 'prompt_n': prompt, 'prompt_ms': prompt_ms}})
            t.finish('completed')
        today = usage.report(self.db.usage_rows(), [], settings(), {}, {}, time.time())['periods']['today']
        self.assertAlmostEqual(today['decodeTps'], 1012 / 33.3733, places=3)
        self.assertAlmostEqual(today['promptTps'], 11000 / 6.2, places=3)

    def test_a_rejected_request_names_no_model_and_stays_out(self):
        Trace(self.db, 'a' * 24, '—', 'gateway').finish('rejected', 'Request rejected (HTTP 401).')
        self.assertFalse(self.db.usage_rows())

    def test_history_is_imported_once(self):
        rows = [dict(id='a' * 24, model=GLM, source='personal', endpoint='/v1/chat/completions', startedAt=at('2026-10-11T10:00'),
                     completedAt=at('2026-10-11T10:05'), totalPromptTokens=5000, totalCompletionTokens=300, round=2, cacheTokens=4000),
                dict(id='b' * 24, model=GLM, source='personal', endpoint='/v1/messages', startedAt=at('2026-10-11T11:00'),
                     completedAt=at('2026-10-11T11:01'), promptTokens=800, completionTokens=50, round=1, cacheTokens=600, decodeTps=40),
                dict(id='c' * 24, model='—', source='gateway', startedAt=1, completedAt=1)]
        with self.db.connect() as db:
            db.execute('PRAGMA user_version=1')
            for row in rows:
                db.execute('INSERT INTO requests VALUES(?,?,?)', (row['id'], json.dumps(row), row['completedAt']))
        self.db.backfill_usage()
        self.db.backfill_usage()
        found = {r['client']: r for r in self.db.usage_rows()}
        self.assertEqual(set(found), {'earlier', 'claude-code'})
        self.assertEqual((found['earlier']['input'], found['earlier']['cached'], found['earlier']['cache_unknown']), (5000, 0, 5000))
        self.assertEqual((found['claude-code']['cached'], found['claude-code']['decode_rate_sum']), (600, 40))


def row(hour, model=GLM, client='codex', **counts):
    return {'hour': hour, 'model': model, 'client': client, **dict.fromkeys(usage.COLUMNS, 0), **counts}


class ReportTests(unittest.TestCase):
    def test_days_follow_the_owners_time_zone_and_the_series_start(self):
        late = int(at('2026-10-11T23:00')) // 3600 * 3600
        rows = [row(late, requests=1, input=1000, output=100),
                row(int(at('2026-10-10T12:00')) // 3600 * 3600, requests=1, input=50, output=5),
                row(int(at('2026-10-12T09:00')) // 3600 * 3600, requests=2, input=2000, output=300)]
        result = usage.report(rows, [], settings(since='2026-10-11'), {}, {}, at('2026-10-12T15:00'))
        self.assertEqual(result['today'], '2026-10-12')
        self.assertEqual(result['periods']['today']['outputTokens'], 300)
        self.assertEqual(result['periods']['since']['outputTokens'], 400)
        self.assertEqual(result['periods']['all']['outputTokens'], 405)
        self.assertEqual([d['date'] for d in result['days']], ['2026-10-11', '2026-10-12'])
        self.assertEqual(result['days'][0]['outputTokens'], 100)

    def test_a_long_ledger_is_read_a_fixed_number_of_times(self):
        """Each day of the series went through every hour ever counted: a year took seconds."""
        reads = []
        class Counted(dict):
            def __getitem__(self, key):
                if key in ('hour', 'model', 'requests'): reads.append(key)
                return super().__getitem__(key)
        def cost(days):
            reads.clear()
            rows = [Counted(row(1_790_000_000 // 3600 * 3600 - n * 86400, requests=1, output=2)) for n in range(days)]
            result = usage.report(rows, [], settings(since=datetime.fromtimestamp(rows[-1]['hour'], NEW_YORK).date().isoformat()), {}, {}, 1_790_000_000)
            self.assertEqual((sum(d['requests'] for d in result['days']), result['periods']['all']['outputTokens']), (days, 2 * days))
            return len(reads) / days
        self.assertAlmostEqual(cost(300), cost(30), delta=1)

    def test_an_hour_kept_before_the_ledger_summed_tokens_and_time_carries_no_rate(self):
        # 99 replies at 45 tok/s and one 2.8 million tok/s lump: their mean, 28,528, is no decode rate.
        old = row(int(at('2026-10-11T10:00')) // 3600 * 3600, requests=100, output=39_783,
                  decode_rate_sum=99 * 45 + 2_848_370, decode_rate_count=100, prompt_rate_sum=180_000, prompt_rate_count=100)
        new = {**row(int(at('2026-10-12T09:00')) // 3600 * 3600, requests=1, output=401), 'decode_tokens': 400,
               'decode_ms': 10_000, 'prefill_tokens': 0, 'prefill_ms': 0}
        periods = usage.report([old, new], [], settings(since='2026-10-11'), {}, {}, at('2026-10-12T15:00'))['periods']
        self.assertEqual([periods[p]['decodeTps'] for p in ('today', 'since', 'all')], [40.0, 40.0, 40.0])
        self.assertIsNone(usage.report([old], [], settings(), {}, {}, at('2026-10-11T15:00'))['periods']['all']['decodeTps'])

    def test_cloud_cost_brackets_input_whose_cache_share_is_unknown(self):
        hour = int(at('2026-10-12T09:00')) // 3600 * 3600
        rows = [row(hour, input=3_000_000, cached=1_000_000, cache_unknown=1_000_000, output=1_000_000),
                row(hour, model='qwen-local', input=500, output=500)]
        today = usage.report(rows, [], settings(), {'z-ai/glm-5.3-flash': PRICE}, {GLM: 'GLM 5.3 Flash'}, at('2026-10-12T15:00'))['periods']['today']
        self.assertAlmostEqual(today['cloudCost']['low'], 0.15 + 0.03 + 0.03 + 0.5)
        self.assertAlmostEqual(today['cloudCost']['high'], 0.15 + 0.03 + 0.15 + 0.5)
        self.assertEqual(today['unpricedTokens'], 1000)
        self.assertEqual([m['name'] for m in today['byModel']], ['GLM 5.3 Flash', 'qwen-local'])
        self.assertIsNone(today['byModel'][1]['cloudCost'])

    def test_a_request_in_flight_counts_toward_today(self):
        data = {'model': GLM, 'totalPromptTokens': 10_000, 'totalCompletionTokens': 2_000, 'totalCacheTokens': 9_000, 'cacheUnknownTokens': 0}
        today = usage.report([], [], settings(), {}, {}, at('2026-10-12T15:00'), live=[(GLM, 'codex', data)])['periods']['today']
        self.assertEqual((today['requests'], today['outputTokens'], today['cachedTokens']), (1, 2000, 9000))

    def test_power_cost_needs_an_electricity_price(self):
        hour = int(at('2026-10-12T09:00')) // 3600 * 3600
        energy = [{'hour': hour, 'machine': 'head', 'joules': 3_600_000 * 2, 'seconds': 3600}]
        unpriced = usage.report([], energy, settings(), {}, {}, at('2026-10-12T15:00'))['periods']['today']
        self.assertEqual((unpriced['energyKwh'], unpriced['powerCost']), (2, None))
        priced = usage.report([], energy, settings(electricityCentsPerKwh=29.9), {}, {}, at('2026-10-12T15:00'))['periods']['today']
        self.assertAlmostEqual(priced['powerCost'], 0.598)

    def test_the_makers_endpoint_sets_the_price_and_otherwise_the_most_common_one(self):
        def endpoint(tag, prompt, completion, cache, name='Provider'):
            return {'tag': tag, 'provider_name': name, 'pricing': {'prompt': prompt, 'completion': completion, 'input_cache_read': cache}}
        cheap = endpoint('open-inference/fp4', '0.0000000232', '0.0000012', '0.0000000232')
        going = endpoint('together', '0.00000015', '0.0000005', '0.00000003')
        maker = endpoint('z-ai/fp8', '0.00000015', '0.0000005', '0.00000003', 'Z.AI')
        price = usage.endpoint_price('z-ai/glm-5.3-flash', [cheap, going, maker])
        self.assertEqual((price['input'], price['output'], price['cached'], price['provider'], price['basis']), (0.15, 0.5, 0.03, 'Z.AI', 'maker'))
        price = usage.endpoint_price('qwen/qwen3.8-flash', [cheap, going, dict(going, tag='fireworks')])
        self.assertEqual((price['input'], price['basis'], price['provider']), (0.15, 'common', None))

    def test_settings_are_checked_before_they_are_kept(self):
        current = settings()
        for change in ({'since': '10/11/2026'}, {'timeZone': 'Eastern'}, {'electricityCentsPerKwh': -1},
                       {'cloudModels': {GLM: 'GLM 5.3 Flash'}}):
            with self.assertRaises(Conflict):
                usage.validated(current, change)
        updated = usage.validated(current, {'since': '2026-10-11', 'electricityCentsPerKwh': 29.9, 'cloudModels': {GLM: None}})
        self.assertEqual((updated['since'], updated['electricityCentsPerKwh'], updated['cloudModels']), ('2026-10-11', 29.9, {}))
        self.assertEqual(current['cloudModels'], {GLM: 'z-ai/glm-5.3-flash'})


class UsageApiTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown

    def openrouter(self, handler):
        fallback = s.RT.http._transport.handler
        def route(request):
            if request.url.host == 'openrouter.ai':
                return handler(request)
            return fallback(request)
        s.RT.http._transport = httpx.MockTransport(route)

    async def test_pricing_a_model_reads_openrouter_and_a_wrong_id_explains_itself(self):
        seen = []
        def handler(request):
            seen.append(request.url.path)
            if request.url.path.endswith('/z-ai/nope/endpoints'):
                return httpx.Response(404, json={'error': {'message': 'Not found'}})
            return httpx.Response(200, json={'data': {'name': 'Z.ai: GLM 5.3 Flash', 'endpoints': [
                {'tag': 'z-ai/fp8', 'provider_name': 'Z.AI', 'pricing': {'prompt': '0.00000015', 'completion': '0.0000005', 'input_cache_read': '0.00000003'}}]}})
        self.openrouter(handler)
        base = '/bridge/model-deck/'
        result = await self.client.put(base + 'usage/settings', json={'timeZone': 'America/New_York', 'since': '2026-10-11',
                                                                      'cloudModels': {GLM: 'z-ai/glm-5.3-flash'}})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['prices']['z-ai/glm-5.3-flash']['output'], 0.5)
        self.assertEqual(seen, ['/api/v1/models/z-ai/glm-5.3-flash/endpoints'])
        wrong = await self.client.put(base + 'usage/settings', json={'cloudModels': {'other': 'z-ai/nope'}})
        self.assertEqual(wrong.status_code, 409)
        self.assertIn('OpenRouter has no model z-ai/nope', wrong.text)
        kept = (await self.client.get(base + 'usage')).json()
        self.assertEqual(kept['settings']['cloudModels'], {GLM: 'z-ai/glm-5.3-flash'})
        self.assertEqual(kept['priceError'], 'OpenRouter has no model z-ai/nope. Use the id from its page on openrouter.ai, such as z-ai/glm-5.3-flash.')

    async def test_the_report_is_added_up_beside_the_event_loop(self):
        """Every running answer stood still while the open page's figures were added up, every five seconds."""
        done_by, report = [], usage.report
        with patch.object(usage, 'report', lambda *args: done_by.append(threading.current_thread()) or report(*args)):
            self.assertEqual((await self.client.get('/bridge/model-deck/usage')).status_code, 200)
        self.assertNotIn(threading.current_thread(), done_by)
        self.assertEqual(len(done_by), 1)

    async def test_a_chat_reply_shows_up_in_todays_usage(self):
        self.parts = support.sse({'choices': [{'delta': {'content': 'OK'}, 'finish_reason': 'stop'}],
                                  'usage': {'prompt_tokens': 120, 'completion_tokens': 8, 'prompt_tokens_details': {'cached_tokens': 100}}},
                                 b'data: [DONE]\n\n')
        ident = self.deck.new_chat(support.MODEL)['id']
        await self.finish(ident, {'content': 'Hello'})
        today = (await self.client.get('/bridge/model-deck/usage')).json()['periods']['today']
        self.assertEqual((today['outputTokens'], today['cachedTokens'], today['byClient'][0]['client']), (8, 100, 'chat'))
        await self.client.delete('/bridge/model-deck/chats/' + ident)
        self.assertEqual((await self.client.get('/bridge/model-deck/usage')).json()['periods']['today']['outputTokens'], 8)

    finish = fixture.DeckGuardTests.finish

    async def test_gpu_energy_adds_up_between_readings_and_skips_gaps(self):
        readings = iter([(1000.0, 50.0), (1015.0, 70.0), (1200.0, 60.0), (1210.0, 60.0)])
        async def telemetry():
            s.RT.machines_at, watts = next(readings)
            s.RT.machines = [{'id': 'head', 'name': 'Spark 1', 'online': True, 'powerWatts': watts}]
            return s.RT.machines
        with patch.object(s, 'telemetry', telemetry):
            for _ in range(4):
                await self.deck.sample_power()
        [row] = self.deck.db.energy_rows()
        self.assertEqual((row['joules'], row['seconds']), (60 * 15 + 60 * 10, 25))

    async def test_every_machine_that_reports_its_power_counts_with_its_own_clock(self):
        """The Macs and PCs are read apart from the Sparks, and each at its own moment."""
        fleet = support.fleet.Fleet([support.HEAD, support.PARTNER, support.MAC, support.PC], [support.PAIR], 'test')
        mac, pc = (m['id'] for m in fleet.standalone)
        asked = []
        def probe(ident):
            asked.append(ident)
            return s.RT.standalone[ident]
        async def telemetry():
            return s.RT.machines
        def stand(sparks_at, mac_at, mac_watts):
            s.RT.machines_at = sparks_at
            s.RT.machines = [{'id': 'head', 'name': 'Spark 1', 'online': True, 'powerWatts': 50.0}]
            s.RT.standalone = {mac: {'reading': {'online': True, 'powerWatts': mac_watts}, 'at': mac_at, 'due': 0, 'task': None},
                               pc: {'reading': {'online': False}, 'at': mac_at, 'due': 0, 'task': None}}
        with patch.object(s, 'FLEET', fleet), patch.object(s, 'telemetry', telemetry), patch.object(s, 'schedule_standalone_probe', probe):
            now = time.time()
            stand(now - 30, now - 24, 100.0)
            await self.deck.sample_power()
            stand(now - 15, now - 4, 200.0)
            await self.deck.sample_power()
            drawing = (await self.deck.usage_report())['wattsNow']
            stand(now, now - 4, 200.0)  # The Mac's next reading is not there yet: nothing is counted twice.
            await self.deck.sample_power()
        drawn = {r['machine']: (round(r['joules']), round(r['seconds'])) for r in self.deck.db.energy_rows()}
        self.assertEqual(drawn, {'head': (50 * 30, 30), mac: (150 * 20, 20)})
        self.assertEqual(drawing, 250.0)
        self.assertEqual(asked, [mac] * 3)  # Counting energy never knocks at a machine that sleeps.


if __name__ == '__main__':
    unittest.main()
