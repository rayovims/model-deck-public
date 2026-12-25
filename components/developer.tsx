'use client';
import { useState } from 'react';
import { ChevronDown, Search } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet';
import {
  InstrumentPanel,
  InstrumentRow,
  InstrumentRule,
  RateFigure,
  StateMark,
  TuningScale,
  type StateForm,
} from './instruments';
import { ConnectDialog } from './connect';
import { Choice, ErrorBox, useRemote } from './deck-controls';
import {
  activeStatus,
  deckApi,
  elapsed,
  labelStatus,
  rate,
  tokens,
} from '@/lib/deck-api';
import {
  contextUse,
  generationRate,
  outputTokens,
  percent,
  promptRate,
  promptSpeed,
  requestLog,
  sourceLabel,
  type LogLine,
} from '@/lib/live-metrics';
import type {
  DeckState,
  Lane,
  Model,
  RequestDetail,
  RequestSession,
  RequestTrace,
} from '@/lib/deck-types';
import {
  engineLabel,
  fleet,
  laneFor,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
  type FleetMachine,
} from '@/lib/machines';
import { useRequestFeed } from '@/hooks/use-request-feed';
import { RequestProgress, LiveElapsed } from './request-progress';
import { RequestPayloads } from './request-payloads';
import { useProductName } from './product-name';

const PHONE_LOG_LINES = 8;
const LOG_FIGURE =
  /(\d+m \d+s|\d[\d,]*(?:\.\d+)?[KMB]?(?: (?:tok\/s|ms|s)\b)?)/;

function plural(count: number, noun: string) {
  return `${count.toLocaleString('en-US')} ${noun}${count === 1 ? '' : 's'}`;
}

function clock(at: number, milliseconds = false) {
  const date = new Date(at * 1000);
  const time = date.toLocaleTimeString([], {
    hourCycle: 'h23',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
  if (milliseconds)
    return time + '.' + String(date.getMilliseconds()).padStart(3, '0');
  return date.toDateString() === new Date().toDateString()
    ? time
    : date.toLocaleDateString([], { month: 'short', day: 'numeric' }) +
        ', ' +
        time;
}

function figure(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : value.toFixed(1);
}

function requestForm(status: string): StateForm {
  if (status === 'generating') return 'live';
  if (status === 'queued' || status === 'completed') return 'idle';
  if (['failed', 'rejected', 'cancelled'].includes(status))
    return 'unavailable';
  return 'changing';
}

function RequestState({ status }: { status: string }) {
  return (
    <span className="request-state" data-status={status}>
      <StateMark form={requestForm(status)} />
      {labelStatus(status)}
    </span>
  );
}

function LogText({ line }: { line: LogLine }) {
  if (line.kind === 'request' || line.kind === 'failed') return line.text;
  return line.text
    .split(LOG_FIGURE)
    .map((part, index) => (index % 2 ? <b key={index}>{part}</b> : part));
}

function RequestLog({
  traces,
  name,
}: {
  traces: RequestTrace[];
  name: (model: string) => string;
}) {
  const appName = useProductName();
  const [expanded, setExpanded] = useState(false);
  const lines = requestLog(traces, name, appName).reverse();
  const covered = new Set(lines.map((line) => line.id)).size;
  return (
    <section className="request-log" aria-labelledby="request-log-title">
      <div className="developer-section-head">
        <h2 id="request-log-title">Request log</h2>
        <span>
          {!traces.length
            ? 'Nothing logged yet'
            : covered < traces.length
              ? `Latest ${covered} of ${plural(traces.length, 'request')}`
              : `${plural(traces.length, 'request')}, newest first`}
        </span>
      </div>
      <ol data-expanded={expanded || undefined}>
        {lines.map((line) => (
          <li key={line.id + line.kind} className={'log-' + line.kind}>
            <time dateTime={new Date(line.at * 1000).toISOString()}>
              {clock(line.at, true)}
            </time>
            <span>
              <LogText line={line} />
            </span>
          </li>
        ))}
        {!lines.length && (
          <li className="log-empty">
            Requests from Chat and connected apps appear here as they arrive.
          </li>
        )}
      </ol>
      {lines.length > PHONE_LOG_LINES && (
        <Button
          variant="ghost"
          className="request-log-more"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded
            ? 'Show the latest lines'
            : `Show all ${lines.length} lines`}
        </Button>
      )}
    </section>
  );
}

function requestTokens(trace: RequestTrace, kind: 'input' | 'output') {
  const total =
    kind === 'input' ? trace.totalPromptTokens : trace.totalCompletionTokens;
  const latest = kind === 'input' ? trace.promptTokens : trace.completionTokens;
  return tokens(total || latest != null ? (total ?? latest) : null);
}

function machineReading(value: unknown, unit: string, digits = 0) {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toFixed(digits) + unit
    : null;
}

function machineSummary(machine: FleetMachine | undefined): {
  reading: string;
  aside: string | null;
} {
  if (!machine) return { reading: '—', aside: null };
  if (!machine.online) {
    const power = machine.telemetry?.power?.state;
    return {
      reading:
        power === 'asleep'
          ? 'Asleep'
          : power === 'waking'
            ? 'Waking up'
            : 'Offline',
      aside: null,
    };
  }
  const reading = machine.telemetry;
  const gpuTotal = reading?.gpuMemoryTotalGiB;
  const total = gpuTotal ?? reading?.memoryTotalGiB;
  const used =
    gpuTotal != null
      ? reading?.gpuMemoryUsedGiB
      : (reading?.memoryUsedGiB ??
        (total != null && reading?.memoryAvailableGiB != null
          ? total - reading.memoryAvailableGiB
          : undefined));
  const rest = [
    machineReading(reading?.gpuUtilization, '% GPU'),
    machineReading(reading?.temperature, ' °C'),
    machineReading(reading?.powerWatts, ' W'),
  ].filter(Boolean);
  if (total && used != null)
    return {
      reading: `${Math.round(used)} of ${Math.round(total)} GiB`,
      aside:
        (gpuTotal != null ? ' GPU memory' : '') +
        (rest.length ? ', ' + rest.join(', ') : ''),
    };
  return { reading: rest.length ? rest.join(', ') : 'Connected', aside: null };
}

function holdText(lane: Lane, name: (model: string) => string) {
  const verb =
    lane.operation === 'load'
      ? 'Loading'
      : lane.operation === 'unload'
        ? 'Unloading'
        : null;
  return verb && lane.model
    ? `${verb} ${name(lane.model)}, new requests wait`
    : 'Held for a control operation, new requests wait';
}

function inFlightProgress(trace: RequestTrace) {
  const progress = trace.promptProgress;
  const out = outputTokens(trace);
  if (trace.status === 'processing')
    return progress
      ? `${tokens(progress.processed)} of ${tokens(progress.total)} tokens`
      : 'processing prompt';
  if (trace.status === 'generating')
    return out != null ? `${tokens(out)} tokens` : 'generating';
  if (trace.status === 'queued') return 'waiting for a sequence';
  return labelStatus(trace.status).toLowerCase();
}

function InFlightFigure({ trace }: { trace: RequestTrace }) {
  const progress = trace.promptProgress;
  if (trace.status === 'generating' && trace.decodeTps != null)
    return (
      <RateFigure
        value={trace.decodeTps}
        estimated={!!trace.decodeTpsEstimated}
        unit="tok/s"
        size="row"
      />
    );
  if (trace.status === 'processing' && progress)
    return <>Prompt {percent((progress.processed / progress.total) * 100)}</>;
  if (trace.status === 'queued')
    return (
      <>
        Queued <LiveElapsed trace={trace} phase />
      </>
    );
  return <>{labelStatus(trace.status)}</>;
}

function requestMeta(trace: RequestTrace) {
  return [
    trace.api || 'Model API',
    trace.engine ? engineLabel(trace.engine) : 'runtime not recorded',
    trace.stream ? 'streaming' : 'JSON response',
    trace.httpStatus ? `HTTP ${trace.httpStatus}` : null,
  ]
    .filter(Boolean)
    .join(', ');
}

export function Developer({
  state,
  traces,
  refresh,
  onChat,
}: {
  state: DeckState;
  traces: RequestTrace[];
  refresh: () => void;
  onChat: (model: string, id?: string) => void;
}) {
  const appName = useProductName();
  const [filter, setFilter] = useState('all'),
    [query, setQuery] = useState(''),
    [selected, setSelected] = useState<string | null>(null),
    [focus, setFocus] = useState<string | null>(null),
    [apiOpen, setApiOpen] = useState(false),
    [historyOpen, setHistoryOpen] = useState(true);
  const sessions = useRemote<{ sessions: RequestSession[] }>('sessions', 2000);
  const [sessionId, setSessionId] = useState('');
  const [starting, setStarting] = useState(false);
  const [sessionError, setSessionError] = useState('');
  const sessionList = sessions.data?.sessions || [];
  const chosenSession =
    sessionList.find((s) => s.id === sessionId)?.id ||
    sessionList.find((s) => s.endedAt === null)?.id ||
    '';
  const session = sessionList.find((s) => s.id === chosenSession);
  const history = useRequestFeed(2000, chosenSession || undefined);
  const historyTraces = chosenSession
    ? history.traces.filter((t) => t.sessionId === chosenSession)
    : [];
  async function startSession() {
    setStarting(true);
    setSessionError('');
    try {
      const created = await deckApi<{ id: string }>('sessions', 'POST', {});
      setSessionId(created.id);
      setSelected(null);
      sessions.refresh();
      refresh();
    } catch (e) {
      setSessionError(
        e instanceof Error
          ? e.message
          : 'The session could not be started. Try again.',
      );
    } finally {
      setStarting(false);
    }
  }
  const known = fleet(state);
  const modelOf = (id: string) => state.models.find((m) => m.id === id);
  const name = (model: string) => modelOf(model)?.name || model;
  const title = (model: string) => {
    const found = modelOf(model);
    return found ? modelTitle(found, known) : model;
  };
  const machineOf = (t: RequestTrace) => {
    const found = modelOf(t.model);
    return found ? modelMachine(found, known) : null;
  };
  const origin = (t: RequestTrace) => {
    const machine = machineOf(t);
    return sourceLabel(t.source, appName) + (machine ? ' on ' + machine : '');
  };
  const fromHistory = historyTraces.find((t) => t.id === selected);
  const fromLive = traces.find((t) => t.id === selected);
  const trace =
    fromHistory && fromLive && fromLive.updatedAt > fromHistory.updatedAt
      ? fromLive
      : fromHistory || fromLive;
  const sheet = useRemote<RequestDetail>(
    trace ? 'requests/' + trace.id : null,
    trace && activeStatus(trace.status) ? 500 : 0,
  );
  const live = traces.filter((t) => activeStatus(t.status));
  const focused = live.find((t) => t.id === focus) || live[0];
  const detail = useRemote<RequestDetail>(
    focused ? 'requests/' + focused.id : null,
    500,
  );
  const latest = traces.find((t) => t.status === 'completed');
  const reference = focused || latest;
  const loaded = state.running
    .map((id) => state.models.find((m) => m.id === id))
    .filter((m): m is Model => !!m);
  const capacity = loaded.reduce((sum, m) => sum + (m.concurrency || 1), 0);
  const counters = state.runtime || [];
  const counter = reference
    ? counters.find((c) => c.model === reference.model)
    : counters[0];
  const generation = generationRate(traces, counters);
  const running = live.filter((t) => t.status !== 'queued').length;
  const queued = live.length - running;
  // A request for a model that has left the catalog has no known machine.
  const subject = reference ? modelOf(reference.model) : loaded[0];
  const machineIds = subject
    ? modelMachineIds(subject, known)
    : reference
      ? []
      : ['head'];
  const machineFact = subject
    ? modelMachine(subject, known)
    : reference
      ? 'Machine'
      : machineLabel('head', known);
  const readings = machineIds.map((id) => ({
    id,
    label: machineLabel(id, known),
    ...machineSummary(known.machines.find((m) => m.id === id)),
  }));
  const lane = machineIds.length ? laneFor(state, machineIds) : null;
  const scaleMode =
    generation.value != null
      ? 'live'
      : !live.length && latest?.decodeTps != null
        ? 'rest'
        : 'off';
  const scaleValue =
    scaleMode === 'live'
      ? generation.value
      : scaleMode === 'rest'
        ? latest?.decodeTps
        : null;
  const caption =
    generation.value != null
      ? `tokens per second across ${plural(generation.requests, 'request')}${generation.estimated ? ', estimated' : ''}`
      : generation.requests
        ? `No rate measured yet for ${plural(generation.requests, 'generating request')}`
        : live.length
          ? `Nothing generating yet, ${plural(live.length, 'request')} in flight`
          : latest?.decodeTps != null
            ? `Nothing in flight. Last request at ${rate(latest.decodeTps)}`
            : 'Nothing in flight';
  const prompt = reference?.promptProgress;
  const filtering = !!query || filter !== 'all';
  const rows = historyTraces.filter(
    (t) =>
      (filter === 'all' ||
        (filter === 'active' && activeStatus(t.status)) ||
        (filter === 'errors' && ['failed', 'rejected'].includes(t.status))) &&
      [
        t.model,
        name(t.model),
        t.source,
        origin(t),
        t.id,
        t.endpoint || '',
        t.engine || '',
        t.api || '',
      ]
        .join(' ')
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  const machineRow = (r: (typeof readings)[number], label: string) => (
    <InstrumentRow
      key={r.id}
      title={label}
      value={
        <>
          {r.reading}
          {r.aside && <span className="fact-aside">{r.aside}</span>}
        </>
      }
    />
  );
  return (
    <div className="page-body developer-page">
      <div className="page-heading">
        <h1>Developer</h1>
        <div className="developer-actions">
          {sessionList.length > 0 && (
            <Choice
              label="History session"
              value={chosenSession}
              onChange={(id) => {
                setSessionId(id);
                setSelected(null);
              }}
              options={sessionList.map((s) => ({
                value: s.id,
                label: s.name + (s.endedAt === null ? ' (current)' : ''),
              }))}
            />
          )}
          <Button
            variant="outline"
            onClick={() => void startSession()}
            disabled={starting || !!sessions.error || !sessionList.length}
          >
            {starting ? 'Starting…' : 'Start new session'}
          </Button>
          <Button variant="secondary" onClick={() => setApiOpen(true)}>
            Connect an app
          </Button>
        </div>
      </div>
      {sessions.error && (
        <ErrorBox message={sessions.error.message} retry={sessions.refresh} />
      )}
      {sessionError && (
        <ErrorBox message={sessionError} retry={() => void startSession()} />
      )}
      <div className="developer-bench">
        <div className="developer-instruments">
          <InstrumentPanel
            className="developer-hero"
            aria-label="Live activity"
          >
            <div>
              <span
                className="developer-rate"
                aria-label="Live generation rate"
              >
                <RateFigure value={generation.value} size="hero" />
              </span>
              <p className="developer-rate-caption">{caption}</p>
            </div>
            <TuningScale value={scaleValue} mode={scaleMode} size="hero" />
            <InstrumentRule />
            <div className="live-facts">
              <InstrumentRow
                title="Prompt processing"
                value={
                  <>
                    {promptRate(reference) ?? rate(counter?.promptTps)}
                    {prompt && reference?.status === 'processing' ? (
                      <span className="fact-aside">
                        , {percent((prompt.processed / prompt.total) * 100)}{' '}
                        done
                      </span>
                    ) : null}
                  </>
                }
              />
              <InstrumentRow
                title="First token"
                value={elapsed(reference?.ttftMs)}
              />
              <InstrumentRow
                title="Sequences"
                value={
                  <>
                    {loaded.length
                      ? `${running} of ${capacity} busy`
                      : running
                        ? `${running} busy`
                        : 'No model loaded'}
                    {queued ? (
                      <span className="fact-aside">, {queued} queued</span>
                    ) : null}
                  </>
                }
              />
              <InstrumentRow
                title="Runtime"
                value={
                  <>
                    {counter
                      ? counter.slotsTotal
                        ? `${counter.requestsProcessing} of ${counter.slotsTotal} slots busy`
                        : `${plural(counter.requestsProcessing, 'slot')} busy`
                      : '—'}
                    {counter?.kvCacheUsage != null ? (
                      <span className="fact-aside">
                        , KV cache {percent(counter.kvCacheUsage * 100)}
                      </span>
                    ) : null}
                    {counter?.requestsDeferred ? (
                      <span className="fact-aside">
                        , {counter.requestsDeferred} deferred
                      </span>
                    ) : null}
                  </>
                }
              />
              {lane?.held && (
                <InstrumentRow title="Admission" value={holdText(lane, name)} />
              )}
              {readings.length > 1
                ? readings.map((r) => machineRow(r, r.label))
                : readings.length
                  ? machineRow(readings[0], machineFact)
                  : machineRow(
                      {
                        id: '',
                        label: machineFact,
                        ...machineSummary(undefined),
                      },
                      machineFact,
                    )}
            </div>
          </InstrumentPanel>
          <section className="in-flight" aria-labelledby="in-flight-title">
            <div className="developer-section-head">
              <h2 id="in-flight-title">In flight</h2>
              <span>
                {live.length
                  ? `${running} running${queued ? `, ${queued} queued` : ''}`
                  : 'Nothing in flight'}
              </span>
            </div>
            {live.length ? (
              <ul
                className="developer-group live-requests"
                aria-label="Requests in flight"
                data-choice={live.length > 1 || undefined}
              >
                {live.map((t) => (
                  <li key={t.id}>
                    <button
                      type="button"
                      aria-pressed={t.id === focused?.id}
                      onClick={() => setFocus(t.id)}
                    >
                      <StateMark form={requestForm(t.status)} />
                      <strong>{title(t.model)}</strong>
                      <span className="in-flight-figure">
                        <InFlightFigure trace={t} />
                      </span>
                      <span className="in-flight-meta">
                        {[
                          machineOf(t),
                          sourceLabel(t.source, appName),
                          inFlightProgress(t),
                        ]
                          .filter(Boolean)
                          .join(', ')}
                      </span>
                      <span className="in-flight-elapsed">
                        <LiveElapsed trace={t} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="developer-group in-flight-empty">
                <p>
                  Send a message in Chat or a request from OpenCode. Its body
                  and reply stream here.
                </p>
              </div>
            )}
          </section>
          <RequestLog traces={historyTraces} name={name} />
        </div>
        <div className="developer-workbench">
          <InstrumentPanel
            className="followed-request"
            aria-label="Followed request"
          >
            {focused ? (
              <>
                <div className="bench-head">
                  <div className="bench-title">
                    <div className="bench-name">
                      <StateMark form={requestForm(focused.status)} />
                      <h2>{title(focused.model)}</h2>
                      <span>{labelStatus(focused.status)}</span>
                    </div>
                    <div className="live-api-row">
                      <span>
                        {origin(focused)}, started {clock(focused.startedAt)}
                      </span>
                      <code>
                        {focused.method || 'POST'}{' '}
                        {focused.endpoint || '/v1/chat/completions'}
                      </code>
                      <span>{requestMeta(focused)}</span>
                    </div>
                  </div>
                  <div className="bench-actions">
                    {focused.chatId && (
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => onChat(focused.model, focused.chatId)}
                      >
                        Open chat
                      </Button>
                    )}
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setSelected(focused.id)}
                    >
                      Request details
                    </Button>
                  </div>
                </div>
                <RequestProgress trace={focused} layout="bench" />
                <div className="bench-payloads">
                  {detail.error && (
                    <ErrorBox
                      message={detail.error.message}
                      retry={detail.refresh}
                    />
                  )}
                  {detail.data && detail.data.id === focused.id && (
                    <RequestPayloads
                      key={focused.id}
                      detail={detail.data}
                      defaultTab="reply"
                      layout="bench"
                    />
                  )}
                  {!detail.data && !detail.error && (
                    <p className="helper">Loading request payloads…</p>
                  )}
                </div>
              </>
            ) : (
              <div className="bench-idle">
                <h2>Listening for requests</h2>
                <p>
                  Send a message in Chat or connect an app to the API. Its body
                  and reply stream here as it happens.
                </p>
                {latest && (
                  <Button
                    variant="outline"
                    onClick={() => setSelected(latest.id)}
                  >
                    Inspect last request
                  </Button>
                )}
              </div>
            )}
          </InstrumentPanel>
          <section className="request-history" aria-label="Requests">
            <div className="request-toolbar">
              <div className="request-summary">
                <h2>Requests</h2>
                {session ? (
                  <p>
                    {session.requestCount.toLocaleString('en-US')} this session,{' '}
                    <b aria-label="Session output tokens">
                      {session.outputTokens.toLocaleString('en-US')}
                    </b>{' '}
                    output tokens
                    {session.averageDecodeTps != null && (
                      <>
                        , avg <b>{rate(session.averageDecodeTps)}</b>
                      </>
                    )}
                    {session.averagePromptTps != null && (
                      <>
                        , avg prefill <b>{rate(session.averagePromptTps)}</b>
                      </>
                    )}
                    {session.errors > 0 &&
                      `, ${plural(session.errors, 'error')}`}
                    {session.missingOutputCounts > 0 &&
                      `, ${session.missingOutputCounts} with incomplete output counts`}
                    .{rows.length > 0 && ' A row opens its details in a sheet.'}
                  </p>
                ) : !sessions.data && !sessions.error ? (
                  <p>Loading sessions…</p>
                ) : null}
              </div>
              <div className="request-filters">
                <div className="request-filter">
                  <Search aria-hidden="true" />
                  <Input
                    aria-label="Filter requests"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="Filter by model, machine, API or ID"
                  />
                </div>
                <Choice
                  label="Request status filter"
                  value={filter}
                  onChange={setFilter}
                  options={[
                    { value: 'all', label: 'All requests' },
                    { value: 'active', label: 'In flight' },
                    { value: 'errors', label: 'Failed or rejected' },
                  ]}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  className="history-toggle"
                  aria-expanded={historyOpen}
                  onClick={() => setHistoryOpen(!historyOpen)}
                >
                  {historyOpen ? 'Hide' : 'Show'}
                  <ChevronDown aria-hidden="true" />
                </Button>
              </div>
            </div>
            {history.error && (
              <ErrorBox
                message={history.error.message}
                retry={history.refresh}
              />
            )}
            {historyOpen &&
              (rows.length ? (
                <div className="developer-group request-table-group">
                  <Table className="request-table">
                    <TableHeader>
                      <TableRow>
                        <TableHead>Time</TableHead>
                        <TableHead>Model and source</TableHead>
                        <TableHead>API and runtime</TableHead>
                        <TableHead>Status</TableHead>
                        <TableHead className="numeric">Input</TableHead>
                        <TableHead className="numeric">Output</TableHead>
                        <TableHead className="numeric">Duration</TableHead>
                        <TableHead className="numeric">Prompt tok/s</TableHead>
                        <TableHead className="numeric">First token</TableHead>
                        <TableHead className="numeric">
                          Generation tok/s
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {rows.map((t) => (
                        <TableRow
                          key={t.id}
                          className={
                            selected === t.id ? 'selected-row' : undefined
                          }
                          data-followed={t.id === focused?.id || undefined}
                        >
                          <TableCell className="request-time">
                            <button
                              type="button"
                              className="request-open"
                              aria-label={'Inspect request ' + t.id}
                              onClick={() => setSelected(t.id)}
                            >
                              {clock(t.startedAt)}
                            </button>
                          </TableCell>
                          <TableCell className="request-model">
                            <strong>{title(t.model)}</strong>
                            <span>{origin(t)}</span>
                          </TableCell>
                          <TableCell className="request-api">
                            <code>{t.endpoint || '—'}</code>
                            <span>
                              {t.engine
                                ? engineLabel(t.engine)
                                : 'Runtime not recorded'}
                              {t.httpStatus ? `, HTTP ${t.httpStatus}` : ''}
                            </span>
                          </TableCell>
                          <TableCell className="request-status">
                            <RequestState status={t.status} />
                          </TableCell>
                          <TableCell className="numeric request-input">
                            {requestTokens(t, 'input')}
                            <span className="request-unit"> in</span>
                          </TableCell>
                          <TableCell className="numeric request-output">
                            {requestTokens(t, 'output')}
                            <span className="request-unit"> out</span>
                          </TableCell>
                          <TableCell className="numeric request-duration">
                            <LiveElapsed trace={t} />
                          </TableCell>
                          <TableCell className="numeric request-prompt">
                            {promptSpeed(t)?.atLeast && '≥ '}
                            {figure(promptSpeed(t)?.value)}
                          </TableCell>
                          <TableCell className="numeric request-first">
                            {elapsed(t.ttftMs)}
                          </TableCell>
                          <TableCell className="numeric request-generation">
                            {figure(t.decodeTps)}
                            {t.decodeTps != null && (
                              <span className="request-unit"> tok/s</span>
                            )}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              ) : (
                <div className="developer-group request-empty">
                  <h3>
                    {filtering
                      ? 'No matching requests'
                      : 'No requests this session'}
                  </h3>
                  <p>
                    {filtering
                      ? 'No request in this session matches the filter.'
                      : 'Each request appears here as it arrives, with its status, tokens and timing.'}
                  </p>
                  {filtering && (
                    <Button
                      variant="outline"
                      onClick={() => {
                        setQuery('');
                        setFilter('all');
                      }}
                    >
                      Clear filter
                    </Button>
                  )}
                </div>
              ))}
            {historyOpen && !!chosenSession && history.nextBefore && (
              <Button
                variant="outline"
                size="sm"
                className="request-more"
                disabled={history.loadingMore}
                onClick={() => void history.loadMore()}
              >
                {history.loadingMore ? 'Loading…' : 'Load older requests'}
              </Button>
            )}
          </section>
        </div>
      </div>
      <Sheet
        open={!!selected}
        onOpenChange={(open) => {
          if (!open) setSelected(null);
        }}
      >
        <SheetContent className="request-sheet">
          <SheetHeader>
            <SheetTitle>Request details</SheetTitle>
            <SheetDescription className="request-sheet-id">
              {selected}
            </SheetDescription>
          </SheetHeader>
          {trace ? (
            <div className="sheet-body">
              <div className="detail-title">
                <div>
                  <h3>{title(trace.model)}</h3>
                  <p>
                    {origin(trace)}, started {clock(trace.startedAt)}
                  </p>
                </div>
                {trace.chatId && (
                  <Button
                    variant="secondary"
                    onClick={() => onChat(trace.model, trace.chatId)}
                  >
                    Open chat
                  </Button>
                )}
              </div>
              <div className="detail-api">
                <RequestState status={trace.status} />
                <span>
                  <strong>{trace.api || 'Model API'}</strong>,{' '}
                  {trace.engine
                    ? engineLabel(trace.engine)
                    : 'runtime not recorded'}{' '}
                  {trace.stream ? 'streaming' : 'JSON response'}
                </span>
              </div>
              <RequestProgress trace={trace} />
              <div className="detail-grid">
                <InstrumentRow
                  title="Input tokens"
                  value={requestTokens(trace, 'input')}
                />
                <InstrumentRow
                  title="Output tokens"
                  value={requestTokens(trace, 'output')}
                />
                <InstrumentRow
                  title="Time to first token"
                  value={elapsed(trace.ttftMs)}
                />
                <InstrumentRow
                  title="Total time"
                  value={<LiveElapsed trace={trace} />}
                />
                <InstrumentRow title="Queued" value={elapsed(trace.queuedMs)} />
                <InstrumentRow
                  title="Prompt processing"
                  value={promptRate(trace) ?? '—'}
                />
                <InstrumentRow
                  title="Generation"
                  value={
                    rate(trace.decodeTps) +
                    (trace.decodeTpsEstimated ? ', estimated' : '')
                  }
                />
                <InstrumentRow
                  title="Context used"
                  value={percent(contextUse(trace)?.percent)}
                />
                <InstrumentRow
                  title="Finish reason"
                  value={trace.finishReason || '—'}
                />
                <InstrumentRow
                  title="Cold start"
                  value={trace.cold ? 'Yes' : 'No'}
                />
              </div>
              {trace.error && <p className="request-error">{trace.error}</p>}
              {sheet.error && (
                <ErrorBox message={sheet.error.message} retry={sheet.refresh} />
              )}
              {sheet.data && (
                <RequestPayloads key={trace.id} detail={sheet.data} />
              )}
              {!sheet.data && !sheet.error && (
                <p className="helper">Loading request payloads…</p>
              )}
            </div>
          ) : (
            <div className="sheet-body">
              <p className="detail-missing">
                This request is no longer in the retained history.
              </p>
            </div>
          )}
        </SheetContent>
      </Sheet>
      <ConnectDialog state={state} open={apiOpen} setOpen={setApiOpen} />
    </div>
  );
}
