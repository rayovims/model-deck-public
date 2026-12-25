import { elapsed } from './deck-api';
import type {
  DeckState,
  Disk,
  Engine,
  Lane,
  LoadProgress,
  Machine,
} from './deck-types';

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
type Placed = { machine?: string; machines?: string[]; nodes: number };
// A server that does not list a model's machines knows no more than the pair.
export function modelMachineIds(model: Placed, known?: Fleet) {
  if (model.machines?.length) return model.machines;
  const machine = model.machine || 'head';
  return model.nodes > 1
    ? groupOf(machine, known)?.members || [machine]
    : [machine];
}
function exactGroup(ids: string[], known?: Fleet) {
  return (known?.groups || [SPARK_PAIR]).find(
    (g) =>
      g.members.length === ids.length &&
      g.members.every((id) => ids.includes(id)),
  );
}
export function modelMachine(model: Placed, known?: Fleet) {
  const ids = modelMachineIds(model, known);
  if (ids.length === 1) return machineLabel(ids[0], known);
  const group = exactGroup(ids, known);
  if (group) return group.label;
  const sparks = ids.every(
    (id) =>
      (known?.machines.find((m) => m.id === id) || KNOWN[id])?.kind ===
      'dgx-spark',
  );
  return ids.length + (sparks ? ' DGX Sparks' : ' machines');
}
/** The ways a profile's name may repeat where it runs. */
export function placeNames(model: Placed, known?: Fleet) {
  const ids = modelMachineIds(model, known);
  const place = modelMachine(model, known);
  if (ids.length === 1)
    return [place, known?.machines.find((m) => m.id === ids[0])?.name || ''];
  return [
    place,
    exactGroup(ids, known)?.name || '',
    ids.length + ' Sparks',
    ids.length + 'x Sparks',
    ...(ids.length === 2 ? ['Both Sparks', 'Dual DGX Spark'] : []),
  ];
}
// Profile names often end with the machine in parentheses. Where the machine
// is shown beside the name, that suffix only repeats it.
export function modelTitle(model: Placed & { name: string }, known?: Fleet) {
  const suffix = /^(.*\S)\s+\(([^()]+)\)$/.exec(model.name);
  if (!suffix) return model.name;
  return placeNames(model, known).some(
    (name) => name && name.toLowerCase() === suffix[2].toLowerCase(),
  )
    ? suffix[1]
    : model.name;
}
export function destinationLabel(destinations: string[], known?: Fleet) {
  const pair = exactGroup(destinations, known);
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
/** Who a lane's operation keeps busy. Sparks beyond the pair share its lane. */
export function laneLabel(lane: Pick<Lane, 'machines'>, known?: Fleet) {
  const group = known?.groups.find((g) =>
    g.members.every((id) => lane.machines.includes(id)),
  );
  if (!group)
    return lane.machines.map((id) => machineLabel(id, known)).join(' and ');
  return lane.machines.length > group.members.length
    ? 'The DGX Spark cluster'
    : group.label;
}
/** What changing a profile on this machine unloads: its runtime restarts, which stops every model it runs. The changed
 * profile's own model is left out. */
export function reloadCost(
  state: DeckState,
  machine: string,
  known: Fleet,
  own: string[] = [],
) {
  const lane = laneFor(state, [machine]) || { machines: [machine] };
  // Loaded without a profile here. The restart stops it as well.
  const unlisted = (id: string) => {
    const at = state.runningModels?.find((r) => r.model === id);
    return (
      at && {
        id,
        name: id,
        nodes: 1,
        machine: at.machine,
        typicalLoadSeconds: null,
      }
    );
  };
  const stopped = state.residentModels
    ? state.running
        .filter((id) => !own.includes(id))
        .map((id) => state.models.find((m) => m.id === id) || unlisted(id))
        .filter((m) => m !== undefined)
        .filter((m) =>
          modelMachineIds(m, known).some((id) => lane.machines.includes(id)),
        )
    : [];
  if (!stopped.length) return null;
  const names = stopped.map((m) => modelTitle(m, known).replace(/ · /g, ', '));
  const seconds = stopped.reduce(
    (sum, m) => sum + (m.typicalLoadSeconds || Number.NaN),
    0,
  );
  const again = Number.isFinite(seconds)
    ? ` Loading ${names.length > 1 ? 'them' : 'it'} again takes about ${seconds < 60 ? Math.round(seconds) + ' s' : elapsed(seconds * 1000)}.`
    : '';
  return {
    unloads: stopped.map((m) => m.id),
    count: names.length + (names.length > 1 ? ' models' : ' model'),
    text: `${laneLabel(lane, known)} restarts its model runtime for this change, which unloads ${names.length > 1 ? names.slice(0, -1).join(', ') + ' and ' : ''}${names.at(-1)}.${again}`,
  };
}
/** How far a load is, or null while neither a time nor its runtime says anything. */
export function loadShare(loading: LoadProgress) {
  return loading.typicalSeconds || loading.fraction ? loading.fraction : null;
}
/** True while a load or control operation has these machines to itself. */
export function laneHeld(state: Pick<DeckState, 'lanes'>, machines: string[]) {
  return !!laneFor(state, machines)?.held;
}
