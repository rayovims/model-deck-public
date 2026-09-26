import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  loadedShare,
  needleFraction,
  rateFigure,
  ScaleCeiling,
  scaleLabel,
  scaleNumerals,
  scaleTicks,
  trackLabel,
  trackMark,
  trackPosition,
  trackStopIndex,
  type ModelStage,
} from '../lib/instruments';

const ceilings = [...ScaleCeiling.steps, 1000, 1200, 1400, 2000];

function close(actual: number, expected: number) {
  assert.ok(
    Math.abs(actual - expected) < 1e-9,
    `expected ${actual} to be ${expected}`,
  );
}

void test('nice picks the smallest step at or above the minimum', () => {
  assert.equal(ScaleCeiling.nice(-10), 25);
  assert.equal(ScaleCeiling.nice(0), 25);
  assert.equal(ScaleCeiling.nice(25), 25);
  assert.equal(ScaleCeiling.nice(25.01), 50);
  assert.equal(ScaleCeiling.nice(69.48), 100);
  assert.equal(ScaleCeiling.nice(100.08), 150);
  assert.equal(ScaleCeiling.nice(240), 300);
  assert.equal(ScaleCeiling.nice(401), 600);
  assert.equal(ScaleCeiling.nice(800), 800);
  for (const step of ScaleCeiling.steps)
    assert.equal(ScaleCeiling.nice(step), step);
});

void test('nice goes to the next multiple of 200 past the last step', () => {
  assert.equal(ScaleCeiling.nice(800.5), 1000);
  assert.equal(ScaleCeiling.nice(1000), 1000);
  assert.equal(ScaleCeiling.nice(1000.1), 1200);
  assert.equal(ScaleCeiling.nice(1399), 1400);
});

void test('fit gives room for 1.2 times the reading', () => {
  assert.equal(ScaleCeiling.fit(), 25);
  assert.equal(ScaleCeiling.fit(null), 25);
  assert.equal(ScaleCeiling.fit(Number.NaN), 25);
  assert.equal(ScaleCeiling.fit(Number.POSITIVE_INFINITY), 25);
  assert.equal(ScaleCeiling.fit(-40), 25);
  assert.equal(ScaleCeiling.fit(20.8), 25);
  assert.equal(ScaleCeiling.fit(21), 50);
  assert.equal(ScaleCeiling.fit(57.9), 100);
  assert.equal(ScaleCeiling.fit(83.3), 100);
  assert.equal(ScaleCeiling.fit(83.4), 150);
  assert.equal(ScaleCeiling.fit(700), 1000);
});

void test('major steps put every numeral on a whole number', () => {
  const expected: [number, number][] = [
    [25, 5],
    [50, 10],
    [100, 25],
    [150, 50],
    [200, 50],
    [300, 100],
    [400, 100],
    [600, 150],
    [800, 200],
    [1000, 250],
    [1400, 350],
  ];
  for (const [ceiling, major] of expected)
    assert.equal(ScaleCeiling.majorStep(ceiling), major, `ceiling ${ceiling}`);
  assert.equal(ScaleCeiling.majorStep(26), 10);
  assert.equal(ScaleCeiling.majorStep(401), 100.25);
  for (const ceiling of ceilings)
    for (const numeral of scaleNumerals(ceiling))
      assert.ok(Number.isInteger(numeral), `${numeral} on ${ceiling}`);
});

void test('minor steps halve small divisions and split wide ones in fifths', () => {
  const expected: [number, number][] = [
    [25, 2.5],
    [50, 5],
    [100, 5],
    [150, 10],
    [200, 10],
    [300, 20],
    [400, 20],
    [600, 30],
    [800, 40],
    [1000, 50],
  ];
  for (const [ceiling, minor] of expected)
    assert.equal(ScaleCeiling.minorStep(ceiling), minor, `ceiling ${ceiling}`);
  for (const ceiling of ceilings) {
    const intervals = ceiling / ScaleCeiling.minorStep(ceiling);
    assert.ok(
      intervals >= 10 && intervals <= 20,
      `${intervals} intervals on ${ceiling}`,
    );
  }
});

void test('hold rises at once when a reading needs more room', () => {
  assert.equal(ScaleCeiling.hold(25, 20.8), 25);
  assert.equal(ScaleCeiling.hold(25, 21), 50);
  assert.equal(ScaleCeiling.hold(100, 90), 150);
  assert.equal(ScaleCeiling.hold(50, 700), 1000);
});

void test('hold falls only when a reading fills at most half of a lower dial', () => {
  assert.equal(ScaleCeiling.hold(150, 70), 150);
  assert.equal(ScaleCeiling.hold(150, 50.5), 150);
  assert.equal(ScaleCeiling.hold(150, 50), 100);
  assert.equal(ScaleCeiling.hold(100, 25.1), 100);
  assert.equal(ScaleCeiling.hold(100, 25), 50);
  assert.equal(ScaleCeiling.hold(800, 30), 100);
  assert.equal(ScaleCeiling.hold(100, 0), 25);
  assert.equal(ScaleCeiling.hold(100, -3), 25);
});

void test('hold keeps the ceiling for a missing or non-finite reading', () => {
  assert.equal(ScaleCeiling.hold(150, null), 150);
  assert.equal(ScaleCeiling.hold(150, undefined), 150);
  assert.equal(ScaleCeiling.hold(150, Number.NaN), 150);
  assert.equal(ScaleCeiling.hold(150, Number.NEGATIVE_INFINITY), 150);
});

void test('hold does not rescale on every sample of a live stream', () => {
  let ceiling = ScaleCeiling.fit(40);
  assert.equal(ceiling, 50);
  const seen = [45, 38, 52, 47, null, 44, 20].map(
    (reading) => (ceiling = ScaleCeiling.hold(ceiling, reading)),
  );
  assert.deepEqual(seen, [100, 100, 100, 100, 100, 100, 50]);
});

void test('hold settles after one sample and always leaves room', () => {
  const readings = [0, 0.4, 3, 12.5, 20.8, 21, 41, 57.9, 83.4, 124, 333, 799];
  for (const ceiling of ceilings)
    for (const reading of readings) {
      const held = ScaleCeiling.hold(ceiling, reading);
      assert.equal(ScaleCeiling.hold(held, reading), held);
      assert.ok(held >= reading * 1.2, `${reading} on ${held}`);
      assert.equal(ScaleCeiling.nice(held), held);
    }
});

void test('ticks run from zero to full scale with majors under each numeral', () => {
  const hundred = scaleTicks(100);
  assert.equal(hundred.length, 21);
  assert.deepEqual(
    hundred.filter((tick) => tick.major).map((tick) => tick.fraction),
    [0, 0.25, 0.5, 0.75, 1],
  );
  const quarter = scaleTicks(25);
  assert.equal(quarter.length, 11);
  assert.equal(quarter.filter((tick) => tick.major).length, 6);
  for (const ceiling of ceilings) {
    const ticks = scaleTicks(ceiling);
    const majors = ticks.filter((tick) => tick.major);
    const numerals = scaleNumerals(ceiling);
    assert.deepEqual(ticks[0], { fraction: 0, major: true });
    assert.equal(ticks.at(-1)?.major, true);
    close(ticks.at(-1)?.fraction ?? 0, 1);
    assert.equal(majors.length, numerals.length, `ceiling ${ceiling}`);
    majors.forEach((tick, index) =>
      close(tick.fraction, numerals[index] / ceiling),
    );
  }
});

void test('a ceiling off the minor grid still ends on a major tick', () => {
  const ticks = scaleTicks(117);
  assert.equal(ticks.length, 13);
  assert.deepEqual(ticks.at(-1), { fraction: 1, major: true });
  assert.equal(scaleTicks(115).length, 12);
});

void test('numerals step by the major division', () => {
  assert.deepEqual(scaleNumerals(25), [0, 5, 10, 15, 20, 25]);
  assert.deepEqual(scaleNumerals(100), [0, 25, 50, 75, 100]);
  assert.deepEqual(scaleNumerals(150), [0, 50, 100, 150]);
  assert.deepEqual(scaleNumerals(600), [0, 150, 300, 450, 600]);
  assert.deepEqual(scaleNumerals(1000), [0, 250, 500, 750, 1000]);
});

void test('the needle stays on the dial', () => {
  assert.equal(needleFraction(50, 100), 0.5);
  assert.equal(needleFraction(-5, 100), 0);
  assert.equal(needleFraction(250, 100), 1);
});

void test('rate figures have one decimal and no figure without a reading', () => {
  assert.equal(rateFigure(57.94), '57.9');
  assert.equal(rateFigure(0), '0.0');
  assert.equal(rateFigure(1412), '1412.0');
  assert.equal(rateFigure(null), null);
  assert.equal(rateFigure(undefined), null);
  assert.equal(rateFigure(Number.NaN), null);
  assert.equal(rateFigure(Number.POSITIVE_INFINITY), null);
});

void test('the scale is spoken as one reading', () => {
  assert.equal(
    scaleLabel('live', 57.94),
    'Generation rate, 57.9 tokens per second',
  );
  assert.equal(
    scaleLabel('rest', 31.8),
    'Generation rate, Last reply, 31.8 tokens per second',
  );
  assert.equal(scaleLabel('off', 57.9), 'Generation rate, No reading');
  assert.equal(scaleLabel('live', null), 'Generation rate, No reading');
  assert.equal(scaleLabel('rest', Number.NaN), 'Generation rate, No reading');
});

void test('the model track places its mark on the four stops', () => {
  const stages: [ModelStage, number, number, string][] = [
    ['onDisk', 0, 0, 'solid'],
    [{ loading: null }, 1, 1 / 3, 'dashed'],
    ['ready', 2, 2 / 3, 'solid'],
    ['answering', 3, 1, 'signal'],
  ];
  for (const [stage, index, position, mark] of stages) {
    assert.equal(trackStopIndex(stage), index);
    close(trackPosition(stage), position);
    assert.equal(trackMark(stage), mark);
  }
});

void test('a load with an estimate fills its share of the first span', () => {
  assert.equal(loadedShare({ loading: 0.4 }), 0.4);
  close(trackPosition({ loading: 0.4 }), 0.4 / 3);
  assert.equal(loadedShare({ loading: 1.7 }), 1);
  close(trackPosition({ loading: 1.7 }), 1 / 3);
  assert.equal(loadedShare({ loading: -0.2 }), 0);
  assert.equal(trackPosition({ loading: -0.2 }), 0);
  assert.equal(loadedShare({ loading: Number.NaN }), null);
  close(trackPosition({ loading: Number.NaN }), 1 / 3);
  assert.equal(loadedShare({ loading: null }), null);
  assert.equal(loadedShare('ready'), null);
});

void test('the model track is spoken as its stage', () => {
  assert.equal(trackLabel('onDisk'), 'Model stage, On disk');
  assert.equal(trackLabel({ loading: null }), 'Model stage, Loading');
  assert.equal(trackLabel({ loading: 0.4 }), 'Model stage, Loading, about 40%');
  assert.equal(
    trackLabel({ loading: 0.004 }),
    'Model stage, Loading, about 0%',
  );
  assert.equal(trackLabel('ready'), 'Model stage, Ready');
  assert.equal(trackLabel('answering'), 'Model stage, Answering');
});
