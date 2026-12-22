import json
import tempfile
import unittest
from pathlib import Path
import support
from model_deck_server.state import DeckStore, Trace
import test_deck as fixture


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'deck.sqlite'
        self.db = DeckStore(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_existing_history_once_without_losing_counts(self):
        with self.db.connect() as db:
            db.execute('DELETE FROM sessions')
            db.execute('INSERT INTO requests VALUES(?,?,?)', ('a' * 24, json.dumps(dict(id='a'*24, startedAt=10, completionTokens=161715, round=3, status='completed', completedAt=20)), 20))
        store = DeckStore(self.path)
        session = store.sessions()['sessions'][0]
        self.assertEqual(session['name'], 'Imported history')
        self.assertEqual(session['outputTokens'], 161715)
        self.assertEqual(session['missingOutputCounts'], 1)
        self.assertEqual(session['startedAt'], 10)
        self.assertEqual(DeckStore(self.path).current_session(), session['id'])

    def test_switch_keeps_inflight_in_original_session_and_restart_keeps_current(self):
        t = Trace(self.db, 'a' * 24, 'model', 'personal')
        old = t.data['sessionId']
        new = self.db.new_session()['id']
        t.event({'usage': {'completion_tokens': 50}})
        t.finish('completed')
        sessions = {s['id']: s for s in self.db.sessions()['sessions']}
        self.assertEqual(sessions[old]['outputTokens'], 50)
        self.assertEqual(sessions[new]['outputTokens'], 0)
        self.assertIsNotNone(sessions[old]['endedAt'])
        self.assertEqual(DeckStore(self.path).current_session(), new)
        self.assertEqual(Trace(self.db, 'b' * 24, 'model', 'personal').data['sessionId'], new)

    def test_tool_rounds_usage_replacements_and_unmeasured_rounds(self):
        t = Trace(self.db, 'a' * 24, 'model', 'personal')
        t.begin('/v1/chat/completions', {}, 'llama.cpp')
        for count, ms in ((5, 400), (10, 900), (10, 900)):
            t.event({'usage': {'completion_tokens': count, 'prompt_tokens': 3000}, 'timings': {'predicted_n': count, 'predicted_ms': ms, 'prompt_n': 3000, 'prompt_ms': 3000}})
        t.begin('/v1/chat/completions', {}, 'llama.cpp')
        t.event({'usage': {'completion_tokens': 20, 'prompt_tokens': 4000}, 'timings': {'predicted_n': 20, 'predicted_ms': 950, 'prompt_n': 4000, 'prompt_ms': 2000}})
        t.finish('completed')
        session = self.db.sessions()['sessions'][0]
        self.assertEqual(session['outputTokens'], 30)
        self.assertEqual(session['inputTokens'], 7000)
        # Tokens over time: 9 + 19 tokens after the first in 0.9 + 0.95 s, 3000 + 4000 prompt tokens in 3 + 2 s.
        self.assertAlmostEqual(session['averageDecodeTps'], 28 / 1.85)
        self.assertAlmostEqual(session['averagePromptTps'], 1400)
        self.assertEqual(session['missingOutputCounts'], 0)
        t2 = Trace(self.db, 'b' * 24, 'model', 'personal')
        t2.begin('/v1/chat/completions', {}, 'vllm')
        t2.data.update(decodeTps=999, decodeTpsEstimated=True)
        t2.begin('/v1/chat/completions', {}, 'vllm')
        t2.event({'usage': {'completion_tokens': 7}})
        t2.finish('completed')
        session = self.db.sessions()['sessions'][0]
        self.assertEqual(session['outputTokens'], 37)
        self.assertAlmostEqual(session['averageDecodeTps'], 28 / 1.85)
        self.assertEqual(session['missingOutputCounts'], 1)

    def test_the_average_rate_is_tokens_over_time_not_a_mean_of_replies(self):
        long = Trace(self.db, 'a' * 24, 'model', 'personal')
        long.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
        long.event({'usage': {'completion_tokens': 1001}, 'timings': {'predicted_n': 1001, 'predicted_ms': 33_333.3}})
        long.finish('completed')
        short = Trace(self.db, 'b' * 24, 'model', 'personal')
        short.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
        short.event({'usage': {'completion_tokens': 13}, 'timings': {'predicted_n': 13, 'predicted_ms': 40}})
        short.finish('completed')
        # A row an earlier server recorded for a lumped tool call (board #455) counts by its tokens, not as one vote.
        with self.db.connect() as db:
            row = dict(id='c' * 24, sessionId=self.db.current_session(), startedAt=1, completedAt=2, status='completed',
                       completionTokens=183, decodeTps=2_848_370.6)
            db.execute('INSERT INTO requests VALUES(?,?,?)', (row['id'], json.dumps(row), 2))
        session = self.db.sessions()['sessions'][0]
        self.assertAlmostEqual(session['averageDecodeTps'], (1000 + 12 + 182) / (33.3333 + 0.04 + 182 / 2_848_370.6), places=3)

    def test_more_than_500_records_survive_pruning_and_page_without_gaps(self):
        session = self.db.current_session()
        with self.db.connect() as db:
            for n in range(1005):
                ident = f'{n:024x}'
                value = dict(id=ident, sessionId=session, startedAt=1, completionTokens=2, status='completed', completedAt=2)
                db.execute('INSERT INTO requests VALUES(?,?,?)', (ident, json.dumps(value), 1))
                db.execute('INSERT INTO request_details VALUES(?,?,?)', (ident, '{}', 1))
        self.db.prune()
        self.assertEqual(self.db.sessions()['sessions'][0]['outputTokens'], 2010)
        seen, before = [], None
        while True:
            page = self.db.request_page(session, before=before)
            seen += [r['id'] for r in page['requests']]
            if not page['nextBefore']: break
            stamp, ident = page['nextBefore'].split(':')
            before = (float(stamp), ident)
        self.assertEqual(len(set(seen)), 1005)
        self.assertEqual(len(self.db.request_page(session, since=0.5)['requests']), 1005)
        self.assertFalse(self.db.all('request_details'))

    def test_restart_recovers_active_rows_beyond_recent_page(self):
        session = self.db.current_session()
        with self.db.connect() as db:
            for n in range(510):
                ident = f'{n:024x}'
                value = dict(id=ident, sessionId=session, startedAt=1, completionTokens=2,
                             status='queued' if n == 0 else 'completed', completedAt=None if n == 0 else 2)
                db.execute('INSERT INTO requests VALUES(?,?,?)', (ident, json.dumps(value), n + 1))
        self.db.recover_requests()
        self.assertEqual(self.db.get('requests', '0'*24)['status'], 'cancelled')
        self.assertEqual(self.db.sessions()['sessions'][0]['activeRequests'], 0)


class SessionApiTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DeckGuardTests.asyncSetUp
    asyncTearDown = fixture.DeckGuardTests.asyncTearDown

    async def test_scoped_sessions_and_clear_do_not_restore_inflight_or_delete_chats(self):
        base = '/bridge/model-deck/'
        self.deck.db.put('chats', 'saved', {'id': 'saved'})
        self.deck.trace_start('a'*24, 'model', 'personal', False)
        t = self.deck.traces['a'*24]
        old = t.data['sessionId']
        result = await self.client.post(base + 'sessions', json={})
        self.assertEqual(result.status_code, 200)
        new = result.json()['id']
        self.assertNotEqual(new, old)
        self.assertEqual(len((await self.client.get(base + 'requests?session=' + old)).json()['requests']), 1)
        self.assertFalse((await self.client.get(base + 'requests?session=' + new)).json()['requests'])
        self.assertEqual((await self.client.get(base + 'requests?since=nan')).status_code, 409)
        await self.client.delete(base + 'sessions')
        t.event({'usage': {'completion_tokens': 9}})
        t.finish('completed')
        self.assertFalse(self.deck.db.all('requests'))
        self.assertIsNotNone(self.deck.db.get('chats', 'saved'))
        sessions = (await self.client.get(base + 'sessions')).json()['sessions']
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]['outputTokens'], 0)
