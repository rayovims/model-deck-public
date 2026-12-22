import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  cost,
  dayLabel,
  dollars,
  kilowattHours,
  priceBasis,
  seriesDay,
} from '../lib/usage';

void test('a cloud price is one figure until the unknown cache share makes it a range', () => {
  assert.equal(cost(null), '—');
  assert.equal(cost({ low: 1.231, high: 1.234 }), '$1.23');
  assert.equal(cost({ low: 0.72, high: 3.4 }), '$0.72 to $3.40');
  assert.equal(dollars(0.004), 'under 1¢');
  assert.equal(dollars(0), '$0.00');
});

void test('owner days keep their calendar date in every browser time zone', () => {
  assert.equal(dayLabel('2026-10-11'), 'Sun, Oct 11');
  assert.equal(dayLabel('2026-10-11', false), 'Oct 11');
  assert.equal(seriesDay('2026-10-11', '2026-10-11'), 1);
  assert.equal(seriesDay('2026-10-11', '2026-11-09'), 30);
});

void test('energy without readings is a dash, not zero', () => {
  assert.equal(kilowattHours(0, 0), '—');
  assert.equal(kilowattHours(1.234, 3600), '1.23 kWh');
  assert.equal(kilowattHours(12.34, 3600), '12.3 kWh');
});

void test('the price names its source', () => {
  const price = {
    name: 'Z.ai: GLM 5.3 Flash',
    input: 0.15,
    output: 0.5,
    cached: 0.03,
  };
  assert.equal(
    priceBasis({ ...price, provider: 'Z.AI', basis: 'maker' }),
    'Z.AI’s price',
  );
  assert.equal(
    priceBasis({ ...price, provider: null, basis: 'common' }),
    'the price most providers charge',
  );
});
