import { test } from 'node:test';
import assert from 'node:assert/strict';
import { elapsed, tokens } from '../lib/deck-api';
import { memoryChoice } from '../lib/memory-choice';

void test('elapsed never rounds into the next unit', () => {
  assert.equal(elapsed(999.4), '999 ms');
  assert.equal(elapsed(999.5), '1.0 s');
  assert.equal(elapsed(59949), '59.9 s');
  assert.equal(elapsed(59950), '1m 0s');
  assert.equal(elapsed(59999), '1m 0s');
  assert.equal(elapsed(61500), '1m 1s');
  assert.equal(elapsed(NaN), '—');
});

void test('tokens shows a dash for a missing or invalid count', () => {
  assert.equal(tokens(null), '—');
  assert.equal(tokens(NaN), '—');
  assert.equal(tokens(Infinity), '—');
  assert.equal(tokens(4096), '4,096');
});

void test('a memory choice keeps what the guard suggests and still reads an older guard', () => {
  const model = {
    id: 'glm',
    name: 'GLM',
    nodes: 4,
    machine: 'head',
    estimatedGiB: 112,
  };
  const older = {
    token: 'c'.repeat(48),
    model: 'qwen',
    name: 'Qwen',
    requiredGiB: 90,
    machines: ['Spark 1', 'Spark 2'].map((name) => ({
      name,
      availableGiB: 8,
      neededGiB: 82,
    })),
    models: [model],
  };
  assert.equal(memoryChoice(older)?.suggested, undefined);
  assert.equal(memoryChoice(older)?.models[0].nodes, 4);
  const machines = ['Spark 1', 'Spark 2', 'Spark 3', 'Spark 4'];
  const plan = memoryChoice({
    ...older,
    models: [{ ...model, machines, active: 1, secret: 'left out' }],
    suggested: ['glm', 'not-a-candidate'],
  });
  assert.deepEqual(plan?.suggested, ['glm']);
  assert.deepEqual(plan?.models, [{ ...model, machines, active: 1 }]);
  assert.deepEqual(memoryChoice({ ...older, suggested: [] })?.suggested, []);
  for (const broken of [
    { suggested: 'glm' },
    { suggested: [7] },
    { models: [{ ...model, active: -1 }] },
    { models: [{ ...model, machines: 'Spark 1' }] },
  ])
    assert.equal(memoryChoice({ ...older, ...broken }), undefined);
});
