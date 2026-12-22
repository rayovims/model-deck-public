"""Pinned variants retain chat settings, tools and token accounting."""
import unittest
from types import SimpleNamespace

import support
from model_deck_server.settings import ModelSettings
from model_deck_server.deck import Deck


class VariantSettingsTests(unittest.TestCase):
    def setUp(self):
        self.original = 'deepseek-v4-flash-0731-tp2'
        self.variant = 'deepseek-v4-flash-0731-fast-tp2'
        self.deck = Deck.__new__(Deck)
        self.deck.db = SimpleNamespace(get=lambda *_: None)
        self.deck.s = SimpleNamespace(PROFILES={
            self.original: {'context': 1000000},
            self.variant: {'context': 1000000, 'sourceModel': self.original},
        }, CATALOG=support.config.load_catalog(self.catalog())[1], STREAM_PROGRESS_MODELS=frozenset())

    def catalog(self):
        path = support.Path(support.tempfile.mkdtemp()) / 'catalog.json'
        path.write_text(support.json.dumps(support.CATALOG))
        return path

    def test_variant_inherits_thinking_tools_and_vllm_metrics(self):
        caps = self.deck.capabilities(self.variant)
        self.assertTrue(caps['thinking'])
        self.assertTrue(caps['tools'])
        self.assertEqual(caps['effortLevels'], ['low', 'high', 'max'])
        self.assertEqual(caps['thinkingKey'], 'thinking')
        self.assertFalse(caps['contextEditable'])
        self.assertFalse(caps['parallelEditable'])
        self.assertEqual(self.deck.engine(self.variant), 'vllm')
        payload, _ = self.deck.live_fields(self.variant, {'stream': True})
        self.assertTrue(payload['stream_options']['continuous_usage_stats'])

    def test_thinking_setting_uses_the_deepseek_template_key(self):
        self.assertEqual(self.deck.reasoning_payload(self.variant,
                         {'thinking': False, 'reasoning_effort': 'low'}),
                         {'chat_template_kwargs': {'thinking': False,
                                                   'reasoning_effort': 'low'}})

    def test_existing_qualified_profiles_are_unchanged(self):
        self.assertEqual(self.deck.source_model(self.original), self.original)
        self.assertEqual(self.deck.engine(self.original), 'vllm')
        self.assertEqual(self.deck.source_model('unknown'), 'unknown')


if __name__ == '__main__':
    unittest.main()
