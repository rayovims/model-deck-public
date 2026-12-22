import asyncio
import unittest
from unittest.mock import patch
import support
from model_deck_server import tuning as deck_tuning
from model_deck_server.tuning import (ACTIVATION_GIB, GIB, RUNTIME_SHARE, bounds, clamp, fleet_memory_gib,
                         kv_bytes_per_token, recommend, shape_from_config, shape_from_gguf)

# Qwen3.8-scale attention: 64 layers, 8 key/value heads, 128-wide heads.
SHAPE = {'layers': 64, 'kvHeads': 8, 'headDim': 128, 'contextMax': 262144,
         'architecture': 'qwen4_exp', 'quantization': 'modelopt', 'cacheBytes': 2}


class ShapeTests(unittest.TestCase):
    def test_config_uses_the_text_tower_of_a_vision_checkpoint(self):
        shape = shape_from_config({'vision_config': {'num_hidden_layers': 27},
                                   'text_config': {'num_hidden_layers': 64, 'num_attention_heads': 64,
                                                   'num_key_value_heads': 8, 'hidden_size': 8192,
                                                   'max_position_embeddings': 262144, 'model_type': 'qwen4_exp',
                                                   'torch_dtype': 'bfloat16'}})
        self.assertEqual(shape['layers'], 64)
        self.assertEqual(shape['headDim'], 128)
        self.assertEqual(shape['cacheBytes'], 2)

    def test_a_hybrid_checkpoint_counts_only_its_full_attention_layers(self):
        # Qwen3.8 Flash Next: 48 layers, every fourth one full attention.
        shape = shape_from_config({
            'dtype': 'bfloat16', 'quantization_config': {'quant_method': 'modelopt'},
            'text_config': {'num_hidden_layers': 48, 'num_attention_heads': 24,
                            'num_key_value_heads': 2, 'head_dim': 256, 'hidden_size': 2560,
                            'max_position_embeddings': 262144, 'model_type': 'qwen4_exp_text',
                            'layer_types': ['full_attention' if i % 4 == 3 else 'linear_attention'
                                            for i in range(48)]}})
        self.assertEqual(shape['layers'], 12)
        self.assertEqual(kv_bytes_per_token(shape), 24576)
        # The settings the verified two-Spark runtime actually launches with.
        settings, _ = recommend(shape, 124 * GIB, 121, 'vllm', True, nodes=2)
        self.assertEqual(settings['context'], 262144)
        self.assertEqual(settings['parallel'], 4)
        self.assertLessEqual(abs(settings['memoryFraction'] - 0.72), 0.05)

    def test_a_checkpoint_without_an_attention_shape_is_refused(self):
        self.assertIsNone(shape_from_config({'model_type': 'mystery'}))
        self.assertIsNone(shape_from_gguf({'general.architecture': 'llama'}))

    def test_gguf_metadata_reads_the_grouped_query_head_count(self):
        shape = shape_from_gguf({'general.architecture': 'llama', 'llama.block_count': 32,
                                 'llama.attention.head_count': 32, 'llama.attention.head_count_kv': 8,
                                 'llama.embedding_length': 4096, 'llama.context_length': 131072})
        self.assertEqual((shape['layers'], shape['kvHeads'], shape['headDim']), (32, 8, 128))
        self.assertEqual(shape['cacheBytes'], 1)


class BudgetTests(unittest.TestCase):
    def test_kv_bytes_per_token_covers_both_key_and_value(self):
        self.assertEqual(kv_bytes_per_token(SHAPE), 2 * 64 * 8 * 128 * 2)

    def test_the_fleet_budget_follows_the_smallest_machine_in_use(self):
        machines = [{'online': True, 'memoryTotalGiB': 121, 'memoryAvailableGiB': 90},
                    {'online': True, 'memoryTotalGiB': 100, 'memoryAvailableGiB': 60}]
        self.assertEqual(fleet_memory_gib(machines, 1), (121, 90))
        self.assertEqual(fleet_memory_gib(machines, 2), (100, 60))
        self.assertEqual(fleet_memory_gib(machines[:1], 2), (None, None))
        self.assertEqual(fleet_memory_gib([{'online': False, 'memoryTotalGiB': 121}], 1), (None, None))

    def test_a_loaded_model_does_not_shrink_its_own_replacement(self):
        idle, _ = recommend(SHAPE, 40 * GIB, 121, 'vllm', False, free_gib=110)
        loaded, facts = recommend(SHAPE, 40 * GIB, 121, 'vllm', False, free_gib=14)
        self.assertEqual(idle, loaded)
        self.assertEqual(facts['freeGiBNow'], 14)


class RecommendTests(unittest.TestCase):
    def test_the_cache_it_recommends_fits_the_runtime_share(self):
        settings, facts = recommend(SHAPE, 60 * GIB, 121, 'vllm', False)
        per_token = kv_bytes_per_token(SHAPE) / GIB
        self.assertLessEqual(settings['context'] * settings['parallel'] * per_token,
                             121 * RUNTIME_SHARE - ACTIVATION_GIB - 60)
        self.assertEqual(facts['weightsGiBPerMachine'], 60.0)
        self.assertEqual(settings['memoryFraction'], round(RUNTIME_SHARE, 2))

    def test_a_tight_machine_halves_parallelism_to_keep_a_usable_window(self):
        roomy, _ = recommend(SHAPE, 62 * GIB, 121, 'vllm', False)
        self.assertEqual((roomy['parallel'], roomy['context']), (4, 16384))
        tight, _ = recommend(SHAPE, 76 * GIB, 121, 'vllm', False)
        self.assertEqual(tight['parallel'], 1)
        self.assertGreaterEqual(tight['context'], 8192)

    def test_a_checkpoint_larger_than_the_machine_still_answers_in_bounds(self):
        settings, _ = recommend(SHAPE, 200 * GIB, 121, 'vllm', False)
        self.assertEqual(settings['context'], 512)
        self.assertEqual(settings['parallel'], 1)

    def test_the_model_context_ceiling_is_never_exceeded(self):
        shape = {**SHAPE, 'contextMax': 32768}
        settings, facts = recommend(shape, 10 * GIB, 121, 'vllm', False)
        self.assertEqual(settings['context'], 32768)
        self.assertEqual(facts['contextCeiling'], 32768)

    def test_two_machines_split_the_weights_and_the_cache(self):
        one, _ = recommend(SHAPE, 120 * GIB, 121, 'vllm', False, nodes=1)
        two, _ = recommend(SHAPE, 120 * GIB, 121, 'vllm', False, nodes=2)
        self.assertGreater(two['context'] * two['parallel'], one['context'] * one['parallel'])

    def test_the_streaming_loader_needs_a_large_checkpoint_and_an_image_that_has_it(self):
        big, _ = recommend(SHAPE, 60 * GIB, 121, 'vllm', False, streamer=True)
        small, _ = recommend(SHAPE, 4 * GIB, 121, 'vllm', False, streamer=True)
        without, _ = recommend(SHAPE, 60 * GIB, 121, 'vllm', False, streamer=False)
        gguf, _ = recommend(SHAPE, 60 * GIB, 121, 'llama.cpp', False, streamer=True)
        self.assertEqual(big['loadFormat'], 'runai_streamer')
        self.assertEqual(small['loadFormat'], 'auto')
        self.assertEqual(without['loadFormat'], 'auto')
        self.assertNotIn('loadFormat', gguf)

    def test_an_image_limit_is_offered_only_where_the_runtime_takes_one(self):
        vllm, _ = recommend(SHAPE, 20 * GIB, 121, 'vllm', True)
        llama, _ = recommend(SHAPE, 20 * GIB, 121, 'llama.cpp', True)
        self.assertEqual(vllm['maxImages'], 64)
        self.assertNotIn('maxImages', llama)


    def test_a_pinned_runtime_only_offers_what_a_profile_can_change(self):
        settings, facts = recommend(SHAPE, 124 * GIB, 121, 'vllm', True, nodes=2,
                                    parallel_max=4, pinned=True)
        limits = bounds(facts, 'vllm', True, parallel_max=4, pinned=True)
        self.assertEqual(set(settings), {'context', 'parallel'})
        self.assertEqual(set(limits), {'context', 'parallel'})
        self.assertLessEqual(settings['parallel'], 4)
        self.assertEqual(limits['parallel'], [1, 4])
        self.assertEqual(clamp({'parallel': 9, 'memoryFraction': 0.85}, settings, limits),
                         {**settings, 'parallel': 4})


class ClampTests(unittest.TestCase):
    def setUp(self):
        self.computed, self.facts = recommend(SHAPE, 40 * GIB, 121, 'vllm', True)
        self.limits = bounds(self.facts, 'vllm', True)

    def test_an_answer_outside_the_bounds_is_pulled_back_in(self):
        result = clamp({'context': 1_000_000, 'parallel': 99, 'memoryFraction': 0.99, 'maxImages': 500},
                       self.computed, self.limits)
        self.assertEqual(result['context'], self.facts['contextCeiling'])
        self.assertEqual(result['parallel'], 16)
        self.assertEqual(result['memoryFraction'], 0.85)
        self.assertEqual(result['maxImages'], 64)

    def test_only_a_known_loader_is_accepted(self):
        self.assertEqual(
            clamp({'loadFormat': 'auto'}, self.computed, self.limits)['loadFormat'], 'auto')
        for bad in ('tensorizer; rm -rf /', 'dummy', 42, None):
            self.assertEqual(
                clamp({'loadFormat': bad}, self.computed, self.limits)['loadFormat'],
                self.computed['loadFormat'])

    def test_unknown_keys_and_wrong_types_keep_the_computed_value(self):
        result = clamp({'cpu': True, 'cmd': 'rm -rf /', 'context': 'huge', 'parallel': True},
                       self.computed, self.limits)
        self.assertEqual(result, self.computed)

    def test_a_missing_answer_keeps_the_computed_settings(self):
        self.assertEqual(clamp(None, self.computed, self.limits), self.computed)


REVIEW = {'claudeBinary': '/opt/claude/bin/claude', 'model': 'claude-review-model'}


class ClaudeTests(unittest.TestCase):
    def setUp(self):
        self.computed, self.facts = recommend(SHAPE, 40 * GIB, 121, 'vllm', False)
        self.limits = bounds(self.facts, 'vllm', False)

    def ask(self, stdout, code=0):
        class Process:
            returncode = code
            async def communicate(self): return stdout, b''
            def kill(self): pass
            async def wait(self): pass
        async def spawn(*args, **kwargs):
            self.argv = args
            return Process()
        with patch.object(deck_tuning.asyncio, 'create_subprocess_exec', spawn):
            return asyncio.run(deck_tuning.ask_claude(REVIEW, self.facts, self.computed, self.limits, 'vllm', False))

    def test_a_bounded_answer_is_returned_as_given_and_clamped_by_the_caller(self):
        answer, note = self.ask(b'Here you go:\n{"settings": {"parallel": 2}, "note": "Fewer sequences, longer context."}')
        self.assertEqual(answer, {'parallel': 2})
        self.assertEqual(note, 'Fewer sequences, longer context.')
        self.assertEqual((self.argv[0], self.argv[self.argv.index('--model') + 1]), (REVIEW['claudeBinary'], REVIEW['model']))
        settings = clamp(answer, self.computed, self.limits)
        self.assertEqual(settings['parallel'], 2)
        self.assertEqual(settings['context'], self.computed['context'])

    def test_an_answer_clamps_against_the_memory_reading_of_the_moment(self):
        answer, _ = self.ask(b'{"settings": {"parallel": 8}, "note": "More agents."}')
        roomy, roomy_facts = recommend(SHAPE, 40 * GIB, 121, 'vllm', False)
        tight, tight_facts = recommend(SHAPE, 40 * GIB, 72, 'vllm', False)
        self.assertEqual(clamp(answer, roomy, bounds(roomy_facts, 'vllm', False))['parallel'], 8)
        self.assertEqual(clamp(answer, tight, bounds(tight_facts, 'vllm', False))['context'],
                         tight['context'])

    def test_prose_instead_of_json_leaves_the_arithmetic_alone(self):
        settings, note = self.ask(b'I would use a bigger context.')
        self.assertIsNone(settings)
        self.assertIn('arithmetic', note)

    def test_a_failed_run_leaves_the_arithmetic_alone(self):
        settings, note = self.ask(b'', code=1)
        self.assertIsNone(settings)
        self.assertIn('arithmetic', note)

    def test_a_missing_claude_binary_is_reported_not_raised(self):
        async def spawn(*args, **kwargs): raise OSError('no such file')
        with patch.object(deck_tuning.asyncio, 'create_subprocess_exec', spawn):
            settings, note = asyncio.run(deck_tuning.ask_claude(REVIEW, self.facts, self.computed, self.limits, 'vllm', False))
        self.assertIsNone(settings)
        self.assertIn('not installed', note)


if __name__ == '__main__':
    unittest.main()
