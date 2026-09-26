import { test } from 'node:test';
import assert from 'node:assert/strict';
import { elapsed, tokens } from '../lib/deck-api';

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
