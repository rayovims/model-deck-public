import assert from 'node:assert/strict';
import { test } from 'node:test';
import { modelDeckEnvironment } from '../lib/environment';

void test('settings named OWNLIGHT_ still configure an upgraded deployment', () => {
  const upgraded = modelDeckEnvironment({
    OWNLIGHT_OWNER_EMAIL: 'owner@example.com',
    OWNLIGHT_BRIDGE_KEY: 'fixture-only',
  });
  assert.equal(upgraded.MODEL_DECK_OWNER_EMAIL, 'owner@example.com');
  assert.equal(upgraded.MODEL_DECK_BRIDGE_KEY, 'fixture-only');
});

void test('MODEL_DECK_ settings win, including one deliberately left empty', () => {
  const values = {
    OWNLIGHT_OWNER_EMAIL: 'old@example.com',
    MODEL_DECK_OWNER_EMAIL: '',
  };
  assert.equal(modelDeckEnvironment(values).MODEL_DECK_OWNER_EMAIL, '');
});
