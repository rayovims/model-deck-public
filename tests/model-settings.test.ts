import test from 'node:test';
import assert from 'node:assert/strict';
import {
  modelDefaults,
  openCodeConfig,
  reasoningBody,
} from '../lib/model-settings';
import type { Model } from '../lib/deck-types';
const model = {
  id: 'gpt-oss-120b',
  name: 'GPT-OSS',
  context: 131072,
  defaults: {
    temperature: 0.3,
    top_p: 0.9,
    seed: 7,
    max_tokens: 8192,
    reasoning_effort: 'high',
  },
  capabilities: {
    effortLevels: ['low', 'medium', 'high'],
    thinking: false,
    contextEditable: true,
    contextMax: 131072,
    contextNote: '',
  },
} as Model;
void test('OpenCode exports actual LAN IDs and correct adapter wire options', () => {
  const config = openCodeConfig(
    'http://192.168.1.124:9292/v1',
    model,
    'Bench Rig',
  );
  assert.equal(config.provider['model-deck'].name, 'Bench Rig LAN');
  assert.equal(config.model, 'model-deck/gpt-oss-120b');
  assert.equal(config.small_model, config.model);
  const provider = config.provider['model-deck'];
  assert.deepEqual(provider.options, {
    baseURL: 'http://192.168.1.124:9292/v1',
  });
  const profile = provider.models[model.id];
  assert.deepEqual(profile.limit, { context: 131072, output: 8192 });
  assert.deepEqual(profile.options, {
    temperature: 0.3,
    top_p: 0.9,
    seed: 7,
    chat_template_kwargs: { reasoning_effort: 'high' },
  });
  assert.deepEqual(profile.variants?.low, {
    chat_template_kwargs: { reasoning_effort: 'low' },
  });
  assert.ok(!JSON.stringify(config).includes('apiKey'));
});
void test('DS4 OpenCode effort uses SDK camel case while native template kwargs keep snake case', () => {
  const ds4 = {
    ...model,
    capabilities: {
      ...model.capabilities!,
      reasoningFormat: 'top-level' as const,
      thinking: true,
      effortLevels: ['low', 'high', 'max'],
    },
  };
  assert.deepEqual(reasoningBody(ds4, 'max', false), {
    reasoningEffort: 'max',
    enable_thinking: false,
  });
  const deepseek = {
    ...ds4,
    capabilities: {
      ...ds4.capabilities,
      reasoningFormat: 'template' as const,
      thinkingKey: 'thinking' as const,
    },
  };
  assert.deepEqual(reasoningBody(deepseek, 'max', false), {
    chat_template_kwargs: { reasoning_effort: 'max', thinking: false },
  });
});
void test('unknown models get no invented effort variants and small windows get usable output', () => {
  const unknown = {
    ...model,
    context: 2048,
    defaults: undefined,
    capabilities: undefined,
  };
  assert.equal(modelDefaults(unknown).max_tokens, 512);
  const config = openCodeConfig('http://fixture/v1', unknown, 'Model Deck');
  assert.equal(
    config.provider['model-deck'].models[unknown.id].variants,
    undefined,
  );
});
