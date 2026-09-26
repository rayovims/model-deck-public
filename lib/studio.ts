import type { StateForm } from './instruments';
import type { Fleet, FleetMachine } from './machines';

export type StudioStep =
  | 'stems'
  | 'split'
  | 'voices'
  | 'keyframes'
  | 'render'
  | 'upscale'
  | 'assemble';
export type StudioSteps = Partial<Record<StudioStep, boolean>>;
export type StudioDeepSeek = {
  /** running, partly, stopped or unknown. */
  state: string;
  can_start: boolean;
  can_stop: boolean;
  blocked: string;
  action: {
    what: string;
    ok: boolean | null;
    message: string;
    at: number;
  } | null;
};
/** A running studio job as the fleet state carries it. */
export type StudioJobSummary = {
  id: string;
  project: string;
  label: string;
  step: string | null;
  steps: string[];
  groups: string[];
  started: number | null;
  machines: string[];
};
export type StudioState = {
  online: boolean;
  problem: string;
  updated: number | null;
  machine: string;
  jobs: StudioJobSummary[];
  deepseek: StudioDeepSeek | null;
};
export type StudioJob = {
  id: string;
  project: string;
  label: string;
  /** running, done, failed, stopped or unknown. */
  state: string;
  current: string | null;
  started: number;
  ended: number | null;
  exit_code: number | null;
  note: string;
  steps: string[];
  groups: string[];
};
export type StudioJobLog = {
  job: StudioJob | null;
  running: StudioJob[];
  log?: string;
  offset?: number;
  upscale?: { name: string; tail: string[] }[];
  now: number;
};
export type StudioProjectRow = {
  name: string;
  edited: number;
  seconds: number | null;
  shots: number;
  steps: StudioSteps;
  rendered: number;
  upscaled: number;
  status: string;
  thumb: string | null;
  final: string | null;
  error?: string;
};
export type StudioProjects = {
  projects: StudioProjectRow[];
  job: StudioJob | null;
};
export type StudioCharacter = {
  photo?: string;
  describe?: string;
  voice?: string;
  semitones?: number;
};
export type StudioShotSpec = {
  start: number;
  end: number;
  camera?: string;
  action?: string;
  motion_prompt?: string;
};
export type StudioProject = {
  name: string;
  project: {
    song?: string;
    characters?: { left?: StudioCharacter; right?: StudioCharacter };
    scene?: string;
    motion_prompt?: string;
    shots?: StudioShotSpec[];
  };
  steps: StudioSteps;
  keyframes: { shot: number; url: string; seed: number | null }[];
  shots: {
    shot: number;
    start: number;
    end: number;
    preview: string | null;
    rendered: boolean;
    upscaled: boolean;
  }[];
  final: string | null;
  final_preview: string | null;
  edited: number;
  job: StudioJob | null;
};
export type StudioMachineRow = {
  name: string;
  where: string;
  online: boolean;
  load?: number | null;
  mem_used?: number | null;
  mem_total?: number | null;
  activity: string[];
  problem: string;
  machine: string | null;
};
export type StudioMachines = {
  rows: StudioMachineRow[];
  deepseek: StudioDeepSeek | null;
  updated: number | null;
  now: number;
};

export const STUDIO_STEPS: {
  id: StudioStep;
  label: string;
  short: string;
  perShot: boolean;
}[] = [
  { id: 'stems', label: 'Separate vocals', short: 'Vocals', perShot: false },
  { id: 'split', label: 'Split singers', short: 'Split', perShot: false },
  { id: 'voices', label: 'Swap voices', short: 'Voices', perShot: false },
  {
    id: 'keyframes',
    label: 'Generate keyframes',
    short: 'Keyframes',
    perShot: true,
  },
  { id: 'render', label: 'Render shots', short: 'Render', perShot: true },
  { id: 'upscale', label: 'Upscale shots', short: 'Upscale', perShot: true },
  {
    id: 'assemble',
    label: 'Assemble final video',
    short: 'Final',
    perShot: false,
  },
];

/** The studio's links are paths under the owner API; the browser reaches them through the proxy. */
export function studioUrl(path: string | null | undefined) {
  return path ? '/api/deck/' + path : undefined;
}
export function thumbUrl(project: string, file: string, width = 480) {
  return `/api/deck/studio/thumb/${project}/${file}?w=${width}`;
}
/** A small JPEG of a project image the studio links as a file. */
export function thumbOf(link: string, width = 480) {
  return (
    '/api/deck/' +
    link.replace(/^studio\/file\//, 'studio/thumb/') +
    '?w=' +
    width
  );
}

/** Seconds as m:ss.s, the way a cue sheet writes a timecode. */
export function timecode(seconds: number | null | undefined) {
  if (seconds == null || !Number.isFinite(seconds)) return '—';
  const tenths = Math.round(seconds * 10);
  const minutes = Math.floor(tenths / 600);
  const rest = (tenths % 600) / 10;
  return `${minutes}:${rest < 10 ? '0' : ''}${rest.toFixed(1)}`;
}
/** A length in words: 7.2 s, 3 min 07 s. */
export function span(seconds: number | null | undefined) {
  if (seconds == null || !Number.isFinite(seconds)) return '—';
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, '0')} s`;
}
export function running(minutes: number) {
  if (minutes < 1) return 'under a minute';
  if (minutes < 60) return `${Math.floor(minutes)} min`;
  return `${Math.floor(minutes / 60)} h ${String(Math.floor(minutes % 60)).padStart(2, '0')} min`;
}

/** Solid when a step is done, dashed while a job runs it on this project, open otherwise. */
export function stepForm(
  step: StudioStep,
  steps: StudioSteps,
  project: string,
  jobs: { project: string; step: string | null }[],
): StateForm {
  if (jobs.some((job) => job.project === project && job.step === step))
    return 'changing';
  return steps[step] ? 'live' : 'idle';
}
export function stepWords(
  step: (typeof STUDIO_STEPS)[number],
  form: StateForm,
  counts?: { done: number; of: number },
) {
  if (form === 'changing') return `${step.label}, running now`;
  if (form === 'live') return `${step.label}, done`;
  return counts && counts.done
    ? `${step.label}, ${counts.done} of ${counts.of} shots`
    : `${step.label}, not done`;
}

export const JOB_WORDS: Record<string, string> = {
  running: 'Running',
  done: 'Finished',
  failed: 'Failed',
  stopped: 'Stopped',
  unknown: 'Outcome unknown',
};
export function jobForm(state: string): StateForm {
  if (state === 'running') return 'changing';
  if (state === 'done') return 'live';
  return state === 'failed' || state === 'unknown' ? 'unavailable' : 'idle';
}

export type StudioMachineGroup = {
  id: string;
  label: string;
  machine: FleetMachine | null;
  rows: StudioMachineRow[];
};
/** The studio's rows gathered under the deck machine each belongs to, in the studio's order. */
export function studioMachineGroups(
  rows: StudioMachineRow[],
  known: Fleet,
): StudioMachineGroup[] {
  const groups: StudioMachineGroup[] = [];
  for (const row of rows) {
    const id = row.machine || 'studio:' + row.name;
    let group = groups.find((g) => g.id === id);
    if (!group) {
      const machine = row.machine
        ? known.machines.find((m) => m.id === row.machine) || null
        : null;
      group = { id, label: machine?.label || row.name, machine, rows: [] };
      groups.push(group);
    }
    group.rows.push(row);
  }
  return groups;
}
/** One live number per machine: the mean GPU load across its studio rows. */
export function groupLoad(group: StudioMachineGroup) {
  const loads = group.rows
    .map((row) => row.load)
    .filter((load): load is number => typeof load === 'number');
  return loads.length
    ? Math.round(loads.reduce((sum, load) => sum + load, 0) / loads.length)
    : null;
}
export function rowReading(row: StudioMachineRow) {
  if (!row.online) return row.problem ? 'Not answering' : 'Offline';
  const parts = [
    typeof row.load === 'number' ? `${Math.round(row.load)}% load` : '',
    typeof row.mem_used === 'number' && typeof row.mem_total === 'number'
      ? `${row.mem_used.toFixed(1)} of ${row.mem_total.toFixed(1)} GiB`
      : '',
  ].filter(Boolean);
  return parts.length ? parts.join(', ') : '—';
}

export function rowMemory(row: StudioMachineRow) {
  return row.online &&
    typeof row.mem_used === 'number' &&
    typeof row.mem_total === 'number'
    ? `${row.mem_used.toFixed(1)} of ${row.mem_total.toFixed(1)} GiB in use`
    : '—';
}

/** How the run key names what it starts: the step itself, or how many. */
export function runLabel(steps: StudioStep[]) {
  if (!steps.length) return 'Choose steps to run';
  if (steps.length > 1) return `Run ${steps.length} steps`;
  return STUDIO_STEPS.find((s) => s.id === steps[0])?.label || 'Run';
}
