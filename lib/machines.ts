import type { DeckState, Disk, Engine, Lane, Machine } from './deck-types';

export type MachineKind =
  | 'dgx-spark'
  | 'mac-studio'
  | 'windows-pc'
  | 'linux-pc'
  | 'machine';
export type FleetMachine = {
  id: string;
  name: string;
  label: string;
  kind: MachineKind;
  group: string | null;
  standalone: boolean;
  online: boolean;
  telemetry: Machine | null;
  disk: Disk | null;
};
export type FleetGroup = {
  id: string;
  name: string;
  label: string;
  members: string[];
};
export type Fleet = { machines: FleetMachine[]; groups: FleetGroup[] };

const KNOWN: Record<string, { label: string; kind: MachineKind }> = {
  head: { label: 'Spark 1', kind: 'dgx-spark' },
  worker: { label: 'Spark 2', kind: 'dgx-spark' },
  'm3-ultra': { label: 'M3 Ultra', kind: 'mac-studio' },
};
// Guards without a machine registry number the Sparks in their telemetry while
// profiles, copies and disks name them by role.
const TELEMETRY_ALIASES: Record<string, string> = {
  'spark-1': 'head',
  'spark-2': 'worker',
};
const SPARK_PAIR: FleetGroup = {
  id: 'spark-pair',
  name: 'DGX Spark pair',
  label: 'Spark pair',
  members: ['head', 'worker'],
};
const ENGINE_LABELS: Record<string, string> = {
  vllm: 'vLLM',
  mlx: 'MLX',
  sglang: 'SGLang',
  ds4: 'DS4',
  ninfer: 'NInfer',
};

function shortName(name: string) {
  return name.replace(/^(NVIDIA )?DGX /, '').replace(/^Mac Studio /, '');
}
function kindOf(id: string, name: string): MachineKind {
  if (KNOWN[id]) return KNOWN[id].kind;
  if (/\bSpark\b/.test(name)) return 'dgx-spark';
  if (/^Mac\b/.test(name)) return 'mac-studio';
  return /\b(PC|Windows|desktop)\b/i.test(name) ? 'windows-pc' : 'machine';
}

export function fleet(
  state: Pick<DeckState, 'machines' | 'disks' | 'groups'>,
): Fleet {
  const machines = new Map<string, FleetMachine>();
  const entry = (id: string, name: string, source?: Machine) => {
    const existing = machines.get(id);
    if (existing) return existing;
    const created: FleetMachine = {
      id,
      name,
      label: source?.label || KNOWN[id]?.label || shortName(name),
      kind: source?.kind || kindOf(id, name),
      group: source?.group ?? null,
      standalone: source?.standalone ?? id !== 'worker',
      online: false,
      telemetry: null,
      disk: null,
    };
    machines.set(id, created);
    return created;
  };
  for (const reading of state.machines) {
    const stored = state.disks.some((d) => d.id === reading.id);
    const id = stored
      ? reading.id
      : TELEMETRY_ALIASES[reading.id] ||
        state.disks.find((d) => d.name === reading.name)?.id ||
        reading.id;
    const machine = entry(id, reading.name, reading);
    machine.telemetry = reading;
    machine.online = reading.online;
  }
  for (const disk of state.disks) {
    const machine = entry(disk.id, disk.name);
    machine.disk = disk;
    if (!machine.telemetry) machine.online = disk.online;
  }
  const groups =
    state.groups ||
    (machines.get('head')?.kind === 'dgx-spark' &&
    machines.get('worker')?.kind === 'dgx-spark'
      ? [SPARK_PAIR]
      : []);
  for (const group of groups)
    for (const id of group.members) {
      const machine = machines.get(id);
      if (machine && !machine.group) machine.group = group.id;
    }
  return { machines: [...machines.values()], groups };
}

export function machineLabel(id: string, known?: Fleet) {
  return (
    known?.machines.find((m) => m.id === id)?.label || KNOWN[id]?.label || id
  );
}
function groupOf(machine: string, known?: Fleet) {
  return (
    (known?.groups || [SPARK_PAIR]).find((g) => g.members.includes(machine)) ||
    null
  );
}
export function modelMachineIds(
  model: { machine?: string; nodes: number },
  known?: Fleet,
) {
  const machine = model.machine || 'head';
  return model.nodes > 1
    ? groupOf(machine, known)?.members || [machine]
    : [machine];
}
export function modelMachine(
  model: { machine?: string; nodes: number },
  known?: Fleet,
) {
  const machine = model.machine || 'head';
  return model.nodes > 1
    ? groupOf(machine, known)?.label || machineLabel(machine, known)
    : machineLabel(machine, known);
}
// Profile names often end with the machine in parentheses. Where the machine
// is shown beside the name, that suffix only repeats it.
export function modelTitle(
  model: { name: string; machine?: string; nodes: number },
  known?: Fleet,
) {
  const suffix = /^(.*\S)\s+\(([^()]+)\)$/.exec(model.name);
  if (!suffix) return model.name;
  const machine = model.machine || 'head';
  const names =
    model.nodes > 1
      ? [groupOf(machine, known)].flatMap((g) =>
          g
            ? [
                g.label,
                g.name,
                g.members.length + ' Sparks',
                'Both Sparks',
                'Dual DGX Spark',
              ]
            : [],
        )
      : [
          machineLabel(machine, known),
          known?.machines.find((m) => m.id === machine)?.name || '',
        ];
  return names.some(
    (name) => name && name.toLowerCase() === suffix[2].toLowerCase(),
  )
    ? suffix[1]
    : model.name;
}
export function destinationLabel(destinations: string[], known?: Fleet) {
  const pair = (known?.groups || [SPARK_PAIR]).find(
    (g) =>
      g.members.length === destinations.length &&
      g.members.every((id) => destinations.includes(id)),
  );
  if (pair) return pair.id === SPARK_PAIR.id ? 'Both Sparks' : pair.label;
  return destinations.map((id) => machineLabel(id, known)).join(' and ') || '—';
}
export function engineLabel(engine: string) {
  return ENGINE_LABELS[engine] || engine;
}
export function engineFor(format: string): Engine {
  if (format === 'ninfer') return 'ninfer';
  return format === 'gguf' ? 'llama.cpp' : format === 'mlx' ? 'mlx' : 'vllm';
}
export function formatLabel(format: string) {
  if (format === 'ninfer') return 'NInfer';
  return format === 'gguf' ? 'GGUF' : format === 'mlx' ? 'MLX' : 'Safetensors';
}

/** The admission lane serving all of these machines, if the guard reports lanes. */
export function laneFor(
  state: Pick<DeckState, 'lanes'>,
  machines: string[],
): Lane | null {
  return (
    state.lanes?.find((lane) =>
      machines.every((id) => lane.machines.includes(id)),
    ) ?? null
  );
}
/** True while a load or control operation has these machines to itself. */
export function laneHeld(state: Pick<DeckState, 'lanes'>, machines: string[]) {
  return !!laneFor(state, machines)?.held;
}
