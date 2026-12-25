"""What a request trace records from the streams real runtimes send: first token, decode and prompt rates."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from model_deck_server import state
from model_deck_server.prefill import CacheScale, PrefillProgress, reported_timings
from model_deck_server.state import DeckStore, Trace


class Clock:
    """Stands in for the time module inside state.py, so a stream's timing is exact."""
    def __init__(self): self.now = 1_800_000_000.0
    def time(self): return self.now
    def monotonic(self): return time.monotonic()
    def advance(self, seconds): self.now += seconds


def chunk(text=None, **fields):
    delta = {'content': text} if text is not None else {}
    return {'choices': [{'index': 0, 'delta': delta}], **fields}


def tool_chunk(name=None, arguments=''):
    function = {'arguments': arguments, **({'name': name} if name else {})}
    return {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': function}]}}]}


class TraceMeasurementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DeckStore(Path(self.tmp.name) / 'deck.sqlite')
        self.clock = Clock()
        for patcher in (patch.object(state, 'time', self.clock), patch.dict(vars(state), TOKENS_PER_BYTE={})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self): self.tmp.cleanup()

    def trace(self, engine='tensorfold', stream=True, model='glm'):
        trace = Trace(self.db, 'a' * 24, model, 'personal')
        trace.begin('/v1/chat/completions', {'stream': stream}, engine)
        return trace

    def test_prompt_cursor_freezes_at_decode_and_counts_reuse_once(self):
        t = self.trace('llama.cpp')
        def cursor(n):
            t.event({'prompt_progress':dict(total=8000,processed=n,cache=4000,time_ms=1000)})
        cursor(6000)
        cursor(5000)
        t.event(chunk('a'))
        cursor(7000)
        self.assertEqual(t.data['promptProgress']['processed'],6000)
        self.assertEqual(t.data['cacheTokens'],4000)
        self.assertEqual(t.data['promptTps'],2000)
        self.assertIsNone(t.data['contextUsed'])

    def test_a_tool_call_in_two_chunks_has_no_decode_rate(self):
        trace = self.trace()
        self.clock.advance(2.0)
        trace.event(tool_chunk('Bash'))
        self.clock.advance(0.000064)
        trace.event(tool_chunk(arguments='{"command": "ls"}'))
        trace.event({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                     'usage': {'prompt_tokens': 9000, 'completion_tokens': 183}})
        trace.finish('completed')
        self.assertIsNone(trace.data['decodeTps'])
        self.assertFalse(trace.data['decodeTpsEstimated'])
        self.assertEqual(trace.data['completionTokens'], 183)

    def test_a_burst_of_events_shorter_than_the_minimum_span_has_no_decode_rate(self):
        trace = self.trace()
        for _ in range(6):
            trace.event(chunk('word '))
            self.clock.advance(0.01)
        trace.event({'choices': [], 'usage': {'completion_tokens': 40}})
        self.assertIsNone(trace.data['decodeTps'])

    def test_short_replies_count_in_an_average_for_the_time_they_took(self):
        """Six tokens take too little time for a rate of their own, unless something holds them up. A model that writes 50 tok/s and is
        asked for titles read 3 while only the ones that were held up counted, and nothing when none did."""
        def reply(tokens, gap=0.02, pause=0, **fields):
            trace = self.trace('vllm')
            for n in range(min(tokens, 6)):
                trace.event(chunk('tok '))
                self.clock.advance(gap + (pause if n == 2 else 0))
            trace.event({'choices': [], 'usage': {'completion_tokens': tokens}, **fields})
            trace.finish('completed')
            return trace.data
        average = lambda: self.db.average_rates().get('glm', {}).get('averageDecodeTps')
        for _ in range(3): self.assertIsNone(reply(6)['decodeTps'])
        self.assertAlmostEqual(average(), 50, places=1)
        self.assertAlmostEqual(reply(6, pause=1.5)['decodeTps'], 5 / 1.6, places=2)
        self.assertAlmostEqual(average(), 20 / (4 * 0.1 + 1.5), places=2)
        for _ in range(9): self.assertIsNone(reply(60, gap=0.000064)['decodeTps'])  # Short tool calls, held back and sent at once.
        self.assertAlmostEqual(average(), 20 / (4 * 0.1 + 1.5), places=2)
        reply(6, timings={'predicted_n': 6, 'predicted_ms': 50})  # The runtime's own time, not that of the stream too.
        self.assertAlmostEqual(average(), 25 / (4 * 0.1 + 1.5 + 0.05), places=2)

    def test_a_steady_stream_reads_tokens_after_the_first_over_first_to_last(self):
        trace = self.trace()
        for _ in range(11):
            trace.event(chunk('tok'))
            self.clock.advance(0.1)
        trace.event({'choices': [], 'usage': {'completion_tokens': 11}})
        self.assertAlmostEqual(trace.data['decodeTps'], 10.0, places=3)
        self.assertFalse(trace.data['decodeTpsEstimated'])

    def test_llama_first_token_timing_is_not_a_million_tokens_per_second(self):
        trace = self.trace('llama.cpp')
        trace.event(chunk('Hi', timings={'prompt_n': 900, 'prompt_ms': 450.0, 'predicted_n': 1, 'predicted_ms': 0.001,
                                         'predicted_per_second': 1_000_000.0, 'prompt_per_second': 2000.0}))
        self.assertIsNone(trace.data['decodeTps'])

    def test_llama_timing_reads_tokens_after_the_first_over_its_generation_time(self):
        trace = self.trace('llama.cpp')
        trace.event(chunk('Hi', timings={'prompt_n': 900, 'prompt_ms': 450.0, 'predicted_n': 201, 'predicted_ms': 5000.0,
                                         'predicted_per_second': 40.2, 'prompt_per_second': 2000.0}))
        self.assertAlmostEqual(trace.data['decodeTps'], 40.0)
        self.assertFalse(trace.data['decodeTpsEstimated'])

    def test_a_streamed_first_token_counts_from_admission(self):
        trace = self.trace()
        self.clock.advance(0.3)
        trace.event(chunk('Hel'))
        self.clock.advance(0.03)
        trace.event(chunk('lo'))
        self.assertAlmostEqual(trace.data['ttftMs'], 300.0, places=3)
        self.assertEqual(trace.data['ttftSource'], 'stream')

    def test_a_reply_held_back_and_sent_at_once_has_no_first_token_time(self):
        trace = self.trace()
        self.clock.advance(2.0)
        trace.event(tool_chunk('Bash'))
        self.clock.advance(0.000064)
        trace.event(tool_chunk(arguments='{"command": "git log --oneline -20 && git status --short && ls -la server/model_deck_server tests"}' * 2))
        trace.event({'choices': [], 'usage': {'completion_tokens': 183}})
        self.assertIsNone(trace.data['ttftMs'])
        self.assertIsNone(trace.data['ttftSource'])

    def test_an_unstreamed_reply_takes_the_runtimes_prompt_time_or_none(self):
        trace = self.trace('vllm', stream=False)
        self.clock.advance(3.0)
        trace.event({'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Short.'}}],
                     'usage': {'prompt_tokens': 900, 'completion_tokens': 200}})
        self.assertIsNone(trace.data['ttftMs'])
        trace = self.trace('llama.cpp', stream=False)
        self.clock.advance(3.0)
        trace.event({'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Short.'}}],
                     'usage': {'prompt_tokens': 900, 'completion_tokens': 200},
                     'timings': {'prompt_n': 900, 'prompt_ms': 450.0, 'predicted_n': 200, 'predicted_ms': 2500.0}})
        self.assertEqual((trace.data['ttftMs'], trace.data['ttftSource']), (450.0, 'runtime'))
        self.assertEqual(trace.data['promptMs'], 450.0)

    def test_an_unstreamed_one_token_reply_keeps_its_first_token_time(self):
        trace = self.trace('vllm', stream=False)
        self.clock.advance(0.4)
        trace.event({'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Yes'}}],
                     'usage': {'prompt_tokens': 900, 'completion_tokens': 1}})
        self.assertAlmostEqual(trace.data['ttftMs'], 400.0, places=3)

    def test_prefill_sampling_ends_at_a_held_reply_that_has_no_first_token_time(self):
        trace = self.trace('vllm', stream=False)
        progress = PrefillProgress(trace, None, lambda: True, lambda: True, CacheScale())
        self.assertFalse(progress.prefilled())
        trace.event({'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Short.'}}],
                     'usage': {'prompt_tokens': 900, 'completion_tokens': 200}})
        self.assertIsNone(trace.data['ttftMs'])
        self.assertTrue(progress.prefilled())

    def stream(self, trace, chunks, every, text='abcdefghijklmno'):
        for n in range(chunks):
            if n: self.clock.advance(every)
            trace.event(chunk(text))

    def test_without_a_token_count_the_live_rate_is_estimated_from_the_text_not_the_chunks(self):
        trace = self.trace()
        self.stream(trace, 26, 0.04)  # Three 5-byte tokens a chunk, as speculative decoding sends them: 75 tok/s.
        self.assertTrue(trace.data['decodeTpsEstimated'])
        self.assertAlmostEqual(trace.data['decodeTps'], 75.0, places=3)

    def finished(self, ident, chunks, tokens, text='abcdefghijklmno'):
        trace = Trace(self.db, ident * 24, 'glm', 'personal')
        trace.begin('/v1/chat/completions', {'stream': True}, 'tensorfold')
        self.stream(trace, chunks, 0.04, text)
        trace.event({'choices': [], 'usage': {'completion_tokens': tokens}})
        trace.finish('completed')

    def test_finished_replies_calibrate_the_estimate_for_their_model(self):
        for ident in 'abcde':
            self.finished(ident, 26, 130)  # 390 bytes, 130 tokens.
        self.assertEqual(state.tokens_per_byte('glm'), state.BYTE_TOKENS)  # 1,950 bytes are not yet 2 KiB.
        self.finished('f', 26, 130)
        self.assertAlmostEqual(state.tokens_per_byte('glm'), 1 / 3)
        trace = self.trace()
        self.stream(trace, 26, 0.04)
        self.assertAlmostEqual(trace.data['decodeTps'], 125.0, places=3)

    def test_one_reply_moves_the_calibration_only_part_of_the_way(self):
        for ident in 'abcdef':
            self.finished(ident, 26, 78)  # 0.2 tokens a byte.
        self.finished('g', 100, 408)  # Reasoning at 0.272 tokens a byte, 1,500 bytes.
        # Last writer wins would read 0.272, 1.36x high for the next prose reply.
        weight = sum(0.8 ** n * 390 for n in range(1, 7))
        self.assertAlmostEqual(state.tokens_per_byte('glm'), (0.2 * weight + 408) / (weight + 1500))
        self.assertLess(state.tokens_per_byte('glm'), 0.25)

    def test_a_tool_call_does_not_calibrate_the_estimate(self):
        trace = self.trace()
        for n in range(30):
            if n: self.clock.advance(0.04)
            trace.event(tool_chunk('Bash' if not n else None, '{"command": "ls"}'))
        trace.event({'choices': [], 'usage': {'completion_tokens': 40}})
        trace.finish('completed')
        self.assertNotIn('glm', vars(state)['TOKENS_PER_BYTE'])

    def synthetic(self, rate, per_event, tokens, wait=0.2, engine='vllm', count=False, llama_prompt_ms=None,
                  fields=('content',)):
        """A stream of 5-byte tokens at rate tok/s, per_event of them an event, after wait seconds."""
        trace = self.trace(engine)
        self.clock.advance(wait)
        done = 0
        while done < tokens:
            n = min(per_event, tokens - done)
            done += n
            event = {'choices': [{'index': 0, 'delta': {field: 'abcd ' * n for field in fields}}]}
            if count: event['usage'] = {'prompt_tokens': 30, 'completion_tokens': done}
            if llama_prompt_ms is not None:
                event['timings'] = {'predicted_n': done, 'predicted_ms': (done - 1) / rate * 1000,
                                    'prompt_n': 30, 'prompt_ms': llama_prompt_ms}
            trace.event(event)
            self.clock.advance(n / rate)
        trace.event({'choices': [], 'usage': {'prompt_tokens': 30, 'completion_tokens': tokens}})
        trace.finish('completed')
        return trace

    def test_a_fast_healthy_stream_keeps_its_first_token_time(self):
        for trace in (self.synthetic(550, 1, 400),  # vLLM, one token an event.
                      self.synthetic(450, 7, 400, count=True),  # Speculative decoding, seven tokens an event.
                      self.synthetic(550, 1, 30)):  # A short reply that fits in the first 55 ms.
            self.assertEqual((round(trace.data['ttftMs'], 3), trace.data['ttftSource']), (200.0, 'stream'))

    def test_a_runtimes_prompt_time_never_hides_a_measured_wait(self):
        # llama.cpp speculative decoding, 16 tokens a round at 400 tok/s, after two seconds in its queue: prompt_ms
        # (150) leaves out the wait the stream measured.
        trace = self.synthetic(400, 16, 400, wait=2.0, engine='llama.cpp', llama_prompt_ms=150.0)
        self.assertEqual((round(trace.data['ttftMs'], 3), trace.data['ttftSource']), (2000.0, 'stream'))
        self.assertAlmostEqual(trace.data['decodeTps'], 400.0, places=3)

    def test_reasoning_sent_in_both_fields_counts_once(self):
        self.assertEqual(state.generated_bytes({'reasoning_content': 'abcd ', 'reasoning': 'abcd '}), 5)
        trace = self.synthetic(250, 2, 400, fields=('reasoning_content', 'reasoning'))
        self.assertEqual((round(trace.data['ttftMs'], 3), trace.data['ttftSource']), (200.0, 'stream'))

    def held_start(self, engine='vllm', timings=None):
        """150 tokens in the first event at 5 s, then 50 one an event 20 ms apart to 6 s."""
        trace = self.trace(engine)
        self.clock.advance(5.0)
        trace.event(chunk('abcd' * 150))
        for _ in range(50):
            self.clock.advance(0.02)
            trace.event(chunk('abcd'))
        trace.event({'choices': [], 'usage': {'prompt_tokens': 20000, 'completion_tokens': 200}, **(timings or {})})
        trace.finish('completed')
        return trace

    def test_a_held_back_first_event_has_no_first_token_time_and_times_the_rest(self):
        # A quarter of the reply came after the first event, so it is no lump; timing all 200 tokens from 5 s read 199.
        trace = self.held_start()
        self.assertEqual((trace.data['ttftMs'], trace.data['ttftSource']), (None, None))
        self.assertAlmostEqual(trace.data['decodeTps'], 50.0, places=3)
        trace = self.held_start('llama.cpp', {'timings': {'prompt_n': 20000, 'prompt_ms': 900.0}})
        self.assertEqual((trace.data['ttftMs'], trace.data['ttftSource']), (900.0, 'runtime'))

    def test_a_held_prose_reply_sent_in_many_events_has_no_first_token_time(self):
        trace = self.trace('vllm')
        self.clock.advance(3.0)
        for _ in range(40):
            trace.event(chunk('abcd ' * 5))
            self.clock.advance(0.00002)
        trace.event({'choices': [], 'usage': {'completion_tokens': 200}})
        trace.finish('completed')
        self.assertEqual((trace.data['ttftMs'], trace.data['ttftSource']), (None, None))

    def test_tensorfold_timing_gives_a_lumped_tool_call_its_decode_rate(self):
        # GLM 5.3 Flash on TensorFold 1.1.9 through the gateway, 2026-11-13 (captures/.../gateway-chat_tool).
        trace = self.trace()
        self.clock.advance(0.555)
        trace.event(tool_chunk('get_weather'))
        self.clock.advance(0.00004)
        trace.event(tool_chunk(arguments='{"city": "Paris", "unit": "celsius"}'))
        trace.event({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                     'tensorfold': {'tokens_per_second': 94.70878288369839, 'seconds': 0.126704194,
                                    'prefill_seconds': 0.345015063, 'time_to_first_token': 0.345940774}})
        trace.event({'choices': [], 'usage': {'prompt_tokens': 178, 'completion_tokens': 13,
                                              'prompt_tokens_details': {'cached_tokens': 0}}})
        self.assertAlmostEqual(trace.data['decodeTps'], 94.709, places=3)
        self.assertFalse(trace.data['decodeTpsEstimated'])
        # The call took 127 ms to generate and arrived in 40 µs, so the engine's first token stands in.
        self.assertAlmostEqual(trace.data['ttftMs'], 345.940774, places=3)
        self.assertEqual(trace.data['ttftSource'], 'runtime')
        self.assertAlmostEqual(trace.data['promptMs'], 345.015063, places=3)
        self.assertIsNone(trace.data['promptTps'])  # 178 uncached tokens carry no prompt rate.

    def test_tensorfold_prefill_time_gives_a_long_prompt_its_rate(self):
        # GLM 5.3 Flash on TensorFold 1.1.9, 9,360-token prompt with 8,192 cached (captures/.../gateway-chat_long-cached).
        trace = self.trace()
        self.clock.advance(0.91)
        self.stream(trace, 20, 0.05)
        trace.event({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                     'tensorfold': {'tokens_per_second': 44.9, 'seconds': 0.95, 'prefill_seconds': 0.858, 'time_to_first_token': 0.859}})
        trace.event({'choices': [], 'usage': {'prompt_tokens': 9360, 'completion_tokens': 43,
                                              'prompt_tokens_details': {'cached_tokens': 8192}}})
        self.assertAlmostEqual(trace.data['promptTps'], 1168 / 0.858, places=3)
        self.assertEqual(trace.data['ttftSource'], 'stream')

    def test_tensorfold_mlx_counts_its_rate_over_decode_time_not_its_whole_request(self):
        # Qwen3.8-27B on TensorFold MLX reports seconds for the whole request (captures/.../direct-chat_prose-nothink).
        trace = self.trace('mlx')
        self.clock.advance(0.3)
        self.stream(trace, 75, 5.035 / 74)
        trace.event({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                     'tensorfold': {'tokens_per_second': 38.19848199757209, 'seconds': 5.324092624941841,
                                    'prefill_seconds': 0.29771487484686077, 'time_to_first_token': 0.2992644999176264}})
        trace.event({'choices': [], 'usage': {'prompt_tokens': 34, 'completion_tokens': 193}})
        self.assertAlmostEqual(trace.data['decodeTps'], 38.198, places=3)
        self.assertEqual(trace.data['decodeTokens'], 192)
        self.assertEqual(trace.data['ttftSource'], 'stream')
        self.assertAlmostEqual(trace.data['ttftMs'], 300.0, places=3)

    def test_tensorfold_first_token_time_stands_in_for_an_unstreamed_reply(self):
        trace = self.trace(stream=False)
        self.clock.advance(3.755)
        trace.event({'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'A long answer.'}}],
                     'usage': {'prompt_tokens': 25, 'completion_tokens': 162, 'prompt_tokens_details': {'cached_tokens': 0}},
                     'tensorfold': {'tokens_per_second': 45.5, 'seconds': 3.538, 'prefill_seconds': 0.151, 'time_to_first_token': 0.152}})
        self.assertAlmostEqual(trace.data['ttftMs'], 152.0, places=3)
        self.assertEqual(trace.data['ttftSource'], 'runtime')
        self.assertAlmostEqual(trace.data['decodeTps'], 45.5, places=3)
        self.assertIsNone(trace.data['promptTps'])  # 25 uncached tokens carry no prompt rate,
        self.assertAlmostEqual(trace.data['promptTpsAtLeast'], 25 / .151, places=3)  # only what it is at least.

    def test_a_cached_turns_few_new_prompt_tokens_carry_no_prompt_rate(self):
        trace = self.trace('llama.cpp')
        trace.event(chunk('Hi', timings={'prompt_n': 3, 'cache_n': 20000, 'prompt_ms': 40.0, 'prompt_per_second': 75.0,
                                         'predicted_n': 1, 'predicted_ms': 0.001}))
        self.assertIsNone(trace.data['promptTps'])
        self.assertEqual(trace.data['promptTokens'], 20003)
        self.assertEqual(trace.data['promptTpsAtLeast'], 75.0)
        trace.finish('completed')
        self.assertEqual(self.db.all('requests')[0]['promptTpsAtLeast'], 75.0)
        self.assertFalse(self.db.average_rates()['glm'].get('averagePrefillTps'), 'a bound never reaches the ledger')

    def test_a_long_prompt_has_a_rate_and_no_bound_and_an_estimate_has_neither(self):
        trace = self.trace('llama.cpp')
        trace.event(chunk('Hi', timings={'prompt_n': 9000, 'cache_n': 0, 'prompt_ms': 20000.0}))
        self.assertEqual((trace.data['promptTps'], trace.data['promptTpsAtLeast']), (450.0, None))
        for prompt in ({'prompt_n': 3, 'prompt_ms': 0.2}, {'prompt_n': 0, 'prompt_ms': 40.0}, {'prompt_n': 3, 'prompt_ms': 0}):
            trace.begin('/v1/chat/completions', {'stream': True}, 'llama.cpp')
            trace.event(chunk('Hi', timings={'cache_n': 0, **prompt}))
            self.assertEqual((trace.data['promptTps'], trace.data['promptTpsAtLeast']), (None, None), prompt)
        for source, bound in (('runtime', 500.0), ('counters', None)):
            trace.begin('/v1/chat/completions', {'stream': True}, 'vllm')
            trace.measured_prefill(9000, 500, 0, 1000, source=source)
            self.assertEqual((trace.data['promptTps'], trace.data['promptTpsAtLeast']), (None, bound))

    def test_omlx_times_its_replies_in_the_last_chunks_usage(self):
        # Recorded from oMLX on a Mac Studio: a 3,540-token prompt, then 23 tokens that it held back and sent at once.
        usage = {'prompt_tokens': 3540, 'completion_tokens': 23, 'total_tokens': 3563, 'input_tokens': 3540, 'output_tokens': 23,
                 'prompt_tokens_details': {'cached_tokens': 0}, 'completion_tokens_details': {'reasoning_tokens': 21},
                 'time_to_first_token': 1.68, 'time_to_first_visible_token': 1.68, 'total_time': 1.89, 'prompt_eval_duration': 1.68,
                 'generation_duration': 0.2, 'prompt_tokens_per_second': 2102.44, 'generation_tokens_per_second': 112.93}
        trace = self.trace('mlx')
        self.clock.advance(2.6)
        for text in ('\nThe', ' user asks for one word.', 'done'):
            trace.event(chunk(text)); self.clock.advance(0.002)
        trace.event({'choices': [], 'usage': usage})
        trace.finish('completed')
        self.assertAlmostEqual(trace.data['promptTps'], 2102.44, places=1)
        self.assertAlmostEqual(trace.data['promptMs'], 1683.76, places=1)
        self.assertAlmostEqual(trace.data['decodeTps'], 22 / 23 * 112.93, places=1)
        self.assertFalse(trace.data['decodeTpsEstimated'])
        self.assertEqual({k: round(v, 1) for k, v in self.db.average_rates()['glm'].items()}, {'averagePrefillTps': 2102.4, 'averageDecodeTps': 108.0})
        # A cached turn: only the new tokens were read. An older oMLX counts the reused ones in its speed too.
        cached = {**usage, 'prompt_tokens_details': {'cached_tokens': 2048}}
        for speed, ms in ((888.1, 1679.991), (2102.44, 1680.0), (None, 1680.0)):
            self.assertEqual(reported_timings({'usage': {**cached, 'prompt_tokens_per_second': speed}}),
                             {'cache_n': 2048, 'prompt_n': 1492, 'prompt_ms': ms, 'prompt_per_second': 888.1, 'predicted_n': 23, 'predicted_ms': 203.666, 'predicted_per_second': 112.93})
        # What it does not give is left out, and no time is no timing.
        self.assertEqual(reported_timings({'usage': {**usage, 'prompt_eval_duration': None, 'generation_duration': 0.2}}),
                         {'cache_n': 0, 'predicted_n': 23, 'predicted_ms': 203.666, 'predicted_per_second': 112.93})
        for silent in ({**usage, 'prompt_eval_duration': 0, 'generation_duration': 0.0}, {'prompt_tokens': 3540, 'completion_tokens': 23}, {}, None):
            self.assertIsNone(reported_timings({'usage': silent}))
        self.assertEqual(reported_timings({'usage': usage, 'timings': {'prompt_n': 3}}), {'prompt_n': 3})

    def test_a_running_count_measures_from_the_tokens_the_first_event_carried(self):
        trace = self.trace('vllm')
        for n in range(11):
            if n: self.clock.advance(0.1)
            trace.event(chunk('abc', usage={'prompt_tokens': 50, 'completion_tokens': 3 * (n + 1)}))
        self.assertAlmostEqual(trace.data['decodeTps'], 30.0, places=3)


if __name__ == '__main__':
    unittest.main()
