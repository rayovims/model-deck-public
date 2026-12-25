'use client';
// Authentication endpoints require a document navigation through the Sites gateway.
/* oxlint-disable next/no-html-link-for-pages */
import {
  useCallback,
  useMemo,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import {
  Activity,
  ListTodo,
  ArrowDownToLine,
  AudioLines,
  CircleAlert,
  CircleCheck,
  Layers,
  LockKeyhole,
  MessageSquare,
  Receipt,
  Search,
  Server,
  Settings2,
  X,
} from 'lucide-react';
import { usePhoneLayout } from '@/hooks/use-mobile';
import { useVisibleViewport } from '@/hooks/use-viewport';
import { useRequestFeed } from '@/hooks/use-request-feed';
import { Button, buttonVariants } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import {
  BrandMark,
  InstrumentRow,
  StateMark,
  type StateForm,
} from './instruments';
import { Busy, ErrorBox, Meter, useRemote } from './deck-controls';
import { Discover } from './discover';
import { Library, type ConfirmAction } from './library';
import { Developer } from './developer';
import { Usage } from './usage';
import { ChatPanel } from './chat';
import { Tasks } from './tasks';
import { ImageGeneration } from './image-generation';
import { VoiceStudio } from './voice';
import { ImageIcon } from 'lucide-react';
import { Downloads } from './downloads';
import { LogoutButton } from './auth-panel';
import { Machines, fleetSections, memoryReading } from './machines';
import { activeStatus, bytes, deckApi, elapsed } from '@/lib/deck-api';
import {
  fleet as readFleet,
  laneFor,
  loadShare,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
  type Fleet,
  type FleetMachine,
} from '@/lib/machines';
import type {
  DeckState,
  Lane,
  LoadProgress,
  Model,
  View,
} from '@/lib/deck-types';
import { useProductName } from './product-name';
const navigation = [
  { id: 'chat' as const, label: 'Chat', icon: MessageSquare },
  { id: 'tasks' as const, label: 'Tasks', icon: ListTodo },
  { id: 'library' as const, label: 'Library', icon: Layers },
  { id: 'machines' as const, label: 'Machines', icon: Server },
  { id: 'images' as const, label: 'Create', icon: ImageIcon },
  { id: 'voice' as const, label: 'Voice', icon: AudioLines },
  { id: 'discover' as const, label: 'Discover', icon: Search },
  { id: 'developer' as const, label: 'Developer', icon: Activity },
  { id: 'usage' as const, label: 'Usage', icon: Receipt },
];
type Notice = { id: number; text: string; tone: 'success' | 'failure' };

function signInPath() {
  return (
    '/sign-in?return_to=' +
    encodeURIComponent(window.location.pathname + window.location.search)
  );
}

// A model on a whole group is listed once, under the group and not its members.
function loadedModels(state: DeckState, known: Fleet, machines: string[]) {
  const group = known.groups.find(
    (g) =>
      g.members.length > machines.length &&
      machines.every((id) => g.members.includes(id)),
  );
  return state.models.filter((m) => {
    const ids = modelMachineIds(m, known);
    return (
      state.running.includes(m.id) &&
      machines.every((id) => ids.includes(id)) &&
      !group?.members.every((id) => ids.includes(id))
    );
  });
}
function LoadedModels({
  id,
  models,
  known,
}: {
  id?: string;
  models: Model[];
  known: Fleet;
}) {
  return models.length ? (
    <span className="machine-models" id={id}>
      {models.map((m) => {
        const title = modelTitle(m, known);
        return (
          <span key={m.id} title={title}>
            {title}
          </span>
        );
      })}
    </span>
  ) : null;
}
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
  'image-generation': 'ComfyUI work',
};
function laneWords(lane: Lane | null) {
  if (!lane) return null;
  const count = lane.activeRequests + lane.queuedRequests;
  if (lane.held) return OPERATION_LABELS[lane.operation || ''] || 'Working';
  if (!count) return 'Idle';
  return count === 1 ? '1 request' : `${count} requests`;
}
function LaneActivity({ lane }: { lane: Lane | null }) {
  const words = laneWords(lane);
  if (!lane || !words) return null;
  const working = lane.held || lane.activeRequests + lane.queuedRequests > 0;
  return (
    <span className="lane-activity">
      {working && <StateMark form={lane.held ? 'changing' : 'live'} />}
      {words}
    </span>
  );
}
function powerWords(machine: FleetMachine) {
  const power = machine.telemetry?.power?.state;
  if (power === 'sleeping') return 'Going to sleep';
  if (machine.online) return null;
  if (power === 'asleep') return 'Asleep';
  return power === 'waking' ? 'Waking up' : 'Offline';
}
function machineForm(machine: FleetMachine): StateForm {
  const power = machine.telemetry?.power?.state;
  if (power === 'waking' || power === 'sleeping') return 'changing';
  if (machine.online) return 'live';
  return power === 'asleep' ? 'idle' : 'unavailable';
}
function SidebarMachine({
  machine,
  models,
  lane,
  known,
  onOpen,
}: {
  machine: FleetMachine;
  models: Model[];
  lane: Lane | null;
  known: Fleet;
  onOpen: () => void;
}) {
  const modelsId = useId();
  const reading = memoryReading(machine);
  const power = powerWords(machine);
  const free = reading
    ? `${Math.round(reading.free)} GiB free of ${Math.round(reading.total)}`
    : null;
  const spoken = power
    ? [machine.name, power]
    : [
        machine.name,
        free ? (reading?.gpu ? 'GPU ' : '') + free : 'No memory reading',
        laneWords(lane),
      ];
  return (
    <button
      type="button"
      className="machine-card"
      aria-label={spoken.filter(Boolean).join(', ')}
      aria-describedby={models.length ? modelsId : undefined}
      onClick={onOpen}
    >
      <span className="machine-line">
        <StateMark form={machineForm(machine)} />
        <span className="machine-name">{machine.name}</span>
        {power ? (
          <span className="machine-state">{power}</span>
        ) : (
          <LaneActivity lane={lane} />
        )}
      </span>
      {!power && (
        <span className="machine-reading">
          {reading?.gpu && <span className="machine-reading-kind">GPU </span>}
          {free || '— GiB free'}
        </span>
      )}
      <LoadedModels id={modelsId} models={models} known={known} />
    </button>
  );
}
function ConnectionLine({
  state,
  failed,
}: {
  state: DeckState | null;
  failed: boolean;
}) {
  const ready = state && !failed ? state.running.length : 0;
  return (
    <p className="connection-line">
      <StateMark form={failed ? 'unavailable' : state ? 'live' : 'changing'} />
      <span>
        {failed
          ? 'Connection unavailable'
          : state
            ? 'Connected'
            : 'Connecting to your machines'}
      </span>
      {ready > 0 && (
        <span className="connection-detail">
          {ready} {ready === 1 ? 'model' : 'models'} ready
        </span>
      )}
    </p>
  );
}
function LoadStrip({
  loading,
  state,
  known,
}: {
  loading: LoadProgress;
  state: DeckState;
  known: Fleet;
}) {
  const model = state.models.find((m) => m.id === loading.model);
  const share = loadShare(loading);
  return (
    <div className="load-banner">
      <p className="load-banner-title">
        <StateMark form="changing" />
        <span>
          Loading {model ? modelTitle(model, known) : loading.model}
          {model && ' on ' + modelMachine(model, known)}
        </span>
      </p>
      <p className="load-banner-time">
        {elapsed(loading.elapsedSeconds * 1000)} elapsed
        {!!loading.typicalSeconds &&
          ', estimated ' + elapsed(loading.typicalSeconds * 1000)}
      </p>
      <Meter
        value={share === null ? null : Math.min(100, share * 100)}
        label="Estimated model loading progress"
      />
    </div>
  );
}

export function Deck() {
  const appName = useProductName();
  useVisibleViewport();
  const phone = usePhoneLayout();
  const [inFlight, setInFlight] = useState(false);
  // Anything in flight makes both polls faster so live numbers keep moving.
  const fleet = useRemote<DeckState>('state', inFlight ? 1000 : 2500),
    requests = useRequestFeed(inFlight ? 500 : 2000);
  const [view, setView] = useState<View>('chat'),
    [chatId, setChatId] = useState<string | null>(null),
    [selectedModel, setSelectedModel] = useState(''),
    [downloads, setDownloads] = useState(false),
    [settings, setSettings] = useState(false),
    [token, setToken] = useState(''),
    [braveKey, setBraveKey] = useState(''),
    [saving, setSaving] = useState<'token' | 'brave' | null>(null),
    [settingsError, setSettingsError] = useState(''),
    [notices, setNotices] = useState<Notice[]>([]),
    [confirmation, setConfirmation] = useState<ConfirmAction | null>(null),
    [confirming, setConfirming] = useState(false),
    [confirmError, setConfirmError] = useState(''),
    [machineFocus, setMachineFocus] = useState<{ id: string } | null>(null);
  const operations = useRef(new Set<string>());
  const operationsSeeded = useRef(false);
  const runningModels = useRef<string[]>([]);
  const noticeCount = useRef(0);
  const dismiss = useCallback((id: number) => {
    setNotices((list) => list.filter((n) => n.id !== id));
  }, []);
  // Successes clear themselves after 5 seconds; failures stay until dismissed.
  const notify = useCallback(
    (text: string, tone: Notice['tone'] = 'failure') => {
      const id = ++noticeCount.current;
      setNotices((list) =>
        [...list.filter((n) => n.text !== text), { id, text, tone }].slice(-3),
      );
      if (tone === 'success') window.setTimeout(() => dismiss(id), 5000);
    },
    [dismiss],
  );
  const unauthorized = !!fleet.error && [401, 403].includes(fleet.error.status);
  const state = useMemo(
      () =>
        unauthorized
          ? null
          : fleet.data
            ? {
                ...fleet.data,
                locked: fleet.data.locked || !!fleet.error,
                lockReason: fleet.error
                  ? 'The machine connection is unavailable.'
                  : fleet.data.lockReason,
              }
            : null,
      [unauthorized, fleet.data, fleet.error],
    ),
    traces = unauthorized ? [] : requests.traces;
  useEffect(() => {
    setInFlight(
      !!fleet.data &&
        !fleet.error &&
        !!(fleet.data.activeRequests || fleet.data.queuedRequests),
    );
  }, [fleet.data, fleet.error]);
  function refresh() {
    fleet.refresh();
    requests.refresh();
  }
  useEffect(() => {
    const url = new URL(window.location.href),
      v = url.searchParams.get('view');
    if (v === 'studio') setView('images');
    else if (navigation.some((n) => n.id === v)) setView(v as View);
    const c = url.searchParams.get('chat');
    if (c && /^[a-f0-9]{24}$/.test(c)) setChatId(c);
  }, []);
  useEffect(() => {
    if (!state || fleet.error) return;
    // A speech model never becomes the chat model.
    const speech = new Set(
      state.models.filter((m) => m.capabilities?.speech).map((m) => m.id),
    );
    const running = state.running.filter((id) => !speech.has(id));
    const loadedModel = running.find(
      (id) => !runningModels.current.includes(id),
    );
    runningModels.current = state.running;
    if (loadedModel && !chatId) setSelectedModel(loadedModel);
    else if (!selectedModel)
      setSelectedModel(
        running[0] || state.models.find((m) => !speech.has(m.id))?.id || '',
      );
  }, [state, selectedModel, fleet.error, chatId]);
  useEffect(() => {
    if (!state) return;
    for (const op of state.operations) {
      if (op.status !== 'running' && !operations.current.has(op.id)) {
        operations.current.add(op.id);
        const stale = state.serverTime - (op.completedAt || 0) >= 20;
        // Errors from before this page opened are not replayed, but one first
        // seen later (after a sleep or a suspended tab) shows whatever its age.
        if (op.error ? stale && !operationsSeeded.current : stale) continue;
        if (op.error) notify(op.error);
        else
          notify(
            op.kind === 'load'
              ? 'Model loaded and ready.'
              : op.kind === 'configure'
                ? 'Runtime profile created.'
                : op.kind === 'unload'
                  ? 'Models unloaded.'
                  : 'Library updated.',
            'success',
          );
      }
    }
    operationsSeeded.current = true;
  }, [state, notify]);
  function openMachine(id: string) {
    navigate('machines');
    setMachineFocus({ id });
  }
  function navigate(next: View) {
    setView(next);
    setMachineFocus(null);
    const url = new URL(window.location.href);
    url.searchParams.set('view', next);
    if (next === 'chat' && chatId) url.searchParams.set('chat', chatId);
    else url.searchParams.delete('chat');
    window.history.replaceState(null, '', url);
  }
  function chooseChat(id: string | null) {
    setChatId(id);
    const url = new URL(window.location.href);
    if (id) url.searchParams.set('chat', id);
    else url.searchParams.delete('chat');
    window.history.replaceState(null, '', url);
  }
  function openChat(model: string, id?: string) {
    setSelectedModel(model);
    setChatId(id || null);
    setView('chat');
    const url = new URL(window.location.href);
    url.searchParams.set('view', 'chat');
    if (id) url.searchParams.set('chat', id);
    else url.searchParams.delete('chat');
    window.history.replaceState(null, '', url);
  }
  const known = state && readFleet(state);
  const destinations = navigation;
  // Phones keep eight 44px tabs: Voice shares the Create tab there.
  const phoneDestinations = navigation.filter((n) => n.id !== 'voice');
  const downloadCount =
    state?.downloads.filter(
      (d) => activeStatus(d.status) || d.status === 'paused',
    ).length || 0;
  const requestCount =
    state && !fleet.error
      ? state.activeRequests + (state.queuedRequests || 0)
      : 0;
  const head = machineLabel('head', known || undefined);
  const lockReason =
    state?.locked && !state.loading && !fleet.error && view !== 'chat'
      ? state.lockReason ||
        'Model controls are paused until the current request or session finishes.'
      : '';
  function openSettings() {
    setSettingsError('');
    setSettings(true);
  }
  // Only a failed cleanup locks the fleet; the owner lifts it here once the
  // cause is dealt with.
  function resumeRecovery() {
    setConfirmation({
      title: 'Resume after recovery?',
      description: `This unloads every model on every machine and checks that ${head}’s memory is free, then reopens model changes and inference. Running requests and model operations must finish first.`,
      label: 'Resume after recovery',
      cancel: 'Keep it locked',
      action: async () => {
        await deckApi('recovery/resume', 'POST', {});
        notify(
          'Recovery finished. Model changes and inference are open again.',
          'success',
        );
      },
    });
  }
  async function saveToken() {
    setSaving('token');
    setSettingsError('');
    try {
      await deckApi('settings/huggingface', 'PUT', { token: token.trim() });
      setToken('');
      setSettings(false);
      notify('Hugging Face access updated.', 'success');
      refresh();
    } catch (e) {
      setSettingsError((e as Error).message);
    } finally {
      setSaving(null);
    }
  }
  async function confirm() {
    if (!confirmation) return;
    setConfirming(true);
    setConfirmError('');
    try {
      await confirmation.action();
      setConfirmation(null);
      refresh();
    } catch (e) {
      setConfirmError((e as Error).message);
    } finally {
      setConfirming(false);
    }
  }
  async function saveBrave() {
    setSaving('brave');
    setSettingsError('');
    try {
      await deckApi('settings/brave', 'PUT', { key: braveKey.trim() });
      setBraveKey('');
      setSettings(false);
      notify('Brave Search access updated.', 'success');
      refresh();
    } catch (e) {
      setSettingsError((e as Error).message);
    } finally {
      setSaving(null);
    }
  }
  return (
    <div className="deck">
      <span id="developer-requests" hidden>
        {requestCount} {requestCount === 1 ? 'request' : 'requests'} in flight
      </span>
      <span id="unfinished-downloads" hidden>
        {downloadCount} unfinished{' '}
        {downloadCount === 1 ? 'download' : 'downloads'}
      </span>
      {phone !== true && (
        <div className="rail">
          <div className="brand">
            <BrandMark />
            <span>{appName}</span>
          </div>
          <nav className="deck-nav" aria-label="Destinations">
            {destinations.map((n) => (
              <button
                key={n.id}
                type="button"
                aria-current={view === n.id ? 'page' : undefined}
                aria-describedby={
                  n.id === 'developer' && requestCount
                    ? 'developer-requests'
                    : undefined
                }
                onClick={() => navigate(n.id)}
              >
                <n.icon aria-hidden="true" />
                <span>{n.label}</span>
                {n.id === 'developer' && requestCount > 0 && (
                  <span className="nav-count" aria-hidden="true">
                    {requestCount}
                  </span>
                )}
              </button>
            ))}
          </nav>
          <section className="sidebar-machines" aria-label="Fleet">
            {state && known ? (
              <ul className="fleet-list">
                {fleetSections(known)
                  .sort(
                    (a, b) =>
                      Number(b.kind === 'group') - Number(a.kind === 'group'),
                  )
                  .map((section) =>
                    section.kind === 'group' ? (
                      <li
                        className="machine-group"
                        key={'group-' + section.group.id}
                      >
                        <div className="machine-group-head">
                          <span>{section.group.name}</span>
                          <LaneActivity
                            lane={laneFor(state, section.group.members)}
                          />
                        </div>
                        <LoadedModels
                          models={loadedModels(
                            state,
                            known,
                            section.group.members,
                          )}
                          known={known}
                        />
                        <ul>
                          {section.members.map((m) => (
                            <li key={m.id}>
                              <SidebarMachine
                                machine={m}
                                models={loadedModels(state, known, [m.id])}
                                lane={null}
                                known={known}
                                onOpen={() => openMachine(m.id)}
                              />
                            </li>
                          ))}
                        </ul>
                      </li>
                    ) : (
                      <li key={section.machine.id}>
                        <SidebarMachine
                          machine={section.machine}
                          models={loadedModels(state, known, [
                            section.machine.id,
                          ])}
                          lane={laneFor(state, [section.machine.id])}
                          known={known}
                          onOpen={() => openMachine(section.machine.id)}
                        />
                      </li>
                    ),
                  )}
              </ul>
            ) : (
              <p className="rail-connecting">
                <StateMark form={fleet.error ? 'unavailable' : 'changing'} />
                {fleet.error
                  ? `Machine readings return when ${appName} reconnects.`
                  : 'Reading your machines'}
              </p>
            )}
          </section>
          <div className="rail-foot" data-slot="sidebar-footer">
            <button
              type="button"
              className="rail-action"
              aria-describedby={
                downloadCount ? 'unfinished-downloads' : undefined
              }
              onClick={() => setDownloads(true)}
            >
              <ArrowDownToLine aria-hidden="true" />
              <span>Downloads</span>
              {downloadCount > 0 && (
                <span className="nav-count" aria-hidden="true">
                  {downloadCount}
                </span>
              )}
            </button>
            <button
              type="button"
              className="rail-action"
              onClick={openSettings}
            >
              <Settings2 aria-hidden="true" />
              <span>Settings</span>
            </button>
            <ConnectionLine state={state} failed={!!fleet.error} />
          </div>
        </div>
      )}
      {phone !== false && (
        <header className="status-strip">
          <ConnectionLine state={state} failed={!!fleet.error} />
          <div className="status-strip-actions">
            <Button
              variant="ghost"
              size="icon-lg"
              className="strip-downloads"
              aria-label="Downloads"
              aria-describedby={
                downloadCount ? 'unfinished-downloads' : undefined
              }
              onClick={() => setDownloads(true)}
            >
              <ArrowDownToLine className="size-5" aria-hidden="true" />
              {downloadCount > 0 && (
                <span className="strip-count" aria-hidden="true">
                  {downloadCount}
                </span>
              )}
            </Button>
            <Button
              variant="ghost"
              size="icon-lg"
              aria-label="Settings"
              onClick={openSettings}
            >
              <Settings2 className="size-5" aria-hidden="true" />
            </Button>
          </div>
        </header>
      )}
      <main className="workspace">
        {(notices.length > 0 ||
          !!fleet.error ||
          !!state?.loading ||
          !!lockReason) && (
          <div className="banner-stack">
            {notices.length > 0 && (
              <div className="notice">
                {notices.map((n) => (
                  <output key={n.id} className="notice-row" data-tone={n.tone}>
                    {n.tone === 'success' ? (
                      <CircleCheck className="notice-icon" aria-hidden="true" />
                    ) : (
                      <CircleAlert className="notice-icon" aria-hidden="true" />
                    )}
                    <span>{n.text}</span>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Dismiss notification"
                      onClick={() => dismiss(n.id)}
                    >
                      <X aria-hidden="true" />
                    </Button>
                  </output>
                ))}
              </div>
            )}
            {fleet.error && (
              <div className="connection-error">
                <ErrorBox message={fleet.error.message} retry={fleet.refresh}>
                  {unauthorized && (
                    <a
                      data-slot="button"
                      className={buttonVariants({
                        variant: 'secondary',
                        size: 'sm',
                        className: 'sign-in-link',
                      })}
                      href={signInPath()}
                    >
                      Sign in
                    </a>
                  )}
                </ErrorBox>
              </div>
            )}
            {state?.loading && known && (
              <LoadStrip loading={state.loading} state={state} known={known} />
            )}
            {lockReason && (
              <div className="lock-banner">
                <LockKeyhole aria-hidden="true" />
                <span>{lockReason}</span>
                <Button variant="secondary" size="sm" onClick={resumeRecovery}>
                  Resume after recovery
                </Button>
              </div>
            )}
          </div>
        )}
        {!unauthorized && view === 'discover' && (
          <section className="view" data-view="discover">
            <Discover
              state={state}
              notify={notify}
              onDownload={() => {
                refresh();
                setDownloads(true);
              }}
              onOpenSettings={openSettings}
            />
          </section>
        )}
        {!state && view !== 'discover' && !fleet.error && (
          <section className="view">
            <Busy label="Connecting to your machines" />
          </section>
        )}
        {state && view === 'tasks' && (
          <section className="view" data-view="tasks">
            <Tasks state={state} />
          </section>
        )}
        {state && view === 'library' && (
          <section className="view" data-view="library">
            <Library
              state={state}
              traces={traces}
              refresh={refresh}
              notify={notify}
              confirm={setConfirmation}
              onChat={openChat}
              onDiscover={() => navigate('discover')}
              onMachine={openMachine}
            />
          </section>
        )}
        {state && view === 'machines' && (
          <section className="view" data-view="machines">
            <Machines
              state={state}
              traces={traces}
              focus={machineFocus}
              onChat={openChat}
              onLibrary={() => navigate('library')}
              onStudio={() => navigate('images')}
              confirm={setConfirmation}
            />
          </section>
        )}
        {state &&
          phone !== false &&
          (view === 'images' || view === 'voice') && (
            <nav className="create-switch" aria-label="Create">
              <Button
                variant={view === 'images' ? 'default' : 'outline'}
                size="sm"
                aria-current={view === 'images' ? 'page' : undefined}
                onClick={() => navigate('images')}
              >
                Images and video
              </Button>
              <Button
                variant={view === 'voice' ? 'default' : 'outline'}
                size="sm"
                aria-current={view === 'voice' ? 'page' : undefined}
                onClick={() => navigate('voice')}
              >
                Voice
              </Button>
            </nav>
          )}
        {state && view === 'images' && (
          <section className="view" data-view="images">
            <ImageGeneration state={state} confirm={setConfirmation} />
          </section>
        )}
        {state && view === 'voice' && (
          <section className="view" data-view="voice">
            <VoiceStudio state={state} confirm={setConfirmation} />
          </section>
        )}

        {state && view === 'developer' && (
          <section className="view" data-view="developer">
            <Developer
              state={state}
              traces={traces}
              refresh={refresh}
              onChat={openChat}
            />
          </section>
        )}
        {state && view === 'usage' && (
          <section className="view" data-view="usage">
            <Usage />
          </section>
        )}
        {state && (
          <section className="view" data-view="chat" hidden={view !== 'chat'}>
            <ChatPanel
              state={state}
              traces={traces}
              chatId={chatId}
              setChatId={chooseChat}
              selectedModel={selectedModel}
              setSelectedModel={setSelectedModel}
              confirm={setConfirmation}
              refresh={refresh}
              onMachine={openMachine}
              shown={view === 'chat'}
            />
          </section>
        )}
      </main>
      {phone !== false && (
        <nav className="tab-bar" aria-label="Destinations">
          {phoneDestinations.map((n) => (
            <button
              key={n.id}
              type="button"
              className="tab"
              aria-label={n.label}
              aria-current={
                view === n.id || (n.id === 'images' && view === 'voice')
                  ? 'page'
                  : undefined
              }
              aria-describedby={
                n.id === 'developer' && requestCount
                  ? 'developer-requests'
                  : undefined
              }
              onClick={() => navigate(n.id)}
            >
              <n.icon aria-hidden="true" />
              <span>{n.id === 'developer' ? 'Dev' : n.label}</span>
              {n.id === 'developer' && requestCount > 0 && (
                <span className="tab-count" aria-hidden="true">
                  {requestCount}
                </span>
              )}
            </button>
          ))}
        </nav>
      )}
      <Dialog open={downloads} onOpenChange={setDownloads}>
        <DialogContent className="downloads-dialog">
          <DialogHeader>
            <DialogTitle>Downloads</DialogTitle>
            <DialogDescription>
              Verified files, saved directly to your machines.
            </DialogDescription>
          </DialogHeader>
          <Downloads
            confirm={setConfirmation}
            locked={!state || state.locked}
            connected={!!state}
            jobs={state?.downloads || []}
            refresh={refresh}
            known={known || undefined}
          />
        </DialogContent>
      </Dialog>
      <Dialog open={settings} onOpenChange={setSettings}>
        <DialogContent className="workspace-settings-dialog">
          <DialogHeader>
            <DialogTitle>Workspace settings</DialogTitle>
            <DialogDescription>
              Model downloads, web search, Developer sessions and machine
              storage.
            </DialogDescription>
          </DialogHeader>
          {settingsError && <ErrorBox message={settingsError} />}
          <form
            className="settings-group"
            onSubmit={(e) => {
              e.preventDefault();
              void saveToken();
            }}
          >
            <label className="field">
              <span className="field-title">Hugging Face read token</span>
              <Input
                aria-label="Hugging Face read token"
                type="password"
                autoComplete="off"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder={
                  state?.hasHubToken
                    ? 'A token is saved. Enter a replacement.'
                    : 'hf_…'
                }
              />
            </label>
            <p className="helper">
              {state?.hasHubToken
                ? 'Leave empty and save to remove the saved token.'
                : 'Public models work without a token. Gated models also require access approval on Hugging Face.'}{' '}
              Tokens are encrypted on {head}.
            </p>
            <div className="settings-actions">
              <Button
                type="submit"
                variant="secondary"
                disabled={!!saving || !state}
              >
                {saving === 'token' ? 'Saving…' : 'Save access settings'}
              </Button>
            </div>
          </form>
          <form
            className="settings-group"
            onSubmit={(e) => {
              e.preventDefault();
              void saveBrave();
            }}
          >
            <label className="field">
              <span className="field-title">Brave Search API key</span>
              <Input
                aria-label="Brave Search API key"
                type="password"
                autoComplete="off"
                value={braveKey}
                onChange={(e) => setBraveKey(e.target.value)}
                maxLength={512}
                placeholder={
                  state?.hasBraveKey
                    ? 'A key is saved. Enter a replacement.'
                    : 'Enter your Brave Search key'
                }
              />
            </label>
            <p className="helper">
              Encrypted on {head}. The model never sees the key.{' '}
              {state?.hasBraveKey
                ? 'Leave empty and save to remove it.'
                : 'Enables web search in chats. Reading a public URL works without a key.'}
            </p>
            <div className="settings-actions">
              <Button
                type="submit"
                variant="secondary"
                disabled={!!saving || !state}
              >
                {saving === 'brave' ? 'Saving…' : 'Save Brave key'}
              </Button>
            </div>
          </form>
          <section
            className="settings-group"
            aria-labelledby="settings-sessions"
          >
            <h3 id="settings-sessions">Developer sessions</h3>
            <p className="helper">
              Session counts and timings are saved on {head} until deleted.
              Deleting sessions also removes request previews. Saved chats
              remain.
            </p>
            <div className="settings-actions">
              <Button
                variant="destructive"
                disabled={!state}
                onClick={() => {
                  setSettings(false);
                  setConfirmError('');
                  setConfirmation({
                    title: 'Delete all session data?',
                    description:
                      'This permanently deletes every Developer session, request record and payload preview, then starts an empty session. Requests already in flight will not be recorded again. Saved chats remain.',
                    label: 'Delete all session data',
                    action: async () => {
                      await deckApi('sessions', 'DELETE');
                      refresh();
                    },
                  });
                }}
              >
                Delete all session data
              </Button>
            </div>
          </section>
          <section
            className="settings-group"
            aria-labelledby="settings-storage"
          >
            <h3 id="settings-storage">Model storage</h3>
            {state?.disks.length ? (
              state.disks.map((d) => (
                <InstrumentRow
                  key={d.id}
                  title={machineLabel(d.id, known || undefined)}
                  value={
                    d.online
                      ? `${bytes(d.free)} free of ${bytes(d.total)}`
                      : 'Offline'
                  }
                />
              ))
            ) : (
              <p className="helper">
                Storage readings appear once {appName} reaches your machines.
              </p>
            )}
          </section>
          <section
            className="settings-group"
            aria-labelledby="settings-account"
          >
            <h3 id="settings-account">Account</h3>
            <LogoutButton />
          </section>
        </DialogContent>
      </Dialog>
      <AlertDialog
        open={!!confirmation}
        onOpenChange={(open) => {
          if (!open && !confirming) {
            setConfirmation(null);
            setConfirmError('');
          }
        }}
      >
        <AlertDialogContent className="confirm-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>{confirmation?.title}</AlertDialogTitle>
            <AlertDialogDescription>
              {confirmation?.description}
            </AlertDialogDescription>
          </AlertDialogHeader>
          {confirmError && <ErrorBox message={confirmError} />}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={confirming}>
              {confirmation?.cancel || 'Keep it'}
            </AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={(e) => {
                e.preventDefault();
                void confirm();
              }}
              disabled={confirming}
            >
              {confirming ? 'Working…' : confirmation?.label}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
