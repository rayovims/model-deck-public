import assert from 'node:assert/strict';
import { test } from 'node:test';
import { bridgePrefix, ownlightEnvironment } from '../lib/environment';

void test('existing bindings keep owner authentication and the old server connection', () => {
  const old = {
    MODEL_DECK_OWNER_EMAIL: 'owner@example.com',
    MODEL_DECK_BRIDGE_URL: 'https://fixture.invalid',
    MODEL_DECK_BRIDGE_KEY: 'fixture-only',
  };
  const upgraded = ownlightEnvironment(old);
  assert.equal(upgraded.OWNLIGHT_OWNER_EMAIL, old.MODEL_DECK_OWNER_EMAIL);
  assert.equal(upgraded.OWNLIGHT_BRIDGE_KEY, old.MODEL_DECK_BRIDGE_KEY);
  assert.equal(bridgePrefix(old), '/bridge/model-deck');
});

void test('Ownlight values take precedence, including deliberate removal of a setting', () => {
  const values = {
    MODEL_DECK_OWNER_EMAIL: 'old@example.com',
    OWNLIGHT_OWNER_EMAIL: '',
    OWNLIGHT_BRIDGE_URL: 'https://fixture.invalid',
  };
  assert.equal(ownlightEnvironment(values).OWNLIGHT_OWNER_EMAIL, '');
  assert.equal(bridgePrefix(values), '/bridge/ownlight');
  assert.equal(
    bridgePrefix({ ...values, OWNLIGHT_BRIDGE_PATH: '/bridge/model-deck' }),
    '/bridge/model-deck',
  );
  assert.equal(
    bridgePrefix({
      ...values,
      OWNLIGHT_BRIDGE_PATH: 'https://foreign.invalid',
    }),
    '/bridge/ownlight',
  );
});
