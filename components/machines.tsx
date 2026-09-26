'use client';
import { useEffect, useState } from 'react';
import { Server } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Choice, CopyButton, EmptyView, Meter, Status } from './deck-controls';
import { InstrumentRow, StateMark, type StateForm } from './instruments';
import type { ConfirmAction } from './library';
import { activeStatus, bytes, deckApi, rate } from '@/lib/deck-api';
import {
  engineLabel,
  fleet,
  laneFor,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
  type Fleet,
  type FleetGroup,
  type FleetMachine,
  type MachineKind,
} from '@/lib/machines';
import type { DeckState, Lane, Model, RequestTrace } from '@/lib/deck-types';
import { useProductName } from './product-name';

export type FleetSection =
  | { kind: 'group'; group: FleetGroup; members: FleetMachine[] }
  | { kind: 'machine'; machine: FleetMachine };

// A group takes the place of its first member in fleet order.
export function fleetSections(known: Fleet) {
  const sections: FleetSection[] = [];
  for (const machine of known.machines) {
    const group = known.groups.find((g) => g.id === machine.group);
    if (!group) sections.push({ kind: 'machine', machine });
    else if (
      !sections.some((s) => s.kind === 'group' && s.group.id === group.id)
    )
      sections.push({
        kind: 'group',
        group,
        members: known.machines.filter((m) => m.group === group.id),
      });
  }
  return sections;
}

// A PC's GPUs are what its models fill first, so they lead its reading; the
// whole machine, GPUs plus the system RAM llama.cpp maps the rest of a model
// from, is one of its rows.
export function memoryReading(machine: FleetMachine) {
  const reading = machine.telemetry,
    gpu = reading?.gpuMemoryTotalGiB,
    total = gpu ?? reading?.memoryTotalGiB;
  const free =
    gpu != null
      ? reading?.gpuMemoryUsedGiB != null
        ? gpu - reading.gpuMemoryUsedGiB
        : undefined
      : (reading?.memoryAvailableGiB ??
        (total != null && reading?.memoryUsedGiB != null
          ? total - reading.memoryUsedGiB
          : undefined));
  return machine.online && total && free != null
    ? {
        free,
        total,
        gpu: gpu != null,
        usedPercent: Math.min(100, Math.max(0, (1 - free / total) * 100)),
      }
    : null;
}

export function loadedOn(state: DeckState, known: Fleet, machine: string) {
  return state.models.filter(
    (m) =>
      state.running.includes(m.id) &&
      modelMachineIds(m, known).includes(machine),
  );
}

const KIND_LABELS: Record<MachineKind, string> = {
  'dgx-spark': 'DGX Spark',
  'mac-studio': 'Mac Studio',
  'windows-pc': 'Windows PC',
  machine: '',
};
const REGISTRY_ID = /^[a-z0-9][a-z0-9-]{1,31}$/;
const SSH_ADDRESS = /^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*$/;
const REMOTE_PATH = /^\/[A-Za-z0-9._/+-]*$/;
const WINDOWS_PATH = /^[A-Za-z]:(\/[A-Za-z0-9._+-]+)+$/;
const MAC_ADDRESS = /^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$/i;
const IPV4 =
  /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
type RegistryKind = 'mac-studio' | 'windows-pc';
const KIND_OPTIONS: { value: RegistryKind; label: string }[] = [
  { value: 'mac-studio', label: 'Mac Studio' },
  { value: 'windows-pc', label: 'Windows PC' },
];
const FIELD_KEYS = [
  'name',
  'label',
  'ssh',
  'swapUrl',
  'python',
  'home',
  'models',
  'mac',
  'broadcast',
] as const;
type FieldKey = (typeof FIELD_KEYS)[number];
type Draft = Record<FieldKey, string>;
type Field = { key: FieldKey; label: string; placeholder: string };
const SHARED_FIELDS: Field[] = [
  { key: 'name', label: 'Machine name', placeholder: '' },
  { key: 'label', label: 'Short label', placeholder: '' },
  { key: 'ssh', label: 'SSH address', placeholder: 'user@host' },
  { key: 'swapUrl', label: 'llama-swap URL', placeholder: 'http://host:9293' },
];
const PYTHON_EXAMPLE =
  'C:/Users/name/AppData/Local/Programs/Python/Python312/python.exe';
const FIELDS: Record<RegistryKind, Field[]> = {
  'mac-studio': [
    ...SHARED_FIELDS,
    { key: 'python', label: 'Python for MLX', placeholder: '' },
  ],
  'windows-pc': [
    ...SHARED_FIELDS,
    { key: 'python', label: 'Python on the PC', placeholder: PYTHON_EXAMPLE },
    { key: 'home', label: 'Home folder', placeholder: 'C:/Users/name' },
    {
      key: 'models',
      label: 'Model storage folder',
      placeholder: 'D:/ownlight/models',
    },
    {
      key: 'mac',
      label: 'Wake-on-LAN MAC address',
      placeholder: '00:00:5e:00:53:01',
    },
    {
      key: 'broadcast',
      label: 'Network broadcast address',
      placeholder: '192.168.1.255',
    },
  ],
};
const EMPTY_DRAFT: Draft = {
  name: '',
  label: '',
  ssh: '',
  swapUrl: '',
  python: '',
  home: '',
  models: '',
  mac: '',
  broadcast: '',
};

const OPERATION_LABELS: Record<string, string> = {
  load: 'Loading',
  unload: 'Unloading',
  configure: 'Updating profile',
  'remove-profile': 'Removing profile',
  'delete-artifact': 'Deleting files',
  'delete-download': 'Deleting files',
  'delete-storage': 'Deleting files',
  render: 'Rendering',
  upscale: 'Upscaling',
};

function words(parts: string[]) {
  return parts.length > 1
    ? parts.slice(0, -1).join(', ') + ' and ' + parts.at(-1)
    : parts[0] || '';
}
function count(n: number, one: string, many: string) {
  return n + ' ' + (n === 1 ? one : many);
}
function measure(value: number | undefined, unit: string) {
  return value == null ? '—' : Math.round(value) + unit;
}
function active(state: DeckState, model: Model) {
  return state.running.includes(model.id) || state.loading?.model === model.id;
}
function modelStage(state: DeckState, model: Model) {
  if (state.loading?.model === model.id)
    return { form: 'changing' as StateForm, text: 'Loading' };
  if (!state.running.includes(model.id))
    return { form: 'idle' as StateForm, text: 'On disk' };
  return state.runtime?.some(
    (c) => c.model === model.id && c.requestsProcessing > 0,
  )
    ? { form: 'live' as StateForm, text: 'Answering' }
    : { form: 'live' as StateForm, text: 'Ready' };
}
function duty(machine: FleetMachine, known: Fleet) {
  const engines = machine.telemetry?.engines?.map(engineLabel) || [];
  if (machine.id === 'head' || machine.telemetry?.role.toLowerCase() === 'head')
    return `Runs the guard, chats, and ${engines.length ? words(engines) : 'llama.cpp and vLLM'} models.`;
  if (!machine.standalone)
    return `Pairs with ${machineLabel('head', known)} for two-machine models.`;
  if (engines.length) return `Runs ${words(engines)} models.`;
  return machine.kind === 'mac-studio'
    ? 'Runs MLX models.'
    : 'Stores model copies.';
}
function clockTime(seconds: number) {
  const time = new Date(seconds * 1000);
  return time.toDateString() === new Date().toDateString()
    ? time.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
    : time.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
      });
}
function laneActivity(
  lane: Lane | null,
  machine: FleetMachine,
): { form?: StateForm; text: string } | null {
  if (lane?.held)
    return {
      form: 'changing',
      text: OPERATION_LABELS[lane.operation || ''] || 'Working',
    };
  if (lane && lane.activeRequests + lane.queuedRequests > 0)
    return {
      form: 'live',
      text: lane.activeRequests
        ? count(lane.activeRequests, 'request', 'requests') +
          (lane.queuedRequests ? `, ${lane.queuedRequests} waiting` : '')
        : count(lane.queuedRequests, 'request waiting', 'requests waiting'),
    };
  const power = machine.telemetry?.power;
  if (power?.state === 'waking') return { form: 'changing', text: 'Waking up' };
  if (power?.state === 'sleeping')
    return { form: 'changing', text: 'Going to sleep' };
  if (!machine.online)
    return {
      text:
        power?.state === 'asleep'
          ? power.since > 0
            ? 'Asleep since ' + clockTime(power.since)
            : 'Asleep'
          : 'Offline',
    };
  return lane ? { text: 'Idle' } : null;
}
function machineMark(online: boolean, power: string | undefined): StateForm {
  if (power === 'waking' || power === 'sleeping') return 'changing';
  if (online) return 'live';
  return power === 'asleep' ? 'idle' : 'unavailable';
}
// Offline, the sentence under the name says whether the machine is asleep,
// waking or out of reach, so the kind line names only the kind.
function machineState(machine: FleetMachine) {
  const kind = KIND_LABELS[machine.kind];
  if (!machine.online) return kind || 'Offline';
  return kind ? `${kind}, online` : 'Online';
}
function freeOf(free: number | undefined, total: number) {
  return free == null
    ? '—'
    : `${Math.round(free)} GiB free of ${Math.round(total)} GiB`;
}
function readingsLine(machine: FleetMachine) {
  const reading = machine.telemetry;
  if (!machine.online || !reading) return null;
  const parts = [
    reading.gpuUtilization != null
      ? `${Math.round(reading.gpuUtilization)}% GPU`
      : '',
    reading.temperature != null ? `${Math.round(reading.temperature)} °C` : '',
    reading.powerWatts != null ? `${Math.round(reading.powerWatts)} W` : '',
  ].filter(Boolean);
  return parts.length ? parts.join(', ') : null;
}
type Fact = { name: string; value: string; span?: 'memory' | 'disk' };
function machineFacts(machine: FleetMachine) {
  const reading = machine.telemetry,
    disk = machine.disk,
    rows: Fact[] = [];
  if (reading?.systemMemoryTotalGiB != null)
    rows.push({
      name: 'System memory',
      value: freeOf(
        reading.systemMemoryAvailableGiB,
        reading.systemMemoryTotalGiB,
      ),
      span: 'memory',
    });
  if (reading?.gpuMemoryTotalGiB != null && reading.memoryTotalGiB != null)
    rows.push({
      name: 'All memory',
      value: freeOf(reading.memoryAvailableGiB, reading.memoryTotalGiB),
      span: 'memory',
    });
  // A Mac reports no GPU, temperature, power or link readings at all, so
  // those rows are left out rather than shown empty.
  if (reading && 'gpuUtilization' in reading)
    rows.push({
      name: 'GPU load',
      value: measure(reading.gpuUtilization, '%'),
    });
  if (reading && 'temperature' in reading)
    rows.push({
      name: 'Temperature',
      value: measure(reading.temperature, ' °C'),
    });
  if (reading && 'powerWatts' in reading)
    rows.push({ name: 'Power', value: measure(reading.powerWatts, ' W') });
  if (reading && 'fabricMbps' in reading)
    rows.push({
      name: 'Network link',
      value: reading.fabricMbps
        ? (reading.fabricMbps / 1000).toLocaleString('en-US', {
            maximumFractionDigits: 1,
          }) + ' Gb/s'
        : '—',
    });
  if (reading?.power?.control)
    rows.push({ name: 'Wake-on-LAN', value: 'Configured' });
  if (disk) {
    rows.push({
      name: 'Disk',
      value: disk.online
        ? `${bytes(disk.free)} free of ${bytes(disk.total)}`
        : '—',
      span: 'disk',
    });
    rows.push({
      name: 'Reserved for downloads',
      value: disk.online
        ? disk.reserved
          ? bytes(disk.reserved)
          : 'None'
        : '—',
      span: 'disk',
    });
  }
  return rows;
}
function sleepWarning(label: string, models: string[], requests: number) {
  const loaded = models.length
      ? `${words(models)} ${models.length === 1 ? 'is' : 'are'} loaded on ${label}`
      : '',
    flight = requests
      ? `${count(requests, 'request is', 'requests are')} in flight`
      : '';
  const effects = [
    models.length
      ? `unloads ${models.length === 1 ? 'the model' : 'the models'}`
      : '',
    requests
      ? `cuts off ${requests === 1 ? 'the request' : 'the requests'}`
      : '',
  ]
    .filter(Boolean)
    .join(' and ');
  const facts =
    loaded && flight
      ? `${loaded}, and ${flight}`
      : loaded || `${flight} on ${label}`;
  return `${facts}. Putting it to sleep ${effects}.`;
}
function machineId(label: string) {
  return label
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
}
function codePoints(text: string) {
  return Array.from(text).length;
}
// Python's urlsplit takes an IPv6 address, with an optional %zone, or an
// IPvFuture literal between brackets.
function bracketedHost(host: string) {
  if (host.startsWith('v')) return /^v[a-fA-F0-9]+\..+$/.test(host);
  const [address, ...zone] = host.split('%');
  return (
    zone.length <= 1 && zone[0] !== '' && URL.canParse(`http://[${address}]`)
  );
}
// fleet.py reads swapUrl with Python's urlsplit, which keeps what the browser
// URL parser would normalize away, such as http:host:9293 or a /. path.
function swapUrlError(swap: string) {
  const parts = /^https?:\/\/([^/?#]*)([^]*)$/i.exec(swap);
  if (!parts)
    return 'Start the llama-swap URL with http:// or https://, such as http://host:9293.';
  const [, netloc, rest] = parts,
    at = netloc.lastIndexOf('@'),
    hostinfo = netloc.slice(at + 1),
    bracketed = hostinfo.startsWith('[');
  const [, host = '', port = ''] =
    (bracketed ? /^\[([^\]]*)\](?::|$)([^]*)$/ : /^([^:]*):?([^]*)$/).exec(
      hostinfo,
    ) || [];
  if (netloc.slice(0, Math.max(at, 0)).replace(':', ''))
    return 'Remove the user name and password from the llama-swap URL. The guard refuses credentials in it.';
  if (
    !host ||
    (bracketed ? !bracketedHost(host) : /[[\]]/.test(hostinfo)) ||
    /[/?#@:]/.test(netloc.replace(/[@:#?]/g, '').normalize('NFKC'))
  )
    return 'Enter the machine’s host name or IP address after http://, such as http://host:9293.';
  if (!/^[0-9]+$/.test(port) || Number(port) > 65535)
    return 'Add the port llama-swap listens on after the host, a number up to 65535, such as http://host:9293.';
  if (!/^\/?\??#?$/.test(rest))
    return `Remove ${rest} after the port. The guard needs only the scheme, host and port, such as http://host:9293.`;
  return '';
}
function windowsPathError(value: string, what: string, example: string) {
  if (!value) return `Enter ${what}, such as ${example}.`;
  if (!WINDOWS_PATH.test(value))
    return `Write ${what} as an absolute Windows path with forward slashes and no spaces, such as ${example}.`;
  if (value.split('/').includes('..'))
    return `Remove the .. segments and enter the direct path of ${what}.`;
  return '';
}
function draftErrors(draft: Draft, kind: RegistryKind, known: Fleet): Draft {
  const name = draft.name.trim(),
    label = draft.label.trim(),
    id = machineId(label),
    ssh = draft.ssh.trim(),
    python = draft.python.trim(),
    windows = kind === 'windows-pc';
  const sameLabel = known.machines.find(
      (m) => m.label.toLowerCase() === label.toLowerCase(),
    ),
    sameId = known.machines.find((m) => m.id === id);
  return {
    name: !name
      ? 'Enter the name the sidebar shows, such as Mac Studio M3 Ultra.'
      : codePoints(name) > 100
        ? `Shorten the machine name to 100 characters. It has ${codePoints(name)}.`
        : '',
    label: !label
      ? 'Enter a short label, such as M3 Ultra.'
      : codePoints(label) > 40
        ? `Shorten the short label to 40 characters. It has ${codePoints(label)}.`
        : !REGISTRY_ID.test(id)
          ? id.length < 2
            ? 'Use at least 2 letters or digits in the short label. They form the machine id.'
            : `The machine id ${id} has ${id.length} characters and the guard allows 32. Shorten the short label.`
          : sameLabel
            ? `${sameLabel.name} already uses this label.`
            : sameId
              ? `${sameId.name} already uses the id ${id}. Choose another short label.`
              : id === 'both' || known.groups.some((g) => g.id === id)
                ? `The id ${id} is reserved for a machine group. Choose another short label.`
                : '',
    ssh: !ssh
      ? 'Enter the SSH address as user@host.'
      : SSH_ADDRESS.test(ssh)
        ? ''
        : 'Enter the SSH address as user@host. The user uses letters, digits, _ . and - and cannot start with . or -; the host uses letters, digits, . and - and starts with a letter or digit.',
    swapUrl: swapUrlError(draft.swapUrl.trim()),
    python: windows
      ? windowsPathError(
          python,
          'the path of the Python that runs the helper on the PC',
          PYTHON_EXAMPLE,
        )
      : !python.startsWith('/')
        ? 'Enter the absolute path of the Python that runs MLX on the Mac.'
        : !REMOTE_PATH.test(python)
          ? 'Use only letters, digits and . _ + - / in the Python path. The guard passes it to a shell over SSH, so spaces and other symbols are refused.'
          : python.split('/').includes('..')
            ? 'Remove the .. segments and enter the direct path to the Python that runs MLX.'
            : '',
    home: windows
      ? windowsPathError(
          draft.home.trim(),
          'the PC user’s home folder',
          'C:/Users/name',
        )
      : '',
    models: windows
      ? windowsPathError(
          draft.models.trim(),
          'the folder that holds downloaded models',
          'D:/ownlight/models',
        )
      : '',
    mac:
      windows && !MAC_ADDRESS.test(draft.mac.trim())
        ? 'Enter the network adapter’s MAC address as six hex pairs, such as 00:00:5e:00:53:01.'
        : '',
    broadcast:
      windows && !IPV4.test(draft.broadcast.trim())
        ? 'Enter the LAN’s broadcast address, such as 192.168.1.255.'
        : '',
  };
}
function startOfToday() {
  const day = new Date();
  day.setHours(0, 0, 0, 0);
  return day.getTime() / 1000;
}
function average(values: (number | null | undefined)[]) {
  const known = values.filter(
    (value): value is number => value != null && Number.isFinite(value),
  );
  return known.length
    ? known.reduce((sum, value) => sum + value, 0) / known.length
    : null;
}

type DetailProps = {
  state: DeckState;
  traces: RequestTrace[];
  known: Fleet;
  onChat: (model: string) => void;
  onLibrary: () => void;
  onStudio?: () => void;
  confirm?: (action: ConfirmAction) => void;
};

function ModelRow({
  model,
  machine,
  state,
  known,
  onChat,
}: {
  model: Model;
  machine: FleetMachine;
  state: DeckState;
  known: Fleet;
  onChat: (model: string) => void;
}) {
  const title = modelTitle(model, known).replace(/ · /g, ', '),
    stage = modelStage(state, model),
    loaded = active(state, model),
    place = modelMachine(model, known);
  return (
    <li data-stage={loaded ? 'active' : 'disk'}>
      <div className="fleet-model">
        <strong className="fleet-model-name">{title}</strong>
        <span className="fleet-model-meta">
          <span>
            {engineLabel(model.engine)}
            {place !== machine.label ? ', ' + place : ''}
          </span>
          <span className="fleet-model-stage">
            <StateMark form={stage.form} />
            {stage.text}
          </span>
          {loaded && model.memoryGiB > 0 && (
            <span>
              {model.memoryGiB.toLocaleString('en-US', {
                maximumFractionDigits: 1,
              })}{' '}
              GiB{model.nodes > 1 ? ' per machine' : ''}
            </span>
          )}
        </span>
      </div>
      <Button
        variant={loaded ? 'secondary' : 'ghost'}
        size="sm"
        aria-label={'Open chat with ' + title}
        onClick={() => onChat(model.id)}
      >
        Open chat
      </Button>
    </li>
  );
}

function MemoryReading({
  machine,
  size,
}: {
  machine: FleetMachine;
  size: 'tile' | 'detail';
}) {
  const reading = memoryReading(machine);
  if (size === 'tile')
    return (
      <span className="fleet-tile-figure">
        <span className="figure">
          {reading ? Math.round(reading.free) : '—'}
        </span>
        <span>
          {reading
            ? `of ${Math.round(reading.total)} GiB${reading.gpu ? ' GPU' : ''}`
            : machine.online
              ? 'No memory reading yet'
              : 'GiB free'}
        </span>
      </span>
    );
  return (
    <div className="fleet-memory">
      <p className="fleet-memory-free">
        <span className="figure fleet-memory-figure">
          {reading ? Math.round(reading.free) : '—'}
        </span>
        {reading && ' GiB free'}
      </p>
      <p className="fleet-memory-of">
        {reading
          ? `of ${Math.round(reading.total)} GiB${reading.gpu ? ' GPU memory' : ''}, ${Math.round(reading.total - reading.free)} GiB in use`
          : 'No memory reading yet.'}
      </p>
    </div>
  );
}

function Transfers({
  machine,
  state,
}: {
  machine: FleetMachine;
  state: DeckState;
}) {
  const transfers = state.downloads.filter(
    (d) =>
      (activeStatus(d.status) || d.status === 'paused') &&
      (d.destinations.includes(machine.id) || !!d.targets?.[machine.id]),
  );
  if (!transfers.length) return null;
  return (
    <section className="fleet-downloads">
      <h3 className="fleet-subhead">Downloads to {machine.label}</h3>
      <ul className="fleet-transfers">
        {transfers.map((job) => {
          const progress =
            job.targets?.[machine.id] ||
            (job.destinations.length === 1
              ? { bytes: job.bytes, total: job.total, status: job.status }
              : { bytes: 0, total: job.total, status: 'queued' });
          const paused = job.status === 'paused';
          const speed =
            !paused &&
            (job.currentTarget === machine.id ||
              (!job.currentTarget && job.destinations.length === 1))
              ? job.speed
              : 0;
          return (
            <li key={job.id}>
              <div className="fleet-transfer-title">
                <strong>{job.name}</strong>
                <Status value={paused ? 'paused' : progress.status} />
              </div>
              <Meter
                value={
                  progress.total
                    ? Math.min(100, (progress.bytes / progress.total) * 100)
                    : 0
                }
                label={`${job.name} download progress on ${machine.label}`}
              />
              <p className="fleet-transfer-bytes">
                {bytes(progress.bytes)} of {bytes(progress.total)}
                {speed > 0 ? ' at ' + bytes(speed) + '/s' : ''}
              </p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function StudioActivity({
  machine,
  lane,
  onStudio,
}: {
  machine: FleetMachine;
  lane: Lane | null;
  onStudio?: () => void;
}) {
  const lines = machine.telemetry?.activity || [];
  if (!lines.length && !lane?.label) return null;
  return (
    <section className="fleet-studio">
      <div className="fleet-subhead-row">
        <h3 className="fleet-subhead">AI activity on {machine.label}</h3>
        {onStudio && (
          <Button variant="link" size="sm" onClick={onStudio}>
            Open Create
          </Button>
        )}
      </div>
      {lane?.label && (
        <p className="fleet-studio-hold">
          <StateMark form="changing" />
          {lane.label}
          {lane.project ? ` on ${lane.project}` : ''} has the GPUs. Model loads
          and profile changes on {machine.label} are refused until it finishes.
        </p>
      )}
      {lines.length > 0 && (
        <ul className="fleet-studio-lines">
          {lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

function MachineTile({
  machine,
  lane,
}: {
  machine: FleetMachine;
  lane: Lane | null;
}) {
  const power = machine.telemetry?.power?.state;
  const activity = laneActivity(lane, machine);
  const readings = readingsLine(machine);
  const studio = machine.telemetry?.activity || [];
  return (
    <TabsTrigger value={machine.id} className="fleet-tile">
      <span className="fleet-tile-head">
        <StateMark form={machineMark(machine.online, power)} />
        <strong className="fleet-tile-name">{machine.label}</strong>
        {KIND_LABELS[machine.kind] && (
          <span className="fleet-tile-kind">{KIND_LABELS[machine.kind]}</span>
        )}
      </span>
      <MemoryReading machine={machine} size="tile" />
      <span className="fleet-tile-foot">
        {activity && (
          <span className="fleet-tile-activity">
            {activity.form && <StateMark form={activity.form} />}
            {activity.text}
          </span>
        )}
        {readings && <span>{readings}</span>}
        {studio.length > 0 && (
          <span className="fleet-tile-studio" title={studio.join('\n')}>
            {studio[0]}
          </span>
        )}
      </span>
    </TabsTrigger>
  );
}

function MachineDetail({
  machine,
  state,
  traces,
  known,
  onChat,
  onLibrary,
  onStudio,
  confirm,
}: DetailProps & { machine: FleetMachine }) {
  const appName = useProductName();
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [request, setRequest] = useState<{
      action: 'wake' | 'sleep';
      record: string;
    } | null>(null);
  const power = machine.telemetry?.power,
    record = power ? power.state + ' ' + power.since : '',
    powerState =
      request && request.record === record
        ? request.action === 'sleep'
          ? 'sleeping'
          : 'waking'
        : power?.state,
    changing = powerState === 'waking' || powerState === 'sleeping',
    lane = laneFor(state, [machine.id]),
    facts = machineFacts(machine),
    titleId = 'machine-title-' + machine.id,
    head = machineLabel('head', known);
  const group = known.groups.find((g) => g.members.includes(machine.id));
  const models = state.models
    .filter((m) => modelMachineIds(m, known).includes(machine.id))
    .filter((m) => machine.standalone || m.nodes > 1)
    .sort((a, b) => Number(active(state, b)) - Number(active(state, a)));
  const modelsTitle = !group
    ? `Models that run only on ${machine.label}`
    : machine.standalone
      ? `Models on ${machine.label}`
      : `Models that need ${group.members.length === 2 ? 'both machines' : `all ${group.members.length} machines`}`;
  const modelsNote = models.length
    ? ''
    : powerState === 'asleep'
      ? 'Its profiles show once it wakes.'
      : group && !machine.standalone
        ? `No runtime profile needs ${group.members.length === 2 ? 'both machines' : 'all of them'} yet.`
        : `No runtime profile runs only on ${machine.label} yet. Create one from a downloaded copy in Library.`;
  const ownModels = new Set(
    state.models
      .filter((m) => modelMachineIds(m, known).includes(machine.id))
      .map((m) => m.id),
  );
  const today = startOfToday();
  const todays = traces.filter(
    (t) => ownModels.has(t.model) && t.startedAt >= today,
  );
  const generation = average(
    todays.filter((t) => t.status === 'completed').map((t) => t.decodeTps),
  );
  const away =
    powerState === 'asleep'
      ? `${machine.label} is asleep. Wake it to use its models.`
      : powerState === 'waking'
        ? `Waking ${machine.label}. It answers within about a minute.`
        : powerState === 'sleeping'
          ? ''
          : `${appName} cannot reach ${machine.label}. Check that it is awake and on the network.`;

  async function send(action: 'wake' | 'sleep') {
    setBusy(true);
    setError('');
    try {
      await deckApi('machines/' + machine.id + '/' + action, 'POST', {});
      setRequest({ action, record });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  function putToSleep() {
    const loaded = state.models
      .filter(
        (m) =>
          active(state, m) && modelMachineIds(m, known).includes(machine.id),
      )
      .map((m) => modelTitle(m, known));
    const requests = lane ? lane.activeRequests + lane.queuedRequests : 0;
    if (!confirm || (!loaded.length && !requests)) {
      void send('sleep');
      return;
    }
    confirm({
      title: `Put ${machine.label} to sleep?`,
      description: sleepWarning(machine.label, loaded, requests),
      label: 'Put to sleep',
      cancel: 'Keep it awake',
      action: async () => {
        setError('');
        await deckApi('machines/' + machine.id + '/sleep', 'POST', {});
        setRequest({ action: 'sleep', record });
      },
    });
  }

  return (
    <TabsContent
      value={machine.id}
      id={'machine-' + machine.id}
      className="fleet-detail"
      aria-labelledby={titleId}
      tabIndex={-1}
    >
      <div className="fleet-detail-main">
        <div className="fleet-machine-head">
          <div className="fleet-machine-ident">
            <h2 id={titleId} className="fleet-machine-name">
              <StateMark form={machineMark(machine.online, powerState)} />
              {machine.label}
            </h2>
            <p className="fleet-machine-about">{machineState(machine)}</p>
            <p className="fleet-machine-about">{duty(machine, known)}</p>
          </div>
          {machine.online ? (
            <MemoryReading machine={machine} size="detail" />
          ) : (
            power?.control &&
            (changing ? (
              <p className="fleet-power" data-lead>
                <StateMark form="changing" />
                {powerState === 'sleeping' ? 'Going to sleep.' : 'Waking up.'}
              </p>
            ) : (
              <Button
                className="fleet-power"
                data-lead
                variant="secondary"
                disabled={busy}
                onClick={() => void send('wake')}
              >
                Wake up
              </Button>
            ))
          )}
        </div>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        {machine.online
          ? facts.length > 0 && (
              <div className="fleet-facts">
                {facts.map((fact) => (
                  <InstrumentRow
                    key={fact.name}
                    title={fact.name}
                    value={fact.value}
                    className={
                      fact.span ? 'fleet-fact-' + fact.span : undefined
                    }
                  />
                ))}
              </div>
            )
          : away && (
              <p
                className="fleet-offline"
                data-warning={
                  (powerState !== 'asleep' && powerState !== 'waking') ||
                  undefined
                }
              >
                {away}
              </p>
            )}
        {power?.note && !changing && (
          <p className="fleet-power-note">
            <StateMark form="unavailable" />
            {power.note}
          </p>
        )}
        {power?.control && machine.online && (
          <div className="fleet-power-row">
            <p>
              Sleep goes through the PC’s helper, and {head} sends the wake
              packet. Loaded models unload when it sleeps.
            </p>
            {changing ? (
              <p className="fleet-power">
                <StateMark form="changing" />
                {powerState === 'sleeping' ? 'Going to sleep.' : 'Waking up.'}
              </p>
            ) : (
              <Button
                className="fleet-power"
                variant="outline"
                size="sm"
                disabled={busy || !!lane?.held}
                onClick={putToSleep}
              >
                Put to sleep
              </Button>
            )}
          </div>
        )}
      </div>
      <div className="fleet-detail-side">
        <section className="fleet-models">
          <div className="fleet-subhead-row">
            <h3 className="fleet-subhead">{modelsTitle}</h3>
            <Button variant="link" size="sm" onClick={onLibrary}>
              Show in Library
            </Button>
          </div>
          {models.length ? (
            <ul className="fleet-model-list">
              {models.map((m) => (
                <ModelRow
                  key={m.id}
                  model={m}
                  machine={machine}
                  state={state}
                  known={known}
                  onChat={onChat}
                />
              ))}
            </ul>
          ) : (
            <p className="fleet-more">{modelsNote}</p>
          )}
        </section>
        <Transfers machine={machine} state={state} />
        <StudioActivity machine={machine} lane={lane} onStudio={onStudio} />
        <section className="fleet-requests">
          <h3 className="fleet-subhead">Requests on {machine.label}</h3>
          <div className="fleet-request-rows">
            <InstrumentRow
              title="In flight"
              value={
                lane && lane.activeRequests + lane.queuedRequests > 0
                  ? [
                      lane.activeRequests
                        ? `${lane.activeRequests} running`
                        : '',
                      lane.queuedRequests
                        ? `${lane.queuedRequests} queued`
                        : '',
                    ]
                      .filter(Boolean)
                      .join(', ')
                  : 'None'
              }
            />
            <InstrumentRow
              title="Today"
              value={count(todays.length, 'request', 'requests')}
            />
            <InstrumentRow
              title="Average generation"
              value={rate(generation)}
            />
          </div>
        </section>
      </div>
    </TabsContent>
  );
}

function AddMachine({ state, known }: { state: DeckState; known: Fleet }) {
  const [kind, setKind] = useState<RegistryKind>('mac-studio');
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [visited, setVisited] = useState<Partial<Record<FieldKey, true>>>({});
  const fields = FIELDS[kind],
    errors = draftErrors(draft, kind, known),
    id = machineId(draft.label.trim()),
    user = SSH_ADDRESS.test(draft.ssh.trim())
      ? draft.ssh.trim().split('@')[0]
      : '',
    head = machineLabel('head', known),
    mac = known.machines.find((m) => m.kind === 'mac-studio'),
    windows = kind === 'windows-pc';
  const shared = {
    id,
    name: draft.name.trim(),
    label: draft.label.trim(),
    kind,
    role: 'standalone',
    ssh: draft.ssh.trim(),
    swapUrl: draft.swapUrl.trim(),
    python: draft.python.trim(),
  };
  const entry = JSON.stringify(
    windows
      ? {
          ...shared,
          home: draft.home.trim(),
          models: draft.models.trim(),
          power: {
            mac: draft.mac.trim().toLowerCase().replace(/-/g, ':'),
            broadcast: draft.broadcast.trim(),
          },
        }
      : { ...shared, home: '/Users/' + user },
    null,
    2,
  );
  const complete = fields.every((f) => !errors[f.key]),
    filled = fields.every((f) => draft[f.key].trim());
  return (
    <>
      <DialogHeader>
        <DialogTitle>Add a machine</DialogTitle>
        <DialogDescription>
          Machines are added on {head}, not from the browser. The guard reads
          its machine list from a file on {head}, so no browser session can
          grant a machine access to your rack.
        </DialogDescription>
      </DialogHeader>
      <ol className="fleet-add-steps">
        {windows ? (
          <>
            <li>
              Install a CUDA build of llama.cpp, llama-swap and Python on the
              PC, copy deck_pc.py and deck_transfer.py into its ownlight folder,
              and let llama-swap through Windows Firewall for this network.
            </li>
            <li>
              Authorize {head}’s SSH key{user ? ` for ${user}` : ''} on the PC,
              in administrators_authorized_keys for an administrator account.
            </li>
            <li>
              Turn on Wake on Magic Packet for its network adapter, so {head}{' '}
              can wake it from sleep.
            </li>
          </>
        ) : (
          <>
            <li>
              {mac
                ? `Set up llama-swap and the MLX environment on the Mac the same way as the ${mac.label}.`
                : 'Set up llama-swap and the MLX environment on the Mac as AGENT-SETUP.md describes.'}
            </li>
            <li>
              Authorize {head}’s SSH key{user ? ` for ${user}` : ''} on the Mac.
            </li>
          </>
        )}
        <li>
          {state.machineRegistry === 'environment'
            ? `Create machines.json on ${head} with your current machines and this entry. Until that file exists, the guard reads its machines from environment settings.`
            : `Add the entry to machines.json on ${head}.`}
        </li>
        <li>
          Restart the guard when no request is running. Loaded models stay
          loaded across the restart; requests in flight are cut.
        </li>
      </ol>
      <form
        className="fleet-add-form"
        aria-label={'Registry entry for a ' + (windows ? 'Windows PC' : 'Mac')}
        onSubmit={(e) => e.preventDefault()}
      >
        <label className="field">
          Machine kind
          <Choice
            value={kind}
            onChange={(value) => {
              const next = KIND_OPTIONS.find((o) => o.value === value);
              if (next) setKind(next.value);
            }}
            options={KIND_OPTIONS}
            label="Machine kind"
          />
        </label>
        {fields.map((field) => {
          const error = visited[field.key] || filled ? errors[field.key] : '';
          return (
            <div className="field" key={field.key}>
              <label htmlFor={'add-machine-' + field.key}>{field.label}</label>
              <Input
                id={'add-machine-' + field.key}
                value={draft[field.key]}
                placeholder={field.placeholder || undefined}
                autoComplete="off"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                inputMode={
                  field.key === 'swapUrl'
                    ? 'url'
                    : field.key === 'broadcast'
                      ? 'decimal'
                      : undefined
                }
                aria-invalid={error ? true : undefined}
                aria-describedby={
                  error
                    ? 'add-machine-' + field.key + '-error'
                    : field.key === 'label'
                      ? 'add-machine-id'
                      : undefined
                }
                onChange={(e) =>
                  setDraft({ ...draft, [field.key]: e.target.value })
                }
                onBlur={() => setVisited({ ...visited, [field.key]: true })}
              />
              {field.key === 'label' && (
                <p className="helper" id="add-machine-id">
                  Machine id: {id || '—'}
                </p>
              )}
              {error && (
                <p
                  className="error-text"
                  id={'add-machine-' + field.key + '-error'}
                >
                  {error}
                </p>
              )}
            </div>
          );
        })}
        {complete ? (
          <div className="registry-entry">
            <pre>
              <code>{entry}</code>
            </pre>
            <CopyButton value={entry} label="Copy registry entry" />
          </div>
        ) : (
          <p className="helper">
            {filled
              ? 'Correct the fields marked above to produce the entry for machines.json.'
              : 'Fill in every field to produce the entry for machines.json.'}
          </p>
        )}
      </form>
    </>
  );
}

export function Machines({
  state,
  traces,
  focus,
  onChat,
  onLibrary,
  onStudio,
  confirm,
}: {
  state: DeckState;
  traces: RequestTrace[];
  focus: { id: string } | null;
  onChat: (model: string) => void;
  onLibrary: () => void;
  onStudio?: () => void;
  confirm?: (action: ConfirmAction) => void;
}) {
  const known = fleet(state),
    head = machineLabel('head', known),
    shared = { state, traces, known, onChat, onLibrary, onStudio, confirm };
  const [chosen, setChosen] = useState<string | null>(null),
    [adding, setAdding] = useState(false);
  const selected =
    known.machines.find((m) => m.id === chosen)?.id ||
    known.machines[0]?.id ||
    '';
  useEffect(() => {
    if (!focus) return;
    setChosen(focus.id);
    const frame = requestAnimationFrame(() => {
      const target = document.getElementById('machine-' + focus.id);
      target?.scrollIntoView({ block: 'nearest' });
      target?.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
  }, [focus]);
  const online = known.machines.filter((m) => m.online).length;
  const requests = state.activeRequests + (state.queuedRequests || 0);
  const summary = known.machines.length
    ? `${count(online, 'machine', 'machines')} online, ${count(state.running.length, 'model', 'models')} loaded, ${
        requests
          ? count(requests, 'request', 'requests') + ' in flight'
          : 'nothing in flight'
      }.`
    : '';
  return (
    <div className="page-body machines-page">
      <div className="page-heading machines-heading">
        <div className="machines-title">
          <h1>Machines</h1>
          {summary && <p>{summary}</p>}
        </div>
        {state.machineRegistry !== undefined && (
          <Button variant="outline" onClick={() => setAdding(true)}>
            Add a machine
          </Button>
        )}
      </div>
      {known.machines.length ? (
        <Tabs
          className="fleet-tabs"
          value={selected}
          onValueChange={(value) => setChosen(String(value))}
        >
          <TabsList className="fleet-tiles" aria-label="Fleet">
            {known.machines.map((m) => (
              <MachineTile
                key={m.id}
                machine={m}
                lane={laneFor(state, [m.id])}
              />
            ))}
          </TabsList>
          {known.machines.map((m) => (
            <MachineDetail key={m.id} machine={m} {...shared} />
          ))}
        </Tabs>
      ) : (
        <EmptyView
          icon={<Server size={28} />}
          title="No machines reported"
          description={`The guard on ${head} has not reported any machines or disks. Check that it is running, then retry the connection.`}
        />
      )}
      <Dialog open={adding} onOpenChange={setAdding}>
        <DialogContent id="add-machine" className="add-machine-dialog">
          {adding && <AddMachine state={state} known={known} />}
        </DialogContent>
      </Dialog>
    </div>
  );
}
