import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  destinationLabel,
  engineLabel,
  fleet,
  laneLabel,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
  reloadCost,
} from '../lib/machines';
import type { DeckState, Disk, Machine } from '../lib/deck-types';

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

void test('a model across more Sparks than the pair names how many, and an older server still means the pair', () => {
  const sparks = ['head', 'worker', 'spark-3', 'spark-4'];
  const known = fleet({
    machines: sparks.map((id, i) => reading(id, `DGX Spark ${i + 1}`)),
    disks: [],
  });
  const wide = { machine: 'head', machines: sparks, nodes: 4 };
  assert.deepEqual(modelMachineIds(wide, known), sparks);
  assert.equal(modelMachine(wide, known), '4 DGX Sparks');
  assert.equal(
    modelMachine({ ...wide, machines: sparks.slice(0, 3), nodes: 3 }, known),
    '3 DGX Sparks',
  );
  assert.equal(
    modelMachine({ ...wide, machines: sparks.slice(0, 2), nodes: 2 }, known),
    'Spark pair',
  );
  assert.equal(
    modelMachine({ machines: ['spark-3'], nodes: 1 }, known),
    'Spark 3',
  );
  assert.equal(
    modelMachine({ ...wide, machines: ['head', 'gone'], nodes: 2 }, known),
    '2 machines',
  );
  // The server lists no machines for a model whose machine left the registry.
  assert.equal(
    modelMachine({ machine: 'gone', machines: [], nodes: 1 }, known),
    'gone',
  );
  assert.deepEqual(modelMachineIds({ nodes: 4 }, known), ['head', 'worker']);
  const title = (name: string) => modelTitle({ ...wide, name }, known);
  for (const place of ['4 Sparks', '4x Sparks', '4 DGX Sparks'])
    assert.equal(title(`GLM Q4_K_S (${place})`), 'GLM Q4_K_S');
  assert.equal(title('GLM Q4_K_S (2 Sparks)'), 'GLM Q4_K_S (2 Sparks)');
});

void test('a lane is named by all the machines it keeps busy', () => {
  const sparks = ['head', 'worker', 'spark-3', 'spark-4'];
  const known = fleet({
    machines: sparks.map((id, i) => reading(id, `DGX Spark ${i + 1}`)),
    disks,
  });
  const label = (machines: string[]) => laneLabel({ machines }, known);
  assert.equal(label(sparks), 'The DGX Spark cluster');
  assert.equal(label(sparks.slice(0, 2)), 'Spark pair');
  assert.equal(label(['m3-ultra']), 'M3 Ultra');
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

void test('a profile change names the loaded models its machine loses', () => {
  const ids = ['head', 'worker', 'spark-3', 'spark-4', 'm3-ultra'];
  const model = (id: string, name: string, extra = {}) => ({
    id,
    name,
    machine: 'head',
    nodes: 1,
    ...extra,
  });
  const state = {
    residentModels: true,
    machines: ids.map((id, i) =>
      reading(id, i < 4 ? `DGX Spark ${i + 1}` : 'Mac Studio M3 Ultra'),
    ),
    disks: [],
    lanes: [
      { id: 'head', machines: ids.slice(0, 4) },
      { id: 'm3-ultra', machines: ['m3-ultra'] },
    ],
    running: ['glm', 'muse', 'nano', 'stray'],
    models: [
      model('glm', 'GLM-5.4 754B · Q4_K_S', {
        machines: ids.slice(0, 4),
        nodes: 4,
        typicalLoadSeconds: 462,
      }),
      model('muse', 'Muse Glimmer 1.5 30B', { typicalLoadSeconds: 21 }),
      model('nano', 'NemoChonk-Nano 95B', {
        machine: 'm3-ultra',
        typicalLoadSeconds: 12,
      }),
      model('small', 'Not loaded'),
    ],
  } as unknown as DeckState;
  const known = fleet(state);
  assert.deepEqual(reloadCost(state, 'spark-3', known), {
    unloads: ['glm', 'muse'],
    count: '2 models',
    text: 'The DGX Spark cluster restarts its model runtime for this change, which unloads GLM-5.4 754B, Q4_K_S and Muse Glimmer 1.5 30B. Loading them again takes about 8m 3s.',
  });
  assert.equal(
    reloadCost(state, 'head', known, ['glm'])?.text,
    'The DGX Spark cluster restarts its model runtime for this change, which unloads Muse Glimmer 1.5 30B. Loading it again takes about 21 s.',
  );
  assert.equal(reloadCost(state, 'm3-ultra', known, ['nano']), null);
  // The server refuses the change until every loaded model there is named, also one that has no profile.
  const stray = {
    ...state,
    running: [...state.running, 'by-hand'],
    runningModels: [{ model: 'by-hand', machine: 'm3-ultra', state: 'ready' }],
  };
  assert.deepEqual(reloadCost(stray, 'm3-ultra', known, ['nano']), {
    unloads: ['by-hand'],
    count: '1 model',
    text: 'M3 Ultra restarts its model runtime for this change, which unloads by-hand.',
  });
  assert.deepEqual(reloadCost(stray, 'head', known)?.unloads, ['glm', 'muse']);
  assert.equal(
    reloadCost({ ...state, residentModels: undefined }, 'head', known),
    null,
  );
});
