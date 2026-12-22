import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from support import s
from model_deck_server.state import DeckStore, Trace
from model_deck_server.check_progress import cursors, midway
from model_deck_server.prefill import CacheScale, PrefillProgress, StreamMeasurements, counters


class TranslatedMeasurements(unittest.TestCase):
    def test_unknown_cache_changed_prompt_and_late_updates_do_not_move_the_cursor(self):
        meter = StreamMeasurements()
        def observe(**fields):
            p = dict(total=8192, processed=4096, cache=2048)
            return meter.observe({'prompt_progress': {**p, **fields}})
        for value in (None, True, -1, 4097, 1.5, '1'):
            self.assertIsNone(observe(cache=value))
        self.assertEqual(observe(other='ignored'), dict(total=8192, processed=4096, cache=2048))
        for changed in [dict(cache=0), dict(total=9000), dict(processed=9000), dict(processed=3000)]:
            self.assertIsNone(observe(**changed))
        self.assertIsNone(meter.observe({'choices': [{'delta': {'reasoning_content': 'next'}}]}))
        self.assertIsNone(observe(processed=8192))
        self.assertIsNotNone(StreamMeasurements().observe({'prompt_progress': dict(total=8, cache=0, processed=3)}))


class CheckProgressTests(unittest.TestCase):
    def test_only_a_reading_partway_through_the_prompt_passes(self):
        def stream(*processed):
            return [b'event: ping\n', *(b'data: ' + json.dumps({'type': 'ping', 'prompt_progress': {
                'total': 8000, 'cache': 1000, 'processed': n}}).encode() + b'\n' for n in processed)]
        self.assertTrue(midway(cursors(stream(1000, 4000, 8000))[0]))
        self.assertFalse(midway(cursors(stream(1000, 8000))[0]))
        self.assertEqual(cursors([b'data: {"type":"error","error":{"message":"The model stopped."}}\n']), ([], 'The model stopped.'))


def metrics(queries, hits, usage, running=1, waiting=0):
    return '\n'.join([
        '# HELP vllm:prefix_cache_queries_total Prefix cache queries.',
        f'vllm:prefix_cache_queries_total{{engine="0",model_name="m"}} {queries}',
        f'vllm:prefix_cache_hits_total{{engine="0",model_name="m"}} {hits}',
        f'vllm:kv_cache_usage_perc{{engine="0",model_name="m"}} {usage}',
        f'vllm:num_requests_running{{engine="0",model_name="m"}} {running}',
        f'vllm:num_requests_waiting{{engine="0",model_name="m"}} {waiting}',
        '',
    ])


class CountersTests(unittest.TestCase):
    def test_missing_counter_reads_as_unsupported(self):
        self.assertIsNotNone(counters(metrics(0, 0, 0.0)))
        text = metrics(0, 0, 0.0).replace('vllm:kv_cache_usage_perc', 'vllm:other_perc')
        self.assertIsNone(counters(text))


class CacheScaleTests(unittest.TestCase):
    def test_a_finished_prefill_sets_the_scale_and_nothing_else_does(self):
        scale = CacheScale()
        self.assertIsNone(scale.tokens(0.1))
        for tokens, usage in ((0, 0.2), (1000, 0), (-5, 0.2)):
            scale.learn(tokens, usage)
            self.assertIsNone(scale.tokens(0.1))
        scale.learn(120000, 0.2)
        self.assertEqual(scale.tokens(0.1), 60000)
        self.assertEqual(scale.tokens(0.0), 0)
        self.assertEqual(scale.tokens(-0.1), 0)


class PrefillProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DeckStore(Path(self.tmp.name) / 'deck.sqlite')
        self.trace = Trace(self.db, 'b' * 24, 'deck-a', 'personal', seal=s.seal)
        self.trace.begin('/v1/chat/completions', {'stream': True}, 'vllm')

    def tearDown(self):
        self.tmp.cleanup()

    def run_samples(self, readings, alone=True, scale=None):
        if scale is None:
            scale = CacheScale()
            scale.learn(100000, 1.0)  # 100,000 prompt tokens per unit of the gauge.
        progress = PrefillProgress(self.trace, None, lambda: alone, scale, interval=0)
        for text in readings:
            if not progress.sample(counters(text)):
                return progress, False
        return progress, True

    def test_chunked_prefill_reports_measured_percentage(self):
        progress, alive = self.run_samples([
            metrics(1000, 400, 0.30, running=0),
            metrics(1000 + 32768, 400 + 8192, 0.30),
            metrics(1000 + 32768, 400 + 8192, 0.30 + 0.04096),
            metrics(1000 + 32768, 400 + 8192, 0.30 + 0.12288),
        ])
        self.assertEqual(progress.total, 32768)
        self.assertEqual(progress.cache, 8192)
        self.assertEqual(self.trace.data['promptProgress'],
                         {'total': 32768, 'processed': 8192 + 12288, 'cache': 8192,
                          'time_ms': self.trace.data['promptProgress']['time_ms']})
        self.assertEqual(self.trace.data['promptProgressSource'], 'counters')
        self.assertEqual(self.trace.data['promptTokens'], 32768)
        self.assertTrue(alive)

    def test_an_uncalibrated_model_reports_the_size_without_a_percentage(self):
        progress, alive = self.run_samples([
            metrics(0, 0, 0.1, running=0),
            metrics(40000, 1000, 0.2),
        ], scale=CacheScale())
        self.assertTrue(alive)
        self.assertIsNone(self.trace.data['promptProgress'])
        self.assertEqual(self.trace.data['promptTokens'], 40000)
        self.assertEqual(self.trace.data['cacheTokens'], 1000)
        self.assertEqual(self.trace.data['promptProgressSource'], 'calibrating')

    def test_the_first_reading_after_the_prompt_calibrates_the_model(self):
        scale = CacheScale()
        progress = PrefillProgress(self.trace, None, lambda: True, scale, interval=0)
        for text in (metrics(0, 0, 0.1, running=0), metrics(40000, 0, 0.2)):
            self.assertTrue(progress.sample(counters(text)))
        self.assertIsNone(scale.tokens_per_unit)
        self.trace.event({'choices': [{'delta': {'content': 'hi'}}]})  # First token: prompt done.
        self.assertFalse(progress.sample(counters(metrics(40000, 0, 0.5))))
        self.assertEqual(scale.tokens_per_unit, 40000 / 0.4)
        self.assertEqual(scale.tokens(0.2), 20000)

    def test_a_request_that_never_produced_a_token_teaches_nothing(self):
        scale = CacheScale()
        progress = PrefillProgress(self.trace, None, lambda: True, scale, interval=0)
        for text in (metrics(0, 0, 0.1, running=0), metrics(40000, 0, 0.2)):
            progress.sample(counters(text))
        self.trace.finish('cancelled')
        self.assertIsNone(scale.tokens_per_unit)

    def test_a_cache_that_shrinks_is_never_read_as_negative_progress(self):
        self.run_samples([
            metrics(0, 0, 0.5, running=0),
            metrics(4096, 0, 0.4),
        ])
        self.assertEqual(self.trace.data['promptProgress']['processed'], 0)

    def test_completed_prefill_stops_the_measurement(self):
        _, alive = self.run_samples([
            metrics(0, 0, 0.0, running=0),
            metrics(4096, 0, 0.0),
            metrics(4096, 0, 0.9),
        ])
        self.assertFalse(alive)
        self.assertEqual(self.trace.data['promptProgress']['processed'], 4096)

    def test_another_admitted_request_is_never_attributed_to_this_one(self):
        progress, alive = self.run_samples([metrics(0, 0, 0.0, running=1)], alone=False)
        self.assertFalse(alive)
        self.assertIsNone(self.trace.data['promptProgress'])
        self.assertEqual(self.trace.data['promptProgressSource'], 'shared')

    def test_this_request_already_scheduled_reports_no_percentage(self):
        # The scheduler can admit the prompt before the first counter reading;
        # its length is then behind the baseline, so nothing is claimed.
        progress, alive = self.run_samples([metrics(4096, 1024, 0.0, running=1)])
        self.assertFalse(alive)
        self.assertIsNone(progress.total)
        self.assertIsNone(self.trace.data['promptProgress'])
        self.assertEqual(self.trace.data['promptProgressSource'], 'unmeasured')

    def test_a_second_admission_ends_the_measurement(self):
        progress, alive = self.run_samples([
            metrics(0, 0, 0.0, running=0),
            metrics(4096, 0, 0.01),
            metrics(9000, 0, 0.02, running=1, waiting=1),
        ])
        self.assertFalse(alive)
        self.assertEqual(progress.total, 4096)
        self.assertEqual(self.trace.data['promptProgress']['processed'], 1000)
        self.assertEqual(self.trace.data['promptProgressSource'], 'counters')

    def test_a_runtime_without_counters_leaves_progress_unknown(self):
        readings = [None]
        progress = PrefillProgress(self.trace, lambda: asyncio.sleep(0, readings.pop(0)),
                                   lambda: True, CacheScale(), interval=0)
        asyncio.run(progress.run())
        self.assertIsNone(self.trace.data['promptProgress'])

    def test_a_runtime_that_streams_progress_replaces_the_estimate(self):
        self.trace.measured_prefill(9000, 5000, 0, 100)
        reading = {'total': 8000, 'processed': 2000, 'cache': 0, 'time_ms': 80}
        self.trace.event({'prompt_progress': reading})
        self.trace.measured_prefill(9000, 6000, 0, 120)
        self.trace.prefill_size(9000, 0)
        self.trace.prefill_shared()
        self.assertEqual((self.trace.data['promptProgress'], self.trace.data['promptProgressSource']), (reading, 'stream'))
        self.assertEqual(self.trace.data['promptTokens'], 8000)

    def test_generation_never_overwrites_a_finished_prompt(self):
        self.run_samples([metrics(0, 0, 0.0, running=0), metrics(4096, 0, 0.01)])
        self.trace.event({'choices': [{'delta': {'content': 'hi'}}]})
        self.assertEqual(self.trace.data['status'], 'generating')
        self.trace.measured_prefill(4096, 4096, 0, 10)
        self.assertEqual(self.trace.data['promptProgress']['processed'], 1000)


if __name__ == '__main__':
    unittest.main()
