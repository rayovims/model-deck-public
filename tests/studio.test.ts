import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  groupLoad,
  rowMemory,
  rowReading,
  runLabel,
  span,
  stepForm,
  studioMachineGroups,
  thumbOf,
  timecode,
  type StudioMachineRow,
} from '../lib/studio';
import { fleet } from '../lib/machines';

const row = (over: Partial<StudioMachineRow>): StudioMachineRow => ({
  name: '5090 GPU0',
  where: 'PC, RTX 5090',
  online: true,
  load: 90,
  mem_used: 25.4,
  mem_total: 31.8,
  activity: [],
  problem: '',
  machine: 'dual-5090',
  ...over,
});

void test('times read like a cue sheet', () => {
  assert.equal(timecode(0), '0:00.0');
  assert.equal(timecode(7.2), '0:07.2');
  assert.equal(timecode(187.44), '3:07.4');
  assert.equal(timecode(59.96), '1:00.0');
  assert.equal(timecode(null), '—');
  assert.equal(span(21.6), '21.6 s');
  assert.equal(span(187.4), '3 min 07 s');
  assert.equal(span(undefined), '—');
});

void test('a step is dashed only while a job runs it on that project', () => {
  const steps = { render: false, keyframes: true };
  const jobs = [{ project: 'duo', step: 'render' }];
  assert.equal(stepForm('render', steps, 'duo', jobs), 'changing');
  assert.equal(stepForm('render', steps, 'other', jobs), 'idle');
  assert.equal(stepForm('keyframes', steps, 'duo', jobs), 'live');
});

void test('studio rows gather under the deck machine they belong to', () => {
  const known = fleet({
    machines: [
      {
        id: 'dual-5090',
        name: 'Dual RTX 5090 desktop',
        label: 'Dual 5090',
        kind: 'windows-pc',
        role: 'standalone',
        online: true,
      },
    ],
    disks: [],
    groups: [],
  });
  const groups = studioMachineGroups(
    [
      row({}),
      row({ name: '5090 GPU1', load: 70 }),
      row({ name: 'spark3', where: 'DGX Spark', machine: null, load: null }),
    ],
    known,
  );
  assert.deepEqual(
    groups.map((g) => [g.label, g.rows.length, groupLoad(g)]),
    [
      ['Dual 5090', 2, 80],
      ['spark3', 1, null],
    ],
  );
  assert.equal(rowReading(row({})), '90% load, 25.4 of 31.8 GiB');
  assert.equal(
    rowReading(row({ online: false, problem: 'No ssh' })),
    'Not answering',
  );
  assert.equal(rowMemory(row({ mem_used: null })), '—');
});

void test('the run key names what it starts and thumbnails come from the bridge', () => {
  assert.equal(runLabel([]), 'Choose steps to run');
  assert.equal(runLabel(['render']), 'Render shots');
  assert.equal(runLabel(['assemble', 'stems', 'upscale']), 'Run 3 steps');
  assert.equal(
    thumbOf('studio/file/duo/keyframes/shot01.png', 320),
    '/api/deck/studio/thumb/duo/keyframes/shot01.png?w=320',
  );
});
