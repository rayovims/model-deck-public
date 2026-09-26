import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  destinationLabel,
  engineLabel,
  fleet,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
} from '../lib/machines';
import type { Disk, Machine } from '../lib/deck-types';

const disk = (id: string, name: string, online = true): Disk => ({
  id,
  name,
  online,
  total: 4e12,
  free: 1e12,
  reserved: 0,
});
const reading = (id: string, name: string, extra = {}): Machine => ({
  id,
  name,
  role: 'Standalone',
  online: true,
  memoryTotalGiB: 121,
  memoryAvailableGiB: 100,
  ...extra,
});
const disks = [
  disk('head', 'DGX Spark 1'),
  disk('worker', 'DGX Spark 2'),
  disk('m3-ultra', 'Mac Studio M3 Ultra', false),
];

void test('joins numbered Spark telemetry to the disks that name Sparks by role', () => {
  const known = fleet({
    machines: [
      reading('spark-1', 'DGX Spark 1'),
      reading('spark-2', 'DGX Spark 2'),
      reading('m3-ultra', 'Mac Studio M3 Ultra'),
    ],
    disks,
  });
  assert.deepEqual(
    known.machines.map((m) => [m.id, m.label, m.kind, m.group]),
    [
      ['head', 'Spark 1', 'dgx-spark', 'spark-pair'],
      ['worker', 'Spark 2', 'dgx-spark', 'spark-pair'],
      ['m3-ultra', 'M3 Ultra', 'mac-studio', null],
    ],
  );
  assert.equal(known.machines[0].telemetry?.id, 'spark-1');
  assert.equal(known.machines[2].disk?.id, 'm3-ultra');
  assert.equal(known.machines[2].online, true);
  assert.equal(known.machines[1].standalone, false);
});

void test('a machine the app has never heard of gets its label from its name', () => {
  const known = fleet({
    machines: [
      reading('mac-studio-2', 'Mac Studio M4 Max'),
      reading('lab-box', 'Garage workstation'),
    ],
    disks: [disk('mac-studio-2', 'Mac Studio M4 Max')],
  });
  assert.deepEqual(
    known.machines.map((m) => [m.label, m.kind, m.online]),
    [
      ['M4 Max', 'mac-studio', true],
      ['Garage workstation', 'machine', true],
    ],
  );
  assert.deepEqual(known.groups, []);
  assert.equal(machineLabel('mac-studio-2', known), 'M4 Max');
});

void test('registry records and groups from the guard win over inference', () => {
  const known = fleet({
    machines: [
      reading('head', 'DGX Spark 1', { label: 'Spark A', group: 'pair' }),
      reading('worker', 'DGX Spark 2', { label: 'Spark B', group: 'pair' }),
    ],
    disks: disks.slice(0, 2),
    groups: [
      {
        id: 'pair',
        name: 'Bench pair',
        label: 'Bench',
        members: ['head', 'worker'],
      },
    ],
  });
  assert.equal(machineLabel('head', known), 'Spark A');
  assert.equal(modelMachine({ machine: 'head', nodes: 2 }, known), 'Bench');
  assert.deepEqual(modelMachineIds({ nodes: 2 }, known), ['head', 'worker']);
  assert.equal(destinationLabel(['worker', 'head'], known), 'Bench');
});

void test('models name their machine or their pair', () => {
  const known = fleet({ machines: [], disks });
  assert.equal(modelMachine({ nodes: 1 }, known), 'Spark 1');
  assert.equal(
    modelMachine({ machine: 'm3-ultra', nodes: 1 }, known),
    'M3 Ultra',
  );
  assert.equal(
    modelMachine({ machine: 'head', nodes: 2 }, known),
    'Spark pair',
  );
  assert.equal(modelMachine({ machine: 'head', nodes: 2 }), 'Spark pair');
  assert.equal(destinationLabel(['head', 'worker']), 'Both Sparks');
  assert.equal(destinationLabel(['m3-ultra'], known), 'M3 Ultra');
  assert.equal(destinationLabel([]), '—');
});

void test('a machine suffix in a profile name is dropped only when it repeats the machine', () => {
  const known = fleet({ machines: [], disks });
  const title = (name: string, machine: string, nodes = 1) =>
    modelTitle({ name, machine, nodes }, known);
  assert.equal(
    title('Qwen3.8 Flash Next MLX (M3 Ultra)', 'm3-ultra'),
    'Qwen3.8 Flash Next MLX',
  );
  assert.equal(
    title('Qwen3.8 Flash Next NVFP4 (2 Sparks)', 'head', 2),
    'Qwen3.8 Flash Next NVFP4',
  );
  assert.equal(
    title('Qwen3.8 Flash Next MLX (M3 Ultra)', 'head'),
    'Qwen3.8 Flash Next MLX (M3 Ultra)',
  );
  assert.equal(
    title('DeepSeek V4 Flash (Dual DGX Spark TP=2, 1M)', 'head', 2),
    'DeepSeek V4 Flash (Dual DGX Spark TP=2, 1M)',
  );
  assert.equal(
    title('Qwen3.8-27B NVFP4 (SGLang, 262K)', 'head'),
    'Qwen3.8-27B NVFP4 (SGLang, 262K)',
  );
});

void test('each runtime is written the way its makers write it', () => {
  assert.equal(engineLabel('vllm'), 'vLLM');
  assert.equal(engineLabel('sglang'), 'SGLang');
  assert.equal(engineLabel('mlx'), 'MLX');
  assert.equal(engineLabel('llama.cpp'), 'llama.cpp');
});

void test('a Windows PC is inferred from its name and keeps its power state', () => {
  const known = fleet({
    machines: [
      reading('dual-5090', 'Dual RTX 5090 desktop', {
        power: { control: true, state: 'asleep', since: 0 },
        online: false,
      }),
    ],
    disks: [disk('dual-5090', 'Dual RTX 5090 desktop', false)],
  });
  assert.deepEqual(
    known.machines.map((m) => [
      m.label,
      m.kind,
      m.online,
      m.telemetry?.power?.state,
    ]),
    [['Dual RTX 5090 desktop', 'windows-pc', false, 'asleep']],
  );
});
