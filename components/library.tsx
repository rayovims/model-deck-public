'use client';
import { MemoryCancelled, useModelMemory } from './model-memory';
import { useId, useRef, useState } from 'react';
import { StoragePanel } from './storage';
import {
  destinationLabel,
  engineFor,
  engineLabel,
  fleet,
  formatLabel,
  laneFor,
  laneHeld,
  laneLabel,
  loadShare,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
  placeNames,
  reloadCost,
  type Fleet,
  type FleetMachine,
} from '@/lib/machines';
import { averageRate } from '@/lib/live-metrics';
import { Box, Gauge, Search, Settings2, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { useMediaQuery } from '@/hooks/use-mobile';
import { Choice, EmptyView, ErrorBox } from './deck-controls';
import {
  InstrumentRow,
  ModelTrack,
  StateMark,
  type ModelStage,
  type StateForm,
} from './instruments';
import { fleetSections, memoryReading } from './machines';
import { ModelSettings } from './model-settings';
import {
  NInferControls,
  ninferDefaults,
  ninferMissing,
} from './ninfer-controls';
import { bytes, deckApi, elapsed, rate, tokens } from '@/lib/deck-api';
import { modelDefaults } from '@/lib/model-settings';
import type {
  Artifact,
  DeckState,
  Lane,
  Model,
  RequestTrace,
  Tuning,
} from '@/lib/deck-types';
import { useProductName } from './product-name';
export type ConfirmAction = {
  title: string;
  description: string;
  label: string;
  cancel?: string;
  action: () => Promise<void>;
};

// The profile pane sits beside the list from this width; below it, each row
// keeps its own settings and remove controls.
const SPLIT_QUERY = '(min-width: 1200px)';
const HELD_REASONS: Record<string, [string, string]> = {
  load: ['is loading this model', 'is loading another model'],
  unload: ['is unloading this model', 'is unloading a model'],
  configure: ['is updating this profile', 'is updating a profile'],
  'remove-profile': ['is removing this profile', 'is removing a profile'],
};
const GROUPINGS = [
  { value: 'machine', label: 'Grouped by machine' },
  { value: 'stage', label: 'Grouped by stage' },
];

function listed(names: string[]) {
  return names.length > 1
    ? names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1]
    : names.join('');
}
function counted(count: number, one: string, many: string) {
  return count + ' ' + (count === 1 ? one : many);
}
function readable(text: string) {
  return text.replace(/ · /g, ', ');
}
function compactTokens(value: number) {
  return new Intl.NumberFormat('en-US', {
    notation: 'compact',
    maximumFractionDigits: 0,
  }).format(value);
}
// Profile names often end with facts the row already states, such as
// "(llama.cpp, 262K)". Only the displayed name drops those parts.
function rowTitle(model: Model, known: Fleet) {
  const title = readable(modelTitle(model, known));
  const suffix = /^(.*\S)\s+\(([^()]+)\)$/.exec(title);
  if (!suffix) return title;
  const stated = [engineLabel(model.engine), ...placeNames(model, known)].map(
    (fact) => fact.toLowerCase(),
  );
  const kept = suffix[2]
    .split(',')
    .map((part) => part.trim())
    .filter((part) => {
      const size = /^(\d+(?:\.\d+)?)([KM])$/i.exec(part);
      if (!size) return !stated.includes(part.toLowerCase());
      const value =
        Number(size[1]) * (size[2].toUpperCase() === 'M' ? 1e6 : 1e3);
      return Math.abs(value - model.context) > model.context * 0.06;
    });
  return kept.length ? `${suffix[1]} (${kept.join(', ')})` : suffix[1];
}
function profileDetails(model: Model, title: string, place: string) {
  const format = readable(model.format);
  const details = [
    title.toLowerCase().includes(format.toLowerCase()) ? '' : format,
    model.managed ? 'personal profile' : '',
    model.capabilities?.vision ? 'reads images' : '',
    model.capabilities?.tools ? 'uses web tools' : '',
    place,
  ]
    .filter(Boolean)
    .join(', ');
  return details.charAt(0).toUpperCase() + details.slice(1);
}
function capabilityWords(model: Model) {
  const words = [
    model.capabilities?.vision ? 'reads images' : '',
    model.capabilities?.tools ? 'uses web tools' : '',
  ].filter(Boolean);
  if (!words.length) return 'Text only';
  const text = words.join(', ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
function parallelWords(model: Model) {
  return model.concurrency > 1
    ? model.concurrency + ' in parallel'
    : 'one request at a time';
}
function loadDuration(seconds: number) {
  return seconds < 60 ? Math.round(seconds) + ' s' : elapsed(seconds * 1000);
}
function stageForm(stage: ModelStage): StateForm {
  if (stage === 'onDisk') return 'idle';
  if (typeof stage !== 'string') return 'changing';
  return 'live';
}
function powerWords(machine: FleetMachine) {
  const power = machine.telemetry?.power?.state;
  if (power === 'asleep') return 'is asleep';
  if (power === 'waking') return 'is waking up';
  if (power === 'sleeping') return 'is going to sleep';
  return 'is offline';
}
// The head of a machine group reads its members' free memory in one line:
// "17 and 19 GiB free of 122 each".
function memoryWords(machines: FleetMachine[]) {
  const readings = machines.map((machine) => ({
    machine,
    reading: memoryReading(machine),
  }));
  const complete = readings.flatMap(({ machine, reading }) =>
    reading ? [{ machine, reading }] : [],
  );
  if (complete.length === readings.length && complete.length) {
    const totals = new Set(complete.map((r) => Math.round(r.reading.total)));
    const kind = complete.every((r) => r.reading.gpu)
      ? ' GiB GPU memory free of '
      : ' GiB free of ';
    if (totals.size === 1)
      return (
        listed(complete.map((r) => String(Math.round(r.reading.free)))) +
        kind +
        [...totals][0] +
        (complete.length > 1 ? ' each' : '')
      );
    return complete
      .map(
        (r) =>
          `${Math.round(r.reading.free)} of ${Math.round(r.reading.total)} GiB free on ${r.machine.label}`,
      )
      .join(', ');
  }
  return readings
    .map(({ machine, reading }) =>
      reading
        ? `${Math.round(reading.free)} GiB free on ${machine.label}`
        : machine.online
          ? `${machine.label} has no memory reading`
          : `${machine.label} ${powerWords(machine)}`,
    )
    .join(', ');
}
function average(values: (number | null | undefined)[]) {
  const known = values.filter(
    (value): value is number => value != null && Number.isFinite(value),
  );
  return known.length
    ? known.reduce((sum, value) => sum + value, 0) / known.length
    : null;
}

type Group = {
  key: string;
  title: string;
  count: string;
  memory: string | null;
  rows: Model[];
};

export function Library({
  state,
  traces,
  refresh,
  notify,
  onChat,
  confirm,
  onDiscover,
  onMachine,
}: {
  state: DeckState;
  traces: RequestTrace[];
  refresh: () => void;
  notify: (text: string, tone?: 'success' | 'failure') => void;
  onChat: (model: string) => void;
  confirm: (action: ConfirmAction) => void;
  onDiscover: () => void;
  onMachine?: (id: string) => void;
}) {
  const appName = useProductName();
  const headingId = useId();
  const wide = useMediaQuery(SPLIT_QUERY);
  const [query, setQuery] = useState(''),
    [tab, setTab] = useState('profiles'),
    [engine, setEngine] = useState('all'),
    [grouping, setGrouping] = useState('machine'),
    [selected, setSelected] = useState<string | null>(null),
    [artifact, setArtifact] = useState<Artifact | null>(null),
    [settingsModel, setSettingsModel] = useState<string | null>(null),
    [name, setName] = useState(''),
    [context, setContext] = useState('8192'),
    [cpu, setCpu] = useState(false),
    [fraction, setFraction] = useState('0.80'),
    [eager, setEager] = useState(false),
    [images, setImages] = useState('4'),
    [tuning, setTuning] = useState<Tuning | null>(null),
    [tuneBusy, setTuneBusy] = useState(false),
    [busy, setBusy] = useState(false),
    [createError, setCreateError] = useState(''),
    [storageDestination, setStorageDestination] = useState('head');
  const [ninfer, setNinfer] = useState(ninferDefaults(''));
  const tuneRun = useRef(0);
  const known = fleet(state);
  const memory = useModelMemory(known);
  const filtering = query !== '' || engine !== 'all';
  const models = state.models.filter(
    (m) =>
      (engine === 'all' || m.engine === engine) &&
      (m.name + ' ' + m.id).toLowerCase().includes(query.toLowerCase()),
  );
  const settingsTarget = state.models.find((m) => m.id === settingsModel);
  const chosen = state.models.find((m) => m.id === selected);
  const loadedCount = state.models.filter((m) =>
    state.running.includes(m.id),
  ).length;
  function stageOf(m: Model): ModelStage {
    if (state.loading?.model === m.id)
      return { loading: loadShare(state.loading) };
    if (!state.running.includes(m.id)) return 'onDisk';
    return state.runtime?.some(
      (counters) => counters.model === m.id && counters.requestsProcessing > 0,
    )
      ? 'answering'
      : 'ready';
  }
  const active = (m: Model) => stageOf(m) !== 'onDisk';
  const byActivity = (a: Model, b: Model) =>
    Number(active(b)) - Number(active(a));
  const loaded = models.filter(active);
  const onDisk = models.filter((m) => !active(m));
  const sections = fleetSections(known);
  // A profile belongs to the group its machine is part of, so a model that
  // runs on one member lists under the pair with "<label> only".
  function groupKey(m: Model) {
    const [first] = modelMachineIds(m, known);
    const section = sections.find((s) =>
      s.kind === 'group'
        ? s.group.members.includes(first)
        : s.machine.id === first,
    );
    return section
      ? section.kind === 'group'
        ? 'group-' + section.group.id
        : section.machine.id
      : 'machine-' + first;
  }
  function placeWords(m: Model) {
    const ids = modelMachineIds(m, known);
    if (grouping === 'stage') return modelMachine(m, known);
    const group = known.groups.find((g) => g.members.includes(ids[0]));
    if (!group || ids.length === group.members.length) return '';
    return (
      modelMachine(m, known) +
      (ids.length < group.members.length ? ' only' : '')
    );
  }
  const groups: Group[] =
    grouping === 'stage'
      ? [
          {
            key: 'loaded',
            title: 'Loaded',
            count: counted(loaded.length, 'model', 'models'),
            memory: null,
            rows: loaded,
          },
          {
            key: 'disk',
            title: 'On disk',
            count: counted(onDisk.length, 'profile', 'profiles'),
            memory: null,
            rows: onDisk,
          },
        ].filter((g) => g.rows.length)
      : [
          ...sections.map((section) => {
            const key =
              section.kind === 'group'
                ? 'group-' + section.group.id
                : section.machine.id;
            const rows = models
              .filter((m) => groupKey(m) === key)
              .sort(byActivity);
            const machines =
              section.kind === 'group' ? section.members : [section.machine];
            return {
              key,
              title:
                section.kind === 'group'
                  ? section.group.label
                  : section.machine.label,
              count: counted(rows.length, 'profile', 'profiles'),
              memory: memoryWords(machines),
              rows,
            };
          }),
          ...[...new Set(models.map(groupKey))]
            .filter((key) => key.startsWith('machine-'))
            .map((key) => {
              const rows = models
                .filter((m) => groupKey(m) === key)
                .sort(byActivity);
              return {
                key,
                title: modelMachine(rows[0], known),
                count: counted(rows.length, 'profile', 'profiles'),
                memory: null,
                rows,
              };
            }),
        ].filter((g) => g.rows.length);
  function heldReason(lane: Lane, model: string | null) {
    const reason = HELD_REASONS[lane.operation || ''];
    return (
      laneLabel(lane, known) +
      ' ' +
      (reason
        ? reason[model !== null && lane.model === model ? 0 : 1]
        : lane.operation?.startsWith('delete')
          ? 'is deleting files'
          : 'is busy with another operation')
    );
  }
  function rowNote(m: Model) {
    const loading = state.loading;
    if (loading?.model === m.id) {
      const share = loadShare(loading);
      return (
        'Loading' +
        (share === null
          ? ''
          : `, about ${Math.round(Math.min(1, Math.max(0, share)) * 100)}%`) +
        (share !== null && loading.source === 'time'
          ? ', estimated from its typical load time'
          : '')
      );
    }
    const ids = modelMachineIds(m, known);
    const lane = laneFor(state, ids);
    if (lane?.held) return heldReason(lane, m.id);
    const away = known.machines.find(
      (machine) => ids.includes(machine.id) && !machine.online,
    );
    if (!away) return null;
    const power = away.telemetry?.power?.state;
    return power === 'asleep'
      ? `${away.label} is asleep. Wake it to load this model.`
      : power === 'waking'
        ? `${away.label} is waking up.`
        : `${away.label} is offline.`;
  }
  function typicalLoadSeconds(m: Model) {
    const reported =
      'typicalLoadSeconds' in m
        ? m.typicalLoadSeconds
        : state.loading?.model === m.id
          ? state.loading.typicalSeconds
          : null;
    return typeof reported === 'number' &&
      Number.isFinite(reported) &&
      reported > 0
      ? reported
      : null;
  }
  // The guard builds an MLX profile on a Mac that holds the copy, a GGUF
  // profile on the head or else on a Mac or Windows PC that holds it, and every
  // other profile on the head.
  function profileMachineId(a: Artifact) {
    const kind = (id: string) => known.machines.find((m) => m.id === id)?.kind;
    const id =
      a.format === 'mlx'
        ? a.destinations.find((d) => kind(d) === 'mac-studio')
        : a.format === 'ninfer'
          ? a.destinations.find((d) => kind(d) === 'windows-pc')
          : (a.destinations.find((d) => d === 'head') ??
            (a.format === 'gguf'
              ? a.destinations.find(
                  (d) => kind(d) === 'mac-studio' || kind(d) === 'windows-pc',
                )
              : undefined));
    return id ?? null;
  }
  function profileMachine(a: Artifact) {
    const id = profileMachineId(a);
    return id ? machineLabel(id, known) : null;
  }
  // Only a load or control operation on a model's own machine holds its controls.
  function held(m: Model) {
    return laneHeld(state, modelMachineIds(m, known));
  }
  function profileHeld(a: Artifact) {
    const id = profileMachineId(a);
    return !!id && laneHeld(state, [id]);
  }
  function artifactNote(a: Artifact) {
    const id = profileMachineId(a);
    if (!id)
      return a.format === 'mlx'
        ? 'Create profile needs a copy on a Mac Studio.'
        : a.format === 'ninfer'
          ? 'Create profile needs a copy on a PC with NInfer installed.'
          : a.format === 'gguf'
            ? `Create profile needs a copy on ${machineLabel('head', known)}, a Mac Studio or a Windows PC.`
            : `Create profile needs a copy on ${machineLabel('head', known)}.`;
    const lane = laneFor(state, [id]);
    return lane?.held ? heldReason(lane, null) : null;
  }
  async function control(action: string, body: unknown) {
    await deckApi('models/' + action, 'POST', body);
    refresh();
  }
  async function load(model: Model) {
    try {
      await memory.run('models/load', { model: model.id });
      refresh();
      notify('Loading ' + model.name + '. Progress appears above.', 'success');
    } catch (e) {
      if (!(e instanceof MemoryCancelled)) notify((e as Error).message);
    }
  }
  function unload(m: Model) {
    const typical = typicalLoadSeconds(m);
    confirm({
      title: `Unload ${rowTitle(m, known)}?`,
      description:
        'It frees its memory on ' +
        listed(modelMachineIds(m, known).map((id) => machineLabel(id, known))) +
        '.' +
        (typical
          ? ` Loading it again takes about ${loadDuration(typical)}.`
          : ''),
      label: 'Unload model',
      cancel: 'Keep it loaded',
      action: () => control('unload', { model: m.id }),
    });
  }
  function removeProfile(m: Model) {
    const cost = reloadCost(state, modelMachineIds(m, known)[0], known, [m.id]);
    confirm({
      title: 'Remove this runtime profile?',
      description:
        'The downloaded model files will stay in your library.' +
        (cost ? ' ' + cost.text : ''),
      label: cost ? `Unload ${cost.count} and remove` : 'Remove profile',
      cancel: 'Keep profile',
      action: async () => {
        await control('remove-profile', {
          model: m.id,
          ...(cost ? { unloads: cost.unloads } : {}),
        });
        setSelected((current) => (current === m.id ? null : current));
      },
    });
  }
  function create(a: Artifact) {
    setArtifact(a);
    setName(a.repo.split('/')[1]);
    setContext(a.format === 'ninfer' ? '131072' : '8192');
    const cards =
      known.machines.find((m) => m.id === profileMachineId(a))?.telemetry
        ?.gpus || [];
    const card = [...cards]
      .filter((g) => g.name.includes('5090'))
      .sort((a, b) => a.memoryUsedGiB - b.memoryUsedGiB)[0];
    setNinfer(ninferDefaults(a.files[0]?.name || '', card?.index));
    setCpu(false);
    setFraction('0.80');
    setEager(false);
    setImages('4');
    setTuning(null);
    setCreateError('');
    tuneRun.current += 1;
  }
  async function tune() {
    if (!artifact) return;
    const run = (tuneRun.current += 1);
    setTuneBusy(true);
    setCreateError('');
    function apply(result: Tuning) {
      setTuning(result);
      setContext(String(result.settings.context));
      if (result.settings.memoryFraction !== undefined)
        setFraction(String(result.settings.memoryFraction));
      if (result.settings.maxImages !== undefined)
        setImages(String(result.settings.maxImages));
    }
    try {
      let result = (await deckApi('models/tune', 'POST', {
        artifactId: artifact.id,
      })) as Tuning;
      if (tuneRun.current !== run) return;
      apply(result);
      setTuneBusy(false);
      // The server's review outlives the proxy's deadline, so it is collected here.
      for (let attempt = 0; result.reviewing && attempt < 20; attempt++) {
        await new Promise((resolve) => setTimeout(resolve, 4000));
        if (tuneRun.current !== run) return;
        result = (await deckApi('models/tune', 'POST', {
          artifactId: artifact.id,
        })) as Tuning;
        if (tuneRun.current !== run) return;
        apply(result);
      }
    } catch (e) {
      if (tuneRun.current === run) setCreateError((e as Error).message);
    } finally {
      if (tuneRun.current === run) setTuneBusy(false);
    }
  }
  async function configure() {
    if (!artifact) return;
    setBusy(true);
    setCreateError('');
    try {
      const missing = artifact.format === 'ninfer' ? ninferMissing(ninfer) : '';
      if (missing) throw new Error(missing);
      await control('configure', {
        artifactId: artifact.id,
        name,
        engine: engineFor(artifact.format),
        context: Number(context),
        cpu,
        memoryFraction: Number(fraction),
        eager,
        ...(artifact.format === 'ninfer'
          ? { ninfer, parallel: 2, machine: profileMachineId(artifact) }
          : {}),
        ...(tuning?.settings.parallel
          ? { parallel: tuning.settings.parallel }
          : {}),
        ...(tuning?.limits.maxImages ? { maxImages: Number(images) } : {}),
        ...(tuning?.settings.loadFormat
          ? { loadFormat: tuning.settings.loadFormat }
          : {}),
        ...(createCost ? { unloads: createCost.unloads } : {}),
      });
      tuneRun.current += 1;
      setArtifact(null);
      notify(
        'Creating the runtime profile. It will appear after the runtime verifies it.',
        'success',
      );
    } catch (e) {
      setCreateError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function choose(id: string) {
    setSelected((current) => (current === id ? null : id));
  }
  function actionButtons(m: Model, size: 'sm' | 'default') {
    const running = state.running.includes(m.id);
    // Its runtime is up and its load waits only for the first answer. An unload ends that wait.
    const unanswered =
      state.loading?.model === m.id &&
      state.runningModels?.some((r) => r.model === m.id && r.state === 'ready');
    const blocked = state.locked || (held(m) && !unanswered);
    return (
      <>
        <Button
          variant={running ? 'secondary' : 'outline'}
          size={size}
          aria-label={'Chat with ' + m.name}
          onClick={() => onChat(m.id)}
        >
          Chat
        </Button>
        {running ? (
          <Button
            variant="outline"
            size={size}
            disabled={blocked}
            onClick={() => unload(m)}
          >
            Unload
          </Button>
        ) : (
          <Button
            variant="secondary"
            size={size}
            disabled={blocked}
            onClick={() => void load(m)}
          >
            Load
          </Button>
        )}
      </>
    );
  }
  function profileRow(m: Model) {
    const title = rowTitle(m, known);
    const machine = modelMachine(m, known);
    const details = profileDetails(m, title, placeWords(m));
    const note = rowNote(m);
    const picked = wide === true && m.id === selected;
    const blocked = state.locked || held(m);
    return (
      <TableRow key={m.id} data-selected={picked || undefined}>
        <TableCell data-label="Model" className="library-model">
          {wide === true ? (
            <button
              type="button"
              className="library-model-title"
              aria-pressed={picked}
              onClick={() => choose(m.id)}
            >
              {title}
            </button>
          ) : (
            <strong className="library-model-title">{title}</strong>
          )}
          <p className="library-facts">
            {[
              machine,
              engineLabel(m.engine),
              compactTokens(m.context) + ' context',
              parallelWords(m),
            ].join(', ')}
          </p>
          {details && <p className="library-details">{details}</p>}
          {note && <p className="library-note">{note}</p>}
        </TableCell>
        <TableCell data-label="Runtime">{engineLabel(m.engine)}</TableCell>
        <TableCell data-label="Context" className="numeric">
          {m.context.toLocaleString('en-US')}
        </TableCell>
        <TableCell data-label="Parallel" className="numeric">
          {m.concurrency || 1}
        </TableCell>
        <TableCell data-label="Stage" className="library-stage">
          <ModelTrack stage={stageOf(m)} labels="all" />
        </TableCell>
        <TableCell data-label="Controls">
          <div className="table-actions">
            {wide !== true && (
              <>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={'Settings for ' + m.name}
                  onClick={() => setSettingsModel(m.id)}
                >
                  <Settings2 />
                </Button>
                {m.managed && (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    disabled={blocked}
                    aria-label={'Remove profile ' + m.name}
                    onClick={() => removeProfile(m)}
                  >
                    <Trash2 />
                  </Button>
                )}
              </>
            )}
            {actionButtons(m, 'sm')}
          </div>
        </TableCell>
      </TableRow>
    );
  }
  function profileGroup(group: Group) {
    const id = headingId + group.key;
    return (
      <section className="library-group" aria-labelledby={id} key={group.key}>
        <header className="library-group-head">
          <h2 id={id} className="library-group-title">
            {group.title} <span>{group.count}</span>
          </h2>
          {group.memory && <p>{group.memory}</p>}
        </header>
        <Table className="model-table" aria-labelledby={id}>
          <TableHeader>
            <TableRow>
              <TableHead>Model</TableHead>
              <TableHead>Runtime</TableHead>
              <TableHead className="numeric">Context</TableHead>
              <TableHead className="numeric">Parallel</TableHead>
              <TableHead>Stage</TableHead>
              <TableHead>
                <span className="sr-only">Controls</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>{group.rows.map(profileRow)}</TableBody>
        </Table>
      </section>
    );
  }
  function paneStatus(m: Model) {
    const stage = stageOf(m);
    const machine = modelMachine(m, known);
    if (typeof stage !== 'string') {
      const share =
        stage.loading != null && Number.isFinite(stage.loading)
          ? `, about ${Math.round(Math.min(1, Math.max(0, stage.loading)) * 100)}%`
          : '';
      return `Loading on ${machine}${share}`;
    }
    if (stage === 'onDisk') return `On disk, runs on ${machine}`;
    if (stage === 'ready') return `Ready on ${machine}`;
    const busySequences =
      state.runtime?.find((c) => c.model === m.id)?.requestsProcessing ?? 0;
    return `Answering on ${machine}, ${busySequences} of ${m.concurrency || 1} ${
      (m.concurrency || 1) === 1 ? 'sequence' : 'sequences'
    } busy`;
  }
  function profilePane(m: Model) {
    const machine = modelMachine(m, known);
    const ids = modelMachineIds(m, known);
    const defaults = modelDefaults(m);
    const typical = typicalLoadSeconds(m);
    const note = rowNote(m);
    const mine = traces.filter((t) => t.model === m.id);
    const finished = mine.filter((t) => t.status === 'completed');
    const firstToken = average(finished.map((t) => t.ttftMs));
    const blocked = state.locked || held(m);
    const effort =
      defaults.reasoning_effort == null
        ? null
        : defaults.reasoning_effort === 'xhigh'
          ? 'Extra high'
          : defaults.reasoning_effort[0].toUpperCase() +
            defaults.reasoning_effort.slice(1);
    return (
      <>
        <div className="profile-pane-body">
          <section className="profile-pane-section">
            <h3>Profile</h3>
            <div className="profile-pane-rows">
              <InstrumentRow
                title="Machine"
                value={
                  onMachine ? (
                    <button
                      type="button"
                      className="library-machine"
                      aria-label={'Open ' + machine + ' in Machines'}
                      onClick={() => onMachine(ids[0])}
                    >
                      {machine}
                    </button>
                  ) : (
                    machine
                  )
                }
              />
              <InstrumentRow title="Runtime" value={engineLabel(m.engine)} />
              <InstrumentRow title="Format" value={readable(m.format)} />
              <InstrumentRow
                title="Context"
                value={m.context.toLocaleString('en-US') + ' tokens'}
              />
              <InstrumentRow
                title="Parallel requests"
                value={String(m.concurrency || 1)}
              />
              <InstrumentRow
                title="Memory when loaded"
                value={
                  m.memoryGiB
                    ? `${m.memoryGiB.toLocaleString('en-US', { maximumFractionDigits: 1 })} GiB${m.nodes > 1 ? ' per machine' : ''}`
                    : '—'
                }
              />
              <InstrumentRow
                title="Typical load time"
                value={typical ? loadDuration(typical) : '—'}
              />
              <InstrumentRow
                title="Average prefill"
                value={rate(m.averagePrefillTps)}
              />
              <InstrumentRow
                title="Average generation"
                value={rate(m.averageDecodeTps)}
              />
              <InstrumentRow title="Capabilities" value={capabilityWords(m)} />
            </div>
          </section>
          <section className="profile-pane-section">
            <div className="profile-pane-section-head">
              <h3>Sampling defaults</h3>
              <Button
                variant="link"
                size="sm"
                aria-label={'Settings for ' + m.name}
                onClick={() => setSettingsModel(m.id)}
              >
                Edit
              </Button>
            </div>
            <div className="profile-pane-rows">
              <InstrumentRow
                title="Temperature"
                value={String(defaults.temperature)}
              />
              <InstrumentRow title="Top P" value={String(defaults.top_p)} />
              <InstrumentRow
                title="Output limit"
                value={defaults.max_tokens.toLocaleString('en-US') + ' tokens'}
              />
              <InstrumentRow
                title="Seed"
                value={
                  defaults.seed == null ? (
                    <span className="muted">Random</span>
                  ) : (
                    String(defaults.seed)
                  )
                }
              />
              {(m.capabilities?.effortLevels?.length ?? 0) > 0 && (
                <InstrumentRow
                  title="Reasoning effort"
                  value={effort ?? <span className="muted">Model default</span>}
                />
              )}
              {m.capabilities?.thinking && (
                <InstrumentRow
                  title="Thinking"
                  value={
                    defaults.thinking == null ? (
                      <span className="muted">Model default</span>
                    ) : defaults.thinking ? (
                      'On'
                    ) : (
                      'Off'
                    )
                  }
                />
              )}
            </div>
          </section>
          <section className="profile-pane-section">
            <h3>This session</h3>
            <div className="profile-pane-rows">
              <InstrumentRow
                title="Requests"
                value={mine.length.toLocaleString('en-US')}
              />
              <InstrumentRow
                title="Average prefill"
                value={rate(averageRate(finished, 'prefill'))}
              />
              <InstrumentRow
                title="Average generation"
                value={rate(averageRate(finished, 'decode'))}
              />
              <InstrumentRow
                title="Average first token"
                value={elapsed(firstToken)}
              />
            </div>
          </section>
        </div>
        <div className="profile-pane-foot">
          {m.managed ? (
            <Button
              variant="ghost"
              size="sm"
              className="profile-remove"
              disabled={blocked}
              aria-label={'Remove profile ' + m.name}
              onClick={() => removeProfile(m)}
            >
              Remove profile
            </Button>
          ) : (
            <span className="profile-pane-note">
              {note || 'Qualified profile'}
            </span>
          )}
          <div className="profile-pane-actions">
            {actionButtons(m, 'default')}
          </div>
        </div>
      </>
    );
  }
  const paneStatusLine = chosen ? paneStatus(chosen) : '';
  const paneNote = chosen ? rowNote(chosen) : null;
  const createMachine = artifact && profileMachineId(artifact);
  const createCost = createMachine && reloadCost(state, createMachine, known);
  const tuneOnSparks = !!artifact && profileMachineId(artifact) === 'head';
  const headPair = known.groups.find((g) => g.members.includes('head'));
  const tuneOnMac =
    !!artifact &&
    known.machines.find((m) => m.id === profileMachineId(artifact))?.kind ===
      'mac-studio';
  return (
    <Tabs
      className="page-body library-page"
      value={tab}
      onValueChange={(value) => setTab(String(value))}
    >
      {memory.dialog}
      {settingsTarget && (
        <ModelSettings
          key={settingsTarget.id}
          model={settingsTarget}
          known={known}
          locked={state.locked || held(settingsTarget)}
          cost={reloadCost(
            state,
            modelMachineIds(settingsTarget, known)[0],
            known,
            settingsTarget.capabilities?.contextMode === 'clone'
              ? []
              : [settingsTarget.id],
          )}
          close={() => setSettingsModel(null)}
          refresh={refresh}
          notify={notify}
        />
      )}
      <div className="page-heading library-heading">
        <div className="library-title">
          <h1>Library</h1>
          <p className="library-summary">
            {counted(
              state.models.length,
              'runtime profile',
              'runtime profiles',
            )}{' '}
            on {counted(known.machines.length, 'machine', 'machines')},{' '}
            {loadedCount || 'none'} loaded.
          </p>
        </div>
        <div className="library-heading-actions">
          <TabsList className="library-tabs">
            <TabsTrigger
              value="profiles"
              aria-label={'Runtime profiles ' + state.models.length}
            >
              <span className="tab-wide">Runtime profiles</span>
              <span className="tab-narrow">Profiles</span>
              <span className="count">{state.models.length}</span>
            </TabsTrigger>
            <TabsTrigger
              value="downloads"
              aria-label={'Downloaded files ' + state.artifacts.length}
            >
              <span className="tab-wide">Downloaded files</span>
              <span className="tab-narrow">Files</span>
              <span className="count">{state.artifacts.length}</span>
            </TabsTrigger>
            <TabsTrigger value="storage">Free up space</TabsTrigger>
          </TabsList>
          <Button variant="secondary" onClick={onDiscover}>
            Find a model
          </Button>
        </div>
      </div>
      <TabsContent value="profiles" className="library-tab library-split">
        <div
          className="library-list"
          data-row-controls={wide !== true || undefined}
        >
          <div className="library-toolbar">
            <div className="library-search">
              <Search aria-hidden="true" />
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter your models"
                aria-label="Filter library"
              />
            </div>
            <Choice
              label="Runtime filter"
              value={engine}
              onChange={setEngine}
              options={[
                { value: 'all', label: 'All runtimes' },
                ...Array.from(new Set(state.models.map((m) => m.engine))).map(
                  (e) => ({ value: e, label: engineLabel(e) }),
                ),
              ]}
            />
            <Choice
              label="Grouping"
              value={grouping}
              onChange={setGrouping}
              options={GROUPINGS}
            />
          </div>
          <div className="library-groups">
            {models.length ? (
              <>
                {grouping === 'stage' && !loaded.length && !filtering && (
                  <section
                    className="library-group"
                    data-empty=""
                    aria-labelledby={headingId + 'loaded'}
                  >
                    <h2
                      id={headingId + 'loaded'}
                      className="library-group-title"
                    >
                      Loaded
                    </h2>
                    <p className="library-group-empty">
                      Nothing is loaded right now. Load a profile below, or
                      start a chat and its model loads with the first message.
                    </p>
                  </section>
                )}
                {groups.map(profileGroup)}
              </>
            ) : state.models.length ? (
              <EmptyView
                icon={<Search size={28} />}
                title="No matching profiles"
                description="No profile matches this filter and runtime. Clear the filter to see all of your runtime profiles."
              >
                <Button
                  variant="outline"
                  onClick={() => {
                    setQuery('');
                    setEngine('all');
                  }}
                >
                  Clear the filter
                </Button>
              </EmptyView>
            ) : (
              <EmptyView
                icon={<Box size={28} />}
                title="No runtime profiles yet"
                description="A runtime profile is how a machine loads a model. Download a model, then create a profile from its files."
              >
                <Button variant="secondary" onClick={onDiscover}>
                  Find a model
                </Button>
              </EmptyView>
            )}
            <p className="table-note">
              {state.residentModels
                ? 'Models stay loaded after use. When a new model needs memory, you choose which loaded models to unload.'
                : 'Models load on demand and unload after 15 idle minutes.'}{' '}
              Each loaded model serves up to its Parallel requests setting at
              once; more requests wait in line.
            </p>
          </div>
        </div>
        <aside className="profile-pane" aria-label="Profile">
          {wide === true &&
            (chosen ? (
              <>
                <div className="profile-pane-head">
                  <h2>
                    <StateMark form={stageForm(stageOf(chosen))} />
                    {rowTitle(chosen, known)}
                  </h2>
                  <p>{paneStatusLine}</p>
                  {paneNote && <p className="library-note">{paneNote}</p>}
                </div>
                {profilePane(chosen)}
              </>
            ) : (
              <div className="profile-pane-empty">
                <h2>No profile chosen</h2>
                <p>
                  Pick a profile from the list to read how it runs, its sampling
                  defaults and this session’s figures.
                </p>
              </div>
            ))}
        </aside>
      </TabsContent>
      <TabsContent value="downloads" className="library-tab library-scroll">
        {state.artifacts.length ? (
          <div className="artifact-list">
            {state.artifacts.map((a) => {
              const profiles = state.models.filter(
                (m) => m.artifactId === a.id,
              ).length;
              const note = artifactNote(a);
              return (
                <article className="artifact" key={a.id}>
                  <div className="artifact-name">
                    <strong>{readable(a.name)}</strong>
                    <span>{a.repo}</span>
                  </div>
                  <p className="artifact-details">
                    {formatLabel(a.format)}, {bytes(a.total)}
                    {a.destinations.length
                      ? ' on ' + destinationLabel(a.destinations, known)
                      : ''}
                    , revision <code>{a.revision.slice(0, 8)}</code>,{' '}
                    {profiles
                      ? counted(profiles, 'runtime profile', 'runtime profiles')
                      : 'no runtime profiles yet'}
                  </p>
                  {note && <p className="library-note">{note}</p>}
                  <div className="table-actions">
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={
                        state.locked || !profileMachine(a) || profileHeld(a)
                      }
                      onClick={() => create(a)}
                    >
                      Create profile
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      aria-label={'Manage copies of ' + a.name}
                      onClick={() => {
                        setStorageDestination(a.destinations[0] || 'head');
                        setTab('storage');
                      }}
                    >
                      Manage copies
                    </Button>
                  </div>
                </article>
              );
            })}
          </div>
        ) : (
          <EmptyView
            icon={<Box size={28} />}
            title="No downloaded files yet"
            description={`Models downloaded through ${appName} appear here with their verified revision and storage location.`}
          >
            <Button variant="secondary" onClick={onDiscover}>
              Discover models
            </Button>
          </EmptyView>
        )}
      </TabsContent>
      <TabsContent value="storage" className="library-tab library-scroll">
        <StoragePanel
          initialDestination={storageDestination}
          state={state}
          refresh={refresh}
          notify={notify}
        />
      </TabsContent>
      <Dialog
        open={!!artifact}
        onOpenChange={(open) => {
          if (open) return;
          tuneRun.current += 1;
          setArtifact(null);
        }}
      >
        <DialogContent className="profile-dialog create-profile-dialog">
          <DialogHeader>
            <DialogTitle>Create a runtime profile</DialogTitle>
            <DialogDescription>
              {artifact ? readable(artifact.name) : ''}
            </DialogDescription>
          </DialogHeader>
          <form
            className="form-stack"
            onSubmit={(e) => {
              e.preventDefault();
              void configure();
            }}
          >
            <label className="field">
              Profile name
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                maxLength={100}
                required
              />
            </label>
            <div className="two-fields">
              <label className="field">
                Runtime
                <Input
                  value={
                    artifact ? engineLabel(engineFor(artifact.format)) : ''
                  }
                  readOnly
                />
              </label>
              <label className="field">
                Context tokens
                <Input
                  aria-label="Context tokens"
                  type="number"
                  inputMode="numeric"
                  min={512}
                  max={262144}
                  step={512}
                  value={context}
                  onChange={(e) => setContext(e.target.value)}
                  required
                />
              </label>
            </div>
            {artifact?.format === 'gguf' ? (
              <label className="check-field">
                <Checkbox
                  checked={cpu}
                  onCheckedChange={(v) => setCpu(v === true)}
                />
                CPU diagnostic mode
              </label>
            ) : artifact?.format === 'mlx' ||
              artifact?.format === 'ninfer' ? null : (
              <>
                <label className="field">
                  GPU memory fraction
                  <Input
                    aria-label="GPU memory fraction"
                    type="number"
                    inputMode="decimal"
                    min={0.1}
                    max={0.85}
                    step={0.05}
                    value={fraction}
                    onChange={(e) => setFraction(e.target.value)}
                  />
                </label>
                <label className="check-field">
                  <Checkbox
                    checked={eager}
                    onCheckedChange={(v) => setEager(v === true)}
                  />
                  Eager execution
                </label>
              </>
            )}
            {artifact?.format === 'ninfer' && (
              <NInferControls
                value={ninfer}
                onChange={setNinfer}
                machine={
                  known.machines.find(
                    (m) => m.id === profileMachineId(artifact),
                  )?.telemetry
                }
                modes={[
                  'none',
                  'mtp',
                  ...(['dflash', 'dflash2'].includes(
                    ninferDefaults(artifact.files[0]?.name || '').speculation,
                  )
                    ? [
                        ninferDefaults(artifact.files[0]?.name || '')
                          .speculation,
                      ]
                    : []),
                ]}
                disabled={busy}
              />
            )}
            {tuning?.limits.maxImages && (
              <label className="field">
                Images in one prompt
                <Input
                  aria-label="Images in one prompt"
                  type="number"
                  inputMode="numeric"
                  min={tuning.limits.maxImages[0]}
                  max={tuning.limits.maxImages[1]}
                  value={images}
                  onChange={(e) => setImages(e.target.value)}
                />
              </label>
            )}
            <section className="tuning">
              {artifact?.format === 'ninfer' ? (
                <p className="helper">
                  This profile runs on {profileMachine(artifact)} with two
                  parallel requests. Change parallel requests in Model settings.
                </p>
              ) : artifact?.format === 'mlx' ? (
                <p className="helper">
                  This MLX profile runs on the {profileMachine(artifact)} with
                  the context you choose and four parallel requests; change
                  parallel requests later in Model settings.
                </p>
              ) : (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => void tune()}
                    disabled={tuneBusy || busy || !tuneOnSparks}
                  >
                    <Gauge />
                    {tuneBusy ? 'Measuring…' : 'Compute maximum settings'}
                  </Button>
                  {tuning ? (
                    <>
                      <ul className="tuning-facts">
                        <li>
                          <b>{tokens(tuning.settings.context)}</b> token context
                        </li>
                        <li>
                          <b>{tuning.settings.parallel}</b>{' '}
                          {tuning.settings.parallel === 1
                            ? 'request at a time'
                            : 'parallel requests'}
                        </li>
                        <li>{tuning.facts.kvCacheGiB} GiB cache</li>
                        <li>
                          {tuning.facts.weightsGiBPerMachine} GiB of weights in
                          a {tuning.facts.runtimeGiB} GiB runtime budget
                        </li>
                        <li>
                          {modelMachine(
                            { machine: 'head', nodes: tuning.machines },
                            known,
                          )}
                        </li>
                        {tuning.settings.loadFormat === 'runai_streamer' && (
                          <li>Run:ai streaming loader</li>
                        )}
                      </ul>
                      <p className="helper">
                        {tuning.reviewing
                          ? 'Computed from this checkpoint’s attention shape and the memory the machines report free. Still checking them.'
                          : tuning.note ||
                            'Computed from this checkpoint’s attention shape and the memory the machines report free.'}
                      </p>
                    </>
                  ) : artifact && tuneOnMac ? (
                    <p className="helper">
                      This llama.cpp profile runs on the{' '}
                      {profileMachine(artifact)} with the context you choose and
                      four parallel requests, holding the weights in unified
                      memory; change parallel requests later in Model settings.
                    </p>
                  ) : artifact && !tuneOnSparks ? (
                    <p className="helper">
                      This llama.cpp profile runs on {profileMachine(artifact)},
                      where llama.cpp keeps as many layers and experts on the
                      GPUs as their memory holds and maps the rest from RAM.
                      Maximum settings are computed only for copies on{' '}
                      {machineLabel('head', known)}, so choose context and
                      parallel requests by hand.
                    </p>
                  ) : (
                    <p className="helper">
                      New llama.cpp and vLLM profiles run on{' '}
                      {machineLabel('head', known)}.
                      {headPair &&
                        ` Running a model across ${headPair.label} needs a qualified profile.`}{' '}
                      Maximum settings read this checkpoint’s attention shape
                      and the memory the machines report free. Every value stays
                      inside the limits this runtime accepts, including any
                      change from the server’s tuning review.
                    </p>
                  )}
                </>
              )}
            </section>
            {createCost && <p className="helper">{createCost.text}</p>}
            {createError && <ErrorBox message={createError} />}
            <div className="dialog-actions">
              <Button
                type="submit"
                disabled={
                  busy || state.locked || (!!artifact && profileHeld(artifact))
                }
              >
                {busy
                  ? 'Creating…'
                  : createCost
                    ? `Unload ${createCost.count} and create profile`
                    : 'Create profile'}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </Tabs>
  );
}
