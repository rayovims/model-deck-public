'use client';
import { MemoryCancelled, useModelMemory } from './model-memory';
/* oxlint-disable next/no-img-element -- Inline owner attachments stay off image optimization services. */
import { useEffect, useEffectEvent, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import {
  ArrowUp,
  Check,
  ChevronRight,
  Copy,
  Globe,
  ImagePlus,
  ListPlus,
  MessagesSquare,
  Plus,
  RotateCcw,
  Search,
  SlidersHorizontal,
  Square,
  SquarePen,
  Trash2,
  X,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet';
import { ErrorBox, Meter, useRemote } from './deck-controls';
import { useIsMobile, useMediaQuery } from '@/hooks/use-mobile';
import {
  InstrumentPanel,
  InstrumentRow,
  InstrumentRule,
  RateFigure,
  StateMark,
  TuningScale,
  type ScaleMode,
  type StateForm,
} from './instruments';
import { memoryReading } from './machines';
import { ReasoningControls } from './model-settings';
import { modelDefaults, outputLimit } from '@/lib/model-settings';
import {
  LiveElapsed,
  PrefillMetrics,
  ProgressSummary,
  progressHelper,
  promptShare,
} from './request-progress';
import { LinkedText, ToolActivity } from './chat-tools';
import { Markdown } from './markdown';
import { prepareImage } from '@/lib/chat-media';
import { deckApi, elapsed, labelStatus, tokens } from '@/lib/deck-api';
import {
  contextUse,
  generationRate,
  outputTokens,
  percent,
  promptRate,
  promptSpeed,
} from '@/lib/live-metrics';
import {
  fleet,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
  type Fleet,
  type FleetMachine,
} from '@/lib/machines';
import type {
  Chat as ChatData,
  ChatSummary,
  DeckState,
  Model,
  RequestTrace,
  ChatImage,
} from '@/lib/deck-types';
import type { ConfirmAction } from './library';
import { useProductName } from './product-name';

type QueuedMessage = {
  id: number;
  model: string;
  content: string;
  images: ChatImage[];
};
type MessageQueue = { messages: QueuedMessage[]; held: boolean };
const emptyQueue: MessageQueue = { messages: [], held: false };
type WakeAttempt = { busy: boolean; error: string; sentFor?: number };
type Readout = {
  mode: ScaleMode;
  value: number | null;
  figure: ReactNode;
  caption: string;
  bar: { label: string; value: number | null } | null;
};
// The instrument column sits beside the thread from this width; below it the
// panel sits above the thread as it does on a phone.
const INSTRUMENT_QUERY = '(min-width: 1024px)';

function sameDay(a: Date, b: Date) {
  return a.toDateString() === b.toDateString();
}
function dayLabel(date: Date, now: Date) {
  return date.toLocaleDateString([], {
    month: 'short',
    day: 'numeric',
    ...(date.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
  });
}
function clockTime(date: Date) {
  return date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}
function messageTime(at: number) {
  const date = new Date(at * 1000),
    now = new Date();
  return sameDay(date, now)
    ? clockTime(date)
    : `${dayLabel(date, now)}, ${clockTime(date)}`;
}
function conversationDate(at: number) {
  const date = new Date(at * 1000),
    now = new Date();
  return sameDay(date, now) ? clockTime(date) : dayLabel(date, now);
}
function conversationDay(at: number) {
  const date = new Date(at * 1000),
    now = new Date();
  if (sameDay(date, now)) return 'Today';
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  return sameDay(date, yesterday) ? 'Yesterday' : 'Earlier';
}
function firstToken(ms: number) {
  if (ms < 1000) return (ms / 1000).toFixed(2) + ' s';
  return ms < 60000 ? (ms / 1000).toFixed(1) + ' s' : elapsed(ms);
}
function imageCount(count: number) {
  return count === 1 ? 'one image' : count + ' images';
}
function gib(value: number) {
  return Math.round(value).toLocaleString('en-US');
}
function listed(
  machines: FleetMachine[],
  read: (machine: FleetMachine) => number | undefined,
  format: (value: number) => string,
) {
  const values = machines
    .map(read)
    .filter((value): value is number => value != null && isFinite(value));
  return values.length ? values.map(format).join(', ') : null;
}
function effortWords(effort: string, thinking: string) {
  const words = [
    effort === 'default'
      ? ''
      : effort === 'xhigh'
        ? 'Extra high'
        : effort[0].toUpperCase() + effort.slice(1),
    thinking === 'default'
      ? ''
      : thinking === 'on'
        ? 'Thinking on'
        : 'Thinking off',
  ].filter(Boolean);
  return words.length ? words.join(', ') : null;
}
function shortened(text: string, limit: number) {
  const single = text.trim().replace(/\s+/g, ' ');
  return single.length > limit ? single.slice(0, limit - 1) + '…' : single;
}
function transcript(chat: ChatData, name: string) {
  return chat.messages
    .filter((m) => m.content)
    .map((m) => (m.role === 'user' ? 'You' : name) + ':\n' + m.content)
    .join('\n\n');
}

function CopyMessage({ value }: { value: string }) {
  const [copied, setCopied] = useState(false),
    [failed, setFailed] = useState(false);
  return (
    <>
      <Button
        variant="ghost"
        size="icon"
        className="message-copy"
        aria-label="Copy message"
        title={copied ? 'Copied' : 'Copy message'}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            setFailed(false);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          } catch {
            setFailed(true);
          }
        }}
      >
        {copied ? <Check /> : <Copy />}
      </Button>
      {failed && (
        <span className="message-copy-failed">Select the text to copy it</span>
      )}
    </>
  );
}

function CopyConversation({ value }: { value: string }) {
  const [copied, setCopied] = useState(false),
    [failed, setFailed] = useState(false);
  return (
    <Button
      variant="ghost"
      size="icon"
      className="chat-toolbar-action chat-toolbar-copy"
      aria-label="Copy conversation"
      title={
        copied
          ? 'Copied'
          : failed
            ? 'Select the text to copy it'
            : 'Copy conversation'
      }
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setFailed(false);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } catch {
          setFailed(true);
        }
      }}
    >
      {copied ? <Check /> : <Copy />}
    </Button>
  );
}

function ReplyStats({ trace }: { trace: RequestTrace }) {
  const count = trace.totalCompletionTokens || trace.completionTokens;
  return (
    <span className="message-stats">
      {trace.decodeTps != null && (
        <RateFigure
          value={trace.decodeTps}
          unit="tok/s"
          estimated={!!trace.decodeTpsEstimated}
          size="row"
        />
      )}
      {count != null && <span>{tokens(count)} tokens</span>}
      {trace.ttftMs != null && (
        <span>first token {firstToken(trace.ttftMs)}</span>
      )}
    </span>
  );
}

function MachineAway({
  machine,
  attempt,
  onWake,
}: {
  machine: FleetMachine;
  attempt?: WakeAttempt;
  onWake: () => void;
}) {
  const appName = useProductName();
  const power = machine.telemetry?.power;
  const sent = attempt?.sentFor != null && attempt.sentFor === power?.since;
  const waking =
    power?.state === 'waking' || (sent && power?.state === 'asleep');
  const asleep = power?.state === 'asleep' && !waking;
  return (
    <div className="chat-machine-away">
      <StateMark
        form={
          waking || power?.state === 'sleeping' ? 'changing' : 'unavailable'
        }
      />
      <p>
        {asleep
          ? `${machine.label} is asleep. Wake it to use its models.`
          : waking
            ? `Waking ${machine.label}. It answers within about a minute.`
            : power?.state === 'sleeping'
              ? `${machine.label} is going to sleep.`
              : `${appName} cannot reach ${machine.label}. Check that it is awake and on the network.`}
      </p>
      {asleep && power?.control && (
        <Button
          variant="secondary"
          size="sm"
          disabled={attempt?.busy}
          onClick={onWake}
        >
          Wake up
        </Button>
      )}
      {asleep && power?.note && (
        <p className="chat-machine-note">{power.note}</p>
      )}
      {attempt?.error && (
        <p className="chat-machine-error" role="alert">
          {attempt.error}
        </p>
      )}
    </div>
  );
}

function waitingReadout(caption: string, bar: string | null): Readout {
  return {
    mode: 'off',
    value: null,
    figure: <RateFigure value={null} size="panel" />,
    caption,
    bar: bar ? { label: bar, value: null } : null,
  };
}

function ChatInstrument({
  state,
  known,
  model,
  trace,
  restingReply,
  context,
  refresh,
  layout,
}: {
  state: DeckState;
  known: Fleet;
  model: Model;
  trace?: RequestTrace;
  restingReply?: RequestTrace;
  context: ReturnType<typeof contextUse>;
  refresh: () => void;
  layout: 'panel' | 'aside';
}) {
  const [wake, setWake] = useState<Record<string, WakeAttempt>>({});
  const mobile = useIsMobile();
  const hosts = modelMachineIds(model, known).flatMap((id) =>
    known.machines.filter((m) => m.id === id),
  );
  const online = hosts.filter((m) => m.online);
  const status = trace?.status;
  const live =
    trace && status === 'generating'
      ? generationRate([trace], state.runtime ?? [])
      : null;
  const share = trace && status === 'processing' ? promptShare(trace) : null;
  const readout: Readout = live
    ? {
        mode: 'live',
        value: live.value,
        figure: <RateFigure value={live.value} size="panel" />,
        caption: live.estimated
          ? 'tokens per second, estimated'
          : 'tokens per second',
        bar: null,
      }
    : status === 'processing'
      ? share != null
        ? {
            mode: 'off',
            value: null,
            figure: <span className="chat-figure">{Math.round(share)}%</span>,
            caption: 'Processing prompt',
            bar: { label: 'Prompt processing progress', value: share },
          }
        : waitingReadout('Processing prompt', 'Prompt processing')
      : status === 'loading'
        ? waitingReadout('Loading model', 'Model loading')
        : status === 'queued'
          ? waitingReadout('Waiting for a sequence', 'Waiting for a sequence')
          : status === 'tools'
            ? waitingReadout('Using the web', null)
            : restingReply?.decodeTps != null
              ? {
                  mode: 'rest',
                  value: restingReply.decodeTps,
                  figure: (
                    <RateFigure value={restingReply.decodeTps} size="panel" />
                  ),
                  caption: 'last reply, tok/s',
                  bar: null,
                }
              : waitingReadout('tokens per second', null);
  const helper = trace && readout.bar ? progressHelper(trace) : null;
  const rateTrace = trace ?? restingReply;
  const prefill = promptSpeed(rateTrace);
  const several = hosts.length > 1;
  const gpu = listed(
    online,
    (m) => m.telemetry?.gpuUtilization,
    (v) => `${Math.round(v)}%`,
  );
  const power = listed(
    online,
    (m) => m.telemetry?.powerWatts,
    (v) => `${Math.round(v)} W`,
  );
  const temperature = listed(
    online,
    (m) => m.telemetry?.temperature,
    (v) => `${Math.round(v)} °C`,
  );
  async function wakeMachine(machine: FleetMachine) {
    const since = machine.telemetry?.power?.since;
    setWake((previous) => ({
      ...previous,
      [machine.id]: { busy: true, error: '' },
    }));
    try {
      await deckApi('machines/' + machine.id + '/wake', 'POST', {});
      setWake((previous) => ({
        ...previous,
        [machine.id]: { busy: false, error: '', sentFor: since },
      }));
      refresh();
    } catch (e) {
      setWake((previous) => ({
        ...previous,
        [machine.id]: { busy: false, error: (e as Error).message },
      }));
    }
  }
  const machineRows = hosts.map((machine) => {
    if (!machine.online)
      return (
        <MachineAway
          key={machine.id}
          machine={machine}
          attempt={wake[machine.id]}
          onWake={() => void wakeMachine(machine)}
        />
      );
    const reading = memoryReading(machine);
    const title = reading?.gpu ? 'GPU memory' : 'Memory';
    return (
      <InstrumentRow
        key={machine.id}
        title={several ? `${title}, ${machine.label}` : title}
        value={
          reading
            ? `${gib(reading.total - reading.free)} of ${gib(reading.total)} GiB${layout === 'panel' ? ' in use' : ''}`
            : '—'
        }
      />
    );
  });
  if (layout === 'aside') {
    const outputCount = rateTrace ? outputTokens(rateTrace) : null;
    return (
      <>
        <InstrumentPanel
          className="chat-instrument chat-instrument-aside"
          aria-label={'Instruments for ' + modelMachine(model, known)}
        >
          <div className="chat-readout">
            {readout.figure}
            <span className="chat-readout-caption">{readout.caption}</span>
          </div>
          <TuningScale value={readout.value} mode={readout.mode} size="panel" />
          {readout.bar && (
            <div className="chat-instrument-bar">
              <Meter label={readout.bar.label} value={readout.bar.value} />
            </div>
          )}
          {trace && share != null && <PrefillMetrics trace={trace} />}
          {helper && <p className="chat-instrument-helper">{helper}</p>}
          <InstrumentRule />
          <div className="chat-reply-rows">
            <InstrumentRow
              title="Output"
              value={
                outputCount != null
                  ? `${tokens(outputCount)} ${rateTrace?.completionTokens == null ? 'chunks' : 'tokens'}`
                  : '—'
              }
            />
            <InstrumentRow
              title="Prompt"
              value={
                rateTrace?.promptTokens != null
                  ? `${tokens(rateTrace.promptTokens)} tokens` +
                    (prefill ? ` at ${promptRate(rateTrace)}` : '')
                  : '—'
              }
            />
            <InstrumentRow
              title="First token"
              value={
                rateTrace?.ttftMs != null ? firstToken(rateTrace.ttftMs) : '—'
              }
            />
            <InstrumentRow
              title="Context used"
              value={
                context ? (
                  <>
                    {percent(context.percent)}
                    <span className="chat-context-total">
                      {' '}
                      of {tokens(context.total)}
                    </span>
                  </>
                ) : (
                  `${tokens(model.context)} context`
                )
              }
            />
            <InstrumentRow
              title="Elapsed"
              value={rateTrace ? <LiveElapsed trace={rateTrace} /> : '—'}
            />
          </div>
        </InstrumentPanel>
        <section
          className="chat-aside-group"
          aria-label={'Readings for ' + modelMachine(model, known)}
        >
          <h2>{modelMachine(model, known)}</h2>
          <div className="chat-aside-rows">
            {machineRows}
            {gpu && <InstrumentRow title="GPU" value={gpu} />}
            {power && <InstrumentRow title="Power" value={power} />}
            {temperature && (
              <InstrumentRow title="Temperature" value={temperature} />
            )}
          </div>
        </section>
      </>
    );
  }
  return (
    <InstrumentPanel
      className="chat-instrument"
      aria-label={'Instruments for ' + modelMachine(model, known)}
    >
      {mobile ? (
        <div className="chat-compact-readout">
          <div className="chat-compact-rates">
            <span>
              {trace ? 'Output' : restingReply ? 'Last reply' : 'Output'}
              <RateFigure
                value={live?.value ?? (!trace ? restingReply?.decodeTps : null)}
                estimated={
                  live?.estimated ??
                  (!trace && !!restingReply?.decodeTpsEstimated)
                }
                unit="tok/s"
                size="row"
              />
            </span>
            <span>
              Prompt
              <RateFigure
                value={prefill?.value}
                atLeast={prefill?.atLeast}
                unit="tok/s"
                size="row"
              />
            </span>
          </div>
          {trace && trace.status !== 'generating' && (
            <ProgressSummary trace={trace} />
          )}
        </div>
      ) : (
        <div className="chat-instrument-figure">
          <TuningScale value={readout.value} mode={readout.mode} size="panel" />
          <div className="chat-readout">
            {readout.figure}
            <span className="chat-readout-caption">{readout.caption}</span>
          </div>
        </div>
      )}
      {readout.bar && (!mobile || readout.bar.value != null) && (
        <div className="chat-instrument-bar">
          <Meter label={readout.bar.label} value={readout.bar.value} />
        </div>
      )}
      <div className="chat-instrument-detail">
        {trace && share != null && <PrefillMetrics trace={trace} />}
        {helper && <p className="chat-instrument-helper">{helper}</p>}
        <InstrumentRule />
        {hosts.length > 0 && (
          <div className="chat-instrument-machines">{machineRows}</div>
        )}
        <div className="chat-instrument-foot">
          {(gpu || power || temperature) && (
            <p className="chat-readings">
              {gpu && (
                <span>
                  GPU <b>{gpu}</b>
                </span>
              )}
              {power && (
                <span>
                  Power <b>{power}</b>
                </span>
              )}
              {temperature && (
                <span>
                  {mobile ? 'Temp' : 'Temperature'} <b>{temperature}</b>
                </span>
              )}
            </p>
          )}
          <p className="chat-model-context">
            {context ? (
              <>
                <b>{percent(context.percent)}</b> of {tokens(context.total)}{' '}
                context used
              </>
            ) : (
              tokens(model.context) + ' context'
            )}
          </p>
        </div>
      </div>
    </InstrumentPanel>
  );
}

export function ChatPanel({
  state,
  traces,
  chatId,
  setChatId,
  selectedModel,
  setSelectedModel,
  confirm,
  refresh,
  onMachine,
  shown,
}: {
  state: DeckState;
  traces: RequestTrace[];
  chatId: string | null;
  setChatId: (id: string | null) => void;
  selectedModel: string;
  setSelectedModel: (id: string) => void;
  confirm: (action: ConfirmAction) => void;
  refresh: () => void;
  onMachine?: (id: string) => void;
  shown: boolean;
}) {
  const appName = useProductName();
  const phone = useIsMobile();
  const instrumentsAside = useMediaQuery(INSTRUMENT_QUERY) === true && !phone;
  const history = useRemote<{ chats: ChatSummary[] }>('chats', 4000);
  // The open conversation is read quickly only while a reply runs or a message
  // is on its way; otherwise slowly, and not at all while Chat is hidden.
  const [replying, setReplying] = useState(false);
  const thread = useRemote<ChatData>(
    chatId ? 'chats/' + chatId : null,
    replying ? 700 : shown ? 5000 : 0,
  );
  const chat = thread.data?.id === chatId ? thread.data : null;
  const [prompt, setPrompt] = useState(''),
    [busy, setBusy] = useState(false),
    [settings, setSettings] = useState(false),
    [historyOpen, setHistoryOpen] = useState(false),
    [historyQuery, setHistoryQuery] = useState(''),
    [away, setAway] = useState(false),
    [system, setSystem] = useState(''),
    [temperature, setTemperature] = useState('0.7'),
    [maxTokens, setMaxTokens] = useState('4096'),
    [topP, setTopP] = useState('1'),
    [seed, setSeed] = useState(''),
    [effort, setEffort] = useState('default'),
    [thinking, setThinking] = useState('default'),
    [web, setWeb] = useState(false),
    [images, setImages] = useState<ChatImage[]>([]),
    [preparingImages, setPreparingImages] = useState(false),
    [error, setError] = useState(''),
    [settingsError, setSettingsError] = useState('');
  // Messages written while a reply is still running, kept per conversation so
  // switching conversations never loses one.
  const [queues, setQueues] = useState<Record<string, MessageQueue>>({});
  const queue = (chatId && queues[chatId]) || emptyQueue;
  const queuedSequence = useRef(0);
  const imageInput = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null),
    nearBottom = useRef(true);
  // Set when a send or save created a conversation and then failed: opening
  // that conversation keeps the composer, settings and error as they were.
  const keepDraft = useRef<string | null>(null);
  const selection = useRef({ chatId, selectedModel });
  if (
    selection.current.chatId !== chatId ||
    selection.current.selectedModel !== selectedModel
  )
    selection.current = { chatId, selectedModel };
  const active = !!chat?.activeRequest;
  const replyingNow =
    active || busy || (queue.messages.length > 0 && !queue.held);
  useEffect(() => setReplying(replyingNow), [replyingNow]);
  const trace = traces.find((t) => t.id === chat?.activeRequest);
  const latestTrace = chat
    ? traces.find(
        (t) => t.chatId === chat.id || t.id === chat.messages.at(-1)?.requestId,
      )
    : undefined;
  const use = contextUse(trace || latestTrace);
  let lastReply: RequestTrace | undefined;
  if (chat && !active)
    for (const m of [...chat.messages].reverse()) {
      const reply =
        m.role === 'assistant'
          ? traces.find((t) => t.id === m.requestId)
          : undefined;
      if (reply?.status === 'completed' && reply.decodeTps != null) {
        lastReply = reply;
        break;
      }
    }
  useEffect(() => {
    if (chat?.model) setSelectedModel(chat.model);
  }, [chat?.id, chat?.model, setSelectedModel]);
  const known = fleet(state);
  const model = state.models.find((m) => m.id === selectedModel);
  const defaults = modelDefaults(model);
  const settingsKey = JSON.stringify({
    system: chat?.parameters?.system || '',
    ...(chat?.model === selectedModel ? chat.parameters : defaults),
  });
  useEffect(() => {
    if (chatId && keepDraft.current === chatId) return;
    const params = JSON.parse(settingsKey) as ChatData['parameters'];
    setSystem(params.system);
    setWeb(!!params.web);
    setTemperature(String(params.temperature ?? 0.7));
    setMaxTokens(String(params.max_tokens ?? 4096));
    setTopP(String(params.top_p ?? 1));
    setSeed(String(params.seed ?? ''));
    setEffort(params.reasoning_effort || 'default');
    setThinking(
      params.thinking === undefined
        ? 'default'
        : params.thinking
          ? 'on'
          : 'off',
    );
  }, [settingsKey, chatId, selectedModel]);
  function generationSettings() {
    if (!temperature.trim() || !maxTokens.trim() || !topP.trim())
      throw new Error('Enter temperature, top P, and maximum output.');
    return {
      temperature: Number(temperature),
      max_tokens: Number(maxTokens),
      top_p: Number(topP),
      seed: seed.trim() ? Number(seed) : null,
      reasoning_effort: effort === 'default' ? null : effort,
      thinking: thinking === 'default' ? null : thinking === 'on',
      web,
    };
  }
  // Every poll returns a new message array; follow only real growth.
  const lastMessage = chat?.messages.at(-1);
  // The running reply's footer changes with its trace status while the reply
  // itself stays empty.
  const lastTraceStatus = chat?.activeRequest
    ? (traces.find((t) => t.id === lastMessage?.requestId)?.status ?? '')
    : '';
  const growth = [
    chat?.messages.length ?? 0,
    lastMessage?.content.length ?? 0,
    lastMessage?.reasoning?.length ?? 0,
    lastMessage?.toolEvents?.length ?? 0,
    lastMessage?.status ?? '',
    lastTraceStatus,
  ].join(':');
  useEffect(() => {
    if (list.current && nearBottom.current)
      list.current.scrollTop = list.current.scrollHeight;
  }, [growth, chatId]);
  useEffect(() => {
    nearBottom.current = true;
    setAway(false);
    // A queue left behind holds, so it never sends by surprise when the owner
    // comes back to its conversation.
    setQueues((previous) =>
      Object.fromEntries(
        Object.entries(previous).map(([id, q]) => [
          id,
          id === chatId ? q : { ...q, held: true },
        ]),
      ),
    );
    if (chatId && keepDraft.current === chatId) {
      keepDraft.current = null;
      return;
    }
    setError('');
    setImages([]);
  }, [chatId]);
  const sentImages =
    chat?.messages.reduce((count, m) => count + (m.images?.length || 0), 0) ??
    0;
  const queuedImages = queue.messages.reduce(
    (count, m) => count + m.images.length,
    0,
  );
  // Each request resends every image in the conversation. Only vLLM limits the
  // images in one request; llama.cpp and MLX take four per message.
  function imageLimitError(modelId: string, carried: number, adding: number) {
    const imageModel = state.models.find((m) => m.id === modelId);
    const limit = imageModel?.capabilities?.maxImages;
    if (imageModel?.engine !== 'vllm' || limit == null) return '';
    if (!adding || carried + adding <= limit) return '';
    return carried
      ? `This conversation already has ${imageCount(carried)}, and this model reads up to ${imageCount(limit)} in one conversation. Start a new conversation to send more.`
      : `This model reads up to ${imageCount(limit)} in one conversation. Send fewer images.`;
  }
  async function attach(files: File[]) {
    if (!files.length) return;
    if (files.length + images.length > 4) {
      setError('Attach up to four images to one message.');
      return;
    }
    const tooMany = imageLimitError(
      selectedModel,
      sentImages + queuedImages,
      images.length + files.length,
    );
    if (tooMany) {
      setError(tooMany);
      return;
    }
    const operation = selection.current;
    setPreparingImages(true);
    setError('');
    try {
      const prepared = await Promise.all(files.map(prepareImage));
      if (selection.current === operation)
        setImages((previous) => [...previous, ...prepared].slice(0, 4));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPreparingImages(false);
    }
  }
  const memory = useModelMemory(known);
  function updateQueue(
    id: string,
    update: (queue: MessageQueue) => MessageQueue,
  ) {
    setQueues((previous) => {
      const { [id]: current = emptyQueue, ...others } = previous;
      const next = update(current);
      return next.messages.length ? { ...others, [id]: next } : others;
    });
  }
  async function send(retry = false, queued?: QueuedMessage) {
    const content = retry
      ? [...(chat?.messages || [])].reverse().find((m) => m.role === 'user')
          ?.content || ''
      : queued
        ? queued.content
        : prompt;
    const attached = queued ? queued.images : images;
    const model = queued ? queued.model : selectedModel;
    if (
      (!content.trim() && !attached.length && !retry) ||
      !state.models.some((m) => m.id === model) ||
      busy ||
      (preparingImages && !queued) ||
      active ||
      (chatId && !chat) ||
      thread.error
    )
      return false;
    const tooMany = retry
      ? ''
      : imageLimitError(model, sentImages, attached.length);
    if (tooMany) {
      setError(tooMany);
      return false;
    }
    const operation = selection.current;
    setBusy(true);
    setError('');
    let created: ChatData | null = null;
    try {
      // A queued message keeps the model and settings of the conversation it
      // was written for, even if a load elsewhere moved the selection since.
      const parameters =
        queued && chat && model !== selectedModel
          ? chat.parameters
          : { system, ...generationSettings() };
      let id = chatId;
      if (!id) {
        created = await deckApi<ChatData>('chats', 'POST', {
          model: selectedModel,
        });
        id = created.id;
      }
      const updated = await memory.run<ChatData>('chats/' + id + '/messages', {
        content,
        model,
        ...parameters,
        retry,
        ...(!retry && attached.length ? { images: attached } : {}),
      });
      // A new message resumes a held queue once its reply completes, unless
      // the owner has left the conversation meanwhile.
      if (!queued)
        updateQueue(id, (q) => ({
          ...q,
          held: selection.current.chatId !== id,
        }));
      if (selection.current === operation) {
        setChatId(id);
        thread.setData(updated, 'chats/' + id);
        thread.refresh();
        if (!retry && !queued) {
          setPrompt('');
          setImages([]);
        }
        nearBottom.current = true;
      }
      history.refresh();
      refresh();
      return true;
    } catch (e) {
      if (selection.current === operation) {
        if (created) {
          keepDraft.current = created.id;
          setChatId(created.id);
          thread.setData(created, 'chats/' + created.id);
        }
        if (!(e instanceof MemoryCancelled)) setError((e as Error).message);
      }
      if (created) history.refresh();
      return false;
    } finally {
      setBusy(false);
    }
  }
  function queueMessage() {
    if (
      !chat ||
      !active ||
      preparingImages ||
      (!prompt.trim() && !images.length) ||
      (!!images.length &&
        !state.models.find((m) => m.id === selectedModel)?.capabilities?.vision)
    )
      return;
    const tooMany = imageLimitError(
      chat.model,
      sentImages + queuedImages,
      images.length,
    );
    if (tooMany) {
      setError(tooMany);
      return;
    }
    const message = {
      id: ++queuedSequence.current,
      model: chat.model,
      content: prompt,
      images,
    };
    updateQueue(chat.id, (q) => ({ ...q, messages: [...q.messages, message] }));
    setPrompt('');
    setImages([]);
    setError('');
  }
  function removeQueued(message: QueuedMessage) {
    if (chatId)
      updateQueue(chatId, (q) => ({
        ...q,
        messages: q.messages.filter((m) => m.id !== message.id),
      }));
  }
  async function sendQueued(message: QueuedMessage) {
    if (!chatId) return;
    const id = chatId;
    if (await send(false, message))
      updateQueue(id, (q) => ({
        held: selection.current.chatId !== id,
        messages: q.messages.filter((m) => m.id !== message.id),
      }));
    else updateQueue(id, (q) => ({ ...q, held: true }));
  }
  const lastStatus = chat?.messages.at(-1)?.status;
  // The queue moves only after a completed reply. A stopped or failed reply
  // holds it until the owner sends a queued message or a new one.
  const drainQueue = useEffectEvent(() => {
    if (
      !chat ||
      active ||
      busy ||
      thread.error ||
      queue.held ||
      !queue.messages.length
    )
      return;
    if (lastStatus === 'completed') void sendQueued(queue.messages[0]);
    else updateQueue(chat.id, (q) => ({ ...q, held: true }));
  });
  useEffect(() => {
    drainQueue();
  }, [chat, active, busy, thread.error, lastStatus, queue]);
  async function stop() {
    if (!chatId) return;
    setBusy(true);
    try {
      thread.setData(
        await deckApi<ChatData>('chats/' + chatId + '/stop', 'POST', {}),
      );
      refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function saveSettings() {
    const operation = selection.current;
    setBusy(true);
    setSettingsError('');
    let created: ChatData | null = null;
    try {
      const parameters = {
        model: selectedModel,
        system,
        ...generationSettings(),
      };
      let id = chatId;
      if (!id) {
        created = await deckApi<ChatData>('chats', 'POST', {
          model: selectedModel,
        });
        id = created.id;
      }
      const updated = await deckApi<ChatData>(
        'chats/' + id + '/settings',
        'PUT',
        parameters,
      );
      if (selection.current === operation) {
        setChatId(id);
        thread.setData(updated, 'chats/' + id);
        thread.refresh();
        setSettings(false);
      }
      history.refresh();
    } catch (e) {
      if (selection.current === operation && created) {
        keepDraft.current = created.id;
        setChatId(created.id);
        thread.setData(created, 'chats/' + created.id);
      }
      if (created) history.refresh();
      setSettingsError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function newConversation() {
    setChatId(null);
    setPrompt('');
    setImages([]);
    setError('');
    setHistoryOpen(false);
    nearBottom.current = true;
  }
  function deleteConversation(target: ChatData) {
    setSettings(false);
    confirm({
      title: 'Delete this conversation?',
      description: `This removes its saved messages from ${appName} and stops any reply still running.`,
      label: 'Delete conversation',
      action: async () => {
        await deckApi('chats/' + target.id, 'DELETE');
        updateQueue(target.id, () => emptyQueue);
        newConversation();
        history.refresh();
        refresh();
      },
    });
  }
  function openSettings() {
    setSettingsError('');
    setSettings(true);
  }
  const modelIds = model ? modelMachineIds(model, known) : [];
  const hosts = modelIds.flatMap((id) =>
    known.machines.filter((m) => m.id === id),
  );
  const unreachable = hosts.filter((m) => !m.online);
  const loadingModel =
    !!model &&
    (model.status === 'loading' || state.loading?.model === model.id);
  const ready = !!model && state.running.includes(model.id);
  const titleForm: StateForm = unreachable.length
    ? 'unavailable'
    : loadingModel
      ? 'changing'
      : ready
        ? 'live'
        : 'idle';
  const titleNote = unreachable.length
    ? (unreachable.length < hosts.length
        ? unreachable.map((m) => m.label).join(' and ') + ' '
        : '') +
      (unreachable.every((m) => m.telemetry?.power?.state === 'asleep')
        ? 'asleep'
        : 'offline')
    : loadingModel
      ? 'loading'
      : ready
        ? ''
        : 'not loaded';
  // The guard that stores conversations and makes web calls runs on the head.
  const guardMachine = machineLabel('head', known);
  const drafted = !!prompt.trim() || images.length > 0;
  const modelOptions = state.models
    .filter((m) => !m.capabilities?.speech)
    .map((m) => ({
      value: m.id,
      label:
        modelTitle(m, known) +
        (m.capabilities?.vision ? ', reads images' : '') +
        (m.capabilities?.tools ? ', uses web tools' : ''),
      title: modelTitle(m, known),
      group: modelMachine(m, known),
    }));
  const modelGroups = [...new Set(modelOptions.map((o) => o.group))];
  const liveNote = preparingImages
    ? 'Preparing images…'
    : web
      ? state.hasBraveKey
        ? `Web is on. Search queries and page requests leave ${guardMachine}.`
        : 'Web pages are on. Add a Brave key in Settings for search.'
      : '';
  const conversationTitle =
    chat && chat.messages.length ? chat.title : chatId ? '' : '';
  const conversations = (history.data?.chats || []).filter((c) =>
    c.title.toLowerCase().includes(historyQuery.trim().toLowerCase()),
  );
  const conversationFilter = (
    <div className="chat-history-filter">
      <Search aria-hidden="true" />
      <Input
        aria-label="Filter conversations"
        placeholder="Filter conversations"
        value={historyQuery}
        onChange={(e) => setHistoryQuery(e.target.value)}
        autoComplete="off"
      />
    </div>
  );
  const conversationList = (
    <div className="chat-history-list">
      {history.error && (
        <ErrorBox message={history.error.message} retry={history.refresh} />
      )}
      {conversations.map((c, index) => {
        const chatModel = state.models.find((m) => m.id === c.model);
        const day = conversationDay(c.updatedAt);
        const newDay =
          index === 0 ||
          conversationDay(conversations[index - 1].updatedAt) !== day;
        return (
          <div key={c.id} className="chat-history-entry">
            {newDay && <h2 className="chat-history-day">{day}</h2>}
            <button
              type="button"
              className={chatId === c.id ? 'selected' : undefined}
              aria-current={chatId === c.id || undefined}
              onClick={() => {
                if (chatId !== c.id) {
                  setChatId(c.id);
                  setPrompt('');
                }
                setHistoryOpen(false);
              }}
              disabled={busy}
            >
              <span className="chat-history-name">
                {c.activeRequest && (
                  <span className="live-pulse">
                    <StateMark form="live" label="Reply running" />
                  </span>
                )}
                <span>{c.title}</span>
              </span>
              <span className="chat-history-meta">
                {chatModel && <span>{modelMachine(chatModel, known)}</span>}
                <time>{conversationDate(c.updatedAt)}</time>
              </span>
            </button>
          </div>
        );
      })}
      {!conversations.length && (
        <p className="chat-history-empty">
          {history.loading && !history.data
            ? 'Loading conversations'
            : history.data?.chats.length
              ? 'No conversation matches this filter.'
              : `No conversations yet. Each one is saved on ${guardMachine} when you send its first message.`}
        </p>
      )}
    </div>
  );
  const settingsRows = (
    <section className="chat-aside-group" aria-label="Conversation settings">
      <div className="chat-aside-group-head">
        <h2>Conversation settings</h2>
        <Button
          variant="link"
          size="sm"
          aria-label="Chat settings"
          onClick={openSettings}
        >
          Edit
        </Button>
      </div>
      <div className="chat-aside-rows">
        <InstrumentRow title="Temperature" value={temperature || '—'} />
        <InstrumentRow title="Top P" value={topP || '—'} />
        <InstrumentRow
          title="Maximum output"
          value={
            maxTokens.trim()
              ? `${Number(maxTokens).toLocaleString('en-US')} tokens`
              : '—'
          }
        />
        <InstrumentRow
          title="Reasoning"
          value={
            effortWords(effort, thinking) ?? (
              <span className="muted">Model default</span>
            )
          }
        />
        <InstrumentRow title="Web" value={web ? 'On' : 'Off'} />
        <InstrumentRow
          title="System prompt"
          value={
            system.trim() ? (
              shortened(system, 48)
            ) : (
              <span className="muted">None</span>
            )
          }
        />
      </div>
    </section>
  );
  return (
    <div className="chat-workspace">
      {memory.dialog}
      <aside className="chat-history" aria-label="Conversations">
        <Button
          variant="secondary"
          className="chat-new"
          onClick={newConversation}
          disabled={busy}
        >
          <Plus />
          New conversation
        </Button>
        {conversationFilter}
        {conversationList}
      </aside>
      <div className="chat-main" data-away={away || undefined}>
        <header className="chat-toolbar">
          <div className="chat-title">
            <h1>
              {modelOptions.length ? (
                <Select
                  value={selectedModel}
                  onValueChange={(value) => {
                    if (value !== null) setSelectedModel(String(value));
                  }}
                  disabled={active || busy}
                  items={modelOptions}
                >
                  <SelectTrigger
                    aria-label="Chat model"
                    className="chat-model-picker"
                  >
                    <SelectValue>
                      {(value: string) =>
                        modelOptions.find((o) => o.value === value)?.title ||
                        'Choose a model'
                      }
                    </SelectValue>
                  </SelectTrigger>
                  <SelectContent
                    className="chat-model-options"
                    align="start"
                    alignItemWithTrigger={false}
                  >
                    {modelGroups.map((group) => (
                      <SelectGroup key={group}>
                        <SelectLabel>{group}</SelectLabel>
                        {modelOptions
                          .filter((o) => o.group === group)
                          .map((o) => (
                            <SelectItem value={o.value} key={o.value}>
                              {o.label}
                            </SelectItem>
                          ))}
                      </SelectGroup>
                    ))}
                  </SelectContent>
                </Select>
              ) : (
                'Chat'
              )}
            </h1>
            {model && (
              <p className="chat-title-machine">
                <StateMark
                  form={titleForm}
                  label={titleNote ? undefined : 'Ready'}
                />
                {onMachine && modelIds.length ? (
                  <button type="button" onClick={() => onMachine(modelIds[0])}>
                    {modelMachine(model, known)}
                  </button>
                ) : (
                  <span>{modelMachine(model, known)}</span>
                )}
                {titleNote && (
                  <span className="chat-title-note">{titleNote}</span>
                )}
                {conversationTitle && (
                  <span className="chat-title-conversation">
                    {conversationTitle}
                  </span>
                )}
              </p>
            )}
          </div>
          <div className="chat-toolbar-lead">
            <Button
              variant="outline"
              aria-label="Conversations"
              onClick={() => setHistoryOpen(true)}
            >
              <MessagesSquare />
              <span className="chat-action-label">Conversations</span>
            </Button>
            <Button
              variant="outline"
              aria-label="New conversation"
              onClick={newConversation}
              disabled={busy}
            >
              <SquarePen />
              <span className="chat-action-label">New conversation</span>
            </Button>
          </div>
          <div className="chat-toolbar-trail">
            {chat && chat.messages.length > 0 && (
              <CopyConversation
                value={transcript(
                  chat,
                  model ? modelTitle(model, known) : 'Model',
                )}
              />
            )}
            {chat && (
              <Button
                variant="ghost"
                size="icon"
                className="chat-toolbar-action chat-toolbar-delete"
                aria-label="Delete conversation"
                title="Delete conversation"
                onClick={() => deleteConversation(chat)}
              >
                <Trash2 />
              </Button>
            )}
            {!instrumentsAside && (
              <Button
                variant="ghost"
                size="icon"
                className="chat-toolbar-action"
                aria-label="Chat settings"
                title="Chat settings"
                onClick={openSettings}
              >
                <SlidersHorizontal />
              </Button>
            )}
          </div>
        </header>
        {model && !instrumentsAside && (
          <ChatInstrument
            state={state}
            known={known}
            model={model}
            trace={trace}
            restingReply={
              lastReply?.model === selectedModel ? lastReply : undefined
            }
            context={use}
            refresh={refresh}
            layout="panel"
          />
        )}
        <div
          className="messages"
          ref={list}
          onScroll={() => {
            const el = list.current;
            if (!el) return;
            const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
            nearBottom.current = distance < 140;
            setAway((was) => (was ? distance > 32 : distance > 240));
          }}
        >
          <div className="messages-column">
            {chatId && !chat && !thread.error ? (
              <p className="messages-status">Opening this conversation</p>
            ) : !chat?.messages.length ? (
              <div className="chat-empty">
                <h2>A conversation with your model</h2>
                <p>
                  {model
                    ? ready
                      ? `Send a message to ${modelTitle(model, known)} on ${modelMachine(model, known)}.`
                      : `Send a message to ${modelTitle(model, known)}. It loads on ${modelMachine(model, known)} first if it is not already loaded.`
                    : 'Choose a model from your library to start a conversation.'}
                </p>
              </div>
            ) : (
              chat.messages.map((m) => {
                const metrics = traces.find((t) => t.id === m.requestId);
                if (m.role === 'user')
                  return (
                    <article key={m.id} className="message message-user">
                      <div className="message-bubble">
                        {m.images?.length ? (
                          <div className="message-images">
                            {m.images.map((image, index) => (
                              <a
                                key={index}
                                href={image.dataUrl}
                                download={image.name}
                              >
                                <img src={image.dataUrl} alt={image.name} />
                              </a>
                            ))}
                          </div>
                        ) : null}
                        {m.content && (
                          <div className="message-text">
                            <div className="prose-text">
                              <LinkedText text={m.content} />
                            </div>
                          </div>
                        )}
                      </div>
                      <CopyMessage value={m.content} />
                      <div className="message-footer" />
                    </article>
                  );
                const replyModelId = m.model || metrics?.model || chat.model;
                const replyModel = state.models.find(
                  (x) => x.id === replyModelId,
                );
                const running = m.status === 'running';
                const ended =
                  !!m.status && !running && m.status !== 'completed';
                return (
                  <article key={m.id} className="message message-assistant">
                    {m.reasoning && (
                      <details className="reasoning">
                        <summary>
                          <ChevronRight aria-hidden="true" />
                          Reasoning
                        </summary>
                        <div>{m.reasoning}</div>
                      </details>
                    )}
                    {m.images?.length ? (
                      <div className="message-images">
                        {m.images.map((image, index) => (
                          <a
                            key={index}
                            href={image.dataUrl}
                            download={image.name}
                          >
                            <img src={image.dataUrl} alt={image.name} />
                          </a>
                        ))}
                      </div>
                    ) : null}
                    {m.toolEvents?.length ? (
                      <ToolActivity events={m.toolEvents} />
                    ) : null}
                    {m.content && (
                      <div className="message-text">
                        <Markdown content={m.content} running={running} />
                      </div>
                    )}
                    <div className="message-footer">
                      {running ? (
                        metrics ? (
                          <ProgressSummary trace={metrics} />
                        ) : (
                          <span className="message-state">
                            <StateMark form="changing" />
                            Starting
                          </span>
                        )
                      ) : ended ? (
                        <span className="message-state">
                          <StateMark form="unavailable" />
                          {labelStatus(m.status || '')}
                        </span>
                      ) : null}
                      {!running && metrics && <ReplyStats trace={metrics} />}
                      <span className="message-meta">
                        {replyModelId !== selectedModel && (
                          <span>
                            {replyModel
                              ? `${modelTitle(replyModel, known)} on ${modelMachine(replyModel, known)}`
                              : replyModelId}
                          </span>
                        )}
                        <time>{messageTime(m.createdAt)}</time>
                        <CopyMessage value={m.content} />
                      </span>
                      {m.error && <p className="message-error">{m.error}</p>}
                    </div>
                  </article>
                );
              })
            )}
          </div>
        </div>
        <div className="composer-area">
          <input
            ref={imageInput}
            className="sr-only"
            type="file"
            aria-label="Attach image files"
            accept="image/png,image/jpeg,image/webp"
            multiple
            disabled={busy || preparingImages || !model?.capabilities?.vision}
            onChange={(e) => {
              const files = Array.from(e.target.files || []);
              e.target.value = '';
              void attach(files);
            }}
          />
          {thread.error && (
            <ErrorBox message={thread.error.message} retry={thread.refresh} />
          )}
          {error && <ErrorBox message={error} />}
          {queue.messages.length > 0 && (
            <div className="queued-messages">
              <p>
                {active
                  ? queue.held
                    ? 'Held. Send it after this reply ends.'
                    : 'Sends when this reply ends'
                  : busy
                    ? 'Sending…'
                    : queue.held
                      ? 'Held. Send now, or it follows your next message.'
                      : 'Sends when your machines are free'}
              </p>
              <ul aria-label="Queued messages">
                {queue.messages.map((message, index) => (
                  <li key={message.id} className="queued-message">
                    <span title={message.content}>
                      {message.content ||
                        (message.images.length === 1
                          ? 'One image'
                          : message.images.length + ' images')}
                    </span>
                    {message.images.map((image, i) => (
                      <img key={i} src={image.dataUrl} alt={image.name} />
                    ))}
                    {!active && index === 0 && (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        aria-label="Send queued message"
                        disabled={busy || !chat || !!thread.error}
                        onClick={() => void sendQueued(message)}
                      >
                        Send
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="icon-sm"
                      variant="ghost"
                      aria-label="Remove queued message"
                      disabled={busy && index === 0}
                      onClick={() => removeQueued(message)}
                    >
                      <X />
                    </Button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {images.length > 0 && (
            <ul className="image-previews" aria-label="Attached images">
              {images.map((image, index) => (
                <li key={index}>
                  <img src={image.dataUrl} alt={'Attached ' + image.name} />
                  <span>{image.name}</span>
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    aria-label={'Remove image ' + image.name}
                    onClick={() =>
                      setImages((previous) =>
                        previous.filter((_, i) => i !== index),
                      )
                    }
                  >
                    <X />
                  </Button>
                </li>
              ))}
            </ul>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (active) queueMessage();
              else void send();
            }}
            className="composer"
          >
            <div className="chat-tools">
              <Button
                type="button"
                size="icon"
                variant="ghost"
                aria-label="Attach images"
                title={
                  model?.capabilities?.vision
                    ? 'Attach up to four images to a message'
                    : 'Choose a vision model to attach images'
                }
                disabled={
                  busy ||
                  preparingImages ||
                  !model?.capabilities?.vision ||
                  images.length >= 4
                }
                onClick={() => imageInput.current?.click()}
              >
                <ImagePlus />
              </Button>
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="chat-web-toggle"
                aria-label="Web tools"
                aria-pressed={web}
                title={
                  model?.capabilities?.tools
                    ? 'Allow web search and reading public pages'
                    : 'Choose a model with a supported tool-calling setup'
                }
                disabled={active || busy || !model?.capabilities?.tools}
                onClick={() => setWeb((value) => !value)}
              >
                <Globe />
              </Button>
            </div>
            <Textarea
              aria-label="Message your model"
              rows={1}
              placeholder={
                active
                  ? phone
                    ? 'Queue a message'
                    : 'Queue the next message'
                  : phone
                    ? 'Your message'
                    : model
                      ? 'Message ' + modelTitle(model, known)
                      : 'Message your model'
              }
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => {
                if (
                  e.key === 'Enter' &&
                  !window.matchMedia('(pointer: coarse)').matches &&
                  !e.shiftKey &&
                  !e.nativeEvent.isComposing
                ) {
                  e.preventDefault();
                  if (active) queueMessage();
                  else void send();
                }
              }}
              maxLength={2 * 1024 * 1024}
            />
            <div className="composer-controls">
              {chat?.messages.length && !active ? (
                <Button
                  type="button"
                  variant="ghost"
                  className="chat-retry"
                  aria-label="Retry"
                  disabled={busy || !!thread.error || (!!chatId && !chat)}
                  onClick={() => void send(true)}
                >
                  <RotateCcw />
                  <span className="chat-action-label">Retry</span>
                </Button>
              ) : null}
              {active && drafted && (
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="chat-stop"
                  aria-label="Stop"
                  disabled={busy}
                  onClick={() => void stop()}
                >
                  <Square fill="currentColor" />
                </Button>
              )}
              {active ? (
                drafted ? (
                  <Button
                    type="submit"
                    variant="key"
                    aria-label="Queue message"
                    disabled={
                      preparingImages ||
                      (!!images.length && !model?.capabilities?.vision)
                    }
                  >
                    <ListPlus />
                  </Button>
                ) : (
                  <Button
                    type="button"
                    variant="key"
                    aria-label="Stop"
                    disabled={busy}
                    onClick={() => void stop()}
                  >
                    <Square fill="currentColor" />
                  </Button>
                )
              ) : (
                <Button
                  type="submit"
                  variant="key"
                  aria-label="Send message"
                  disabled={
                    busy ||
                    preparingImages ||
                    !drafted ||
                    (!!images.length && !model?.capabilities?.vision) ||
                    !model ||
                    !!thread.error ||
                    (!!chatId && !chat)
                  }
                >
                  <ArrowUp />
                </Button>
              )}
            </div>
          </form>
          <p className="composer-note">
            {liveNote ? (
              <span className="composer-note-live">{liveNote}</span>
            ) : (
              <span className="composer-note-capability">
                {model?.capabilities?.vision
                  ? `This model reads up to ${
                      model.engine === 'vllm' &&
                      model.capabilities.maxImages != null
                        ? imageCount(model.capabilities.maxImages) +
                          ' in one conversation'
                        : 'four images in one message'
                    }. Chat history stays on ${guardMachine}.`
                  : `This model reads text only. Choose a vision model to send images. History stays on ${guardMachine}.`}
              </span>
            )}
            <span className="desktop-composer-hint">
              Shift + Enter adds a new line
            </span>
          </p>
        </div>
      </div>
      {instrumentsAside && (
        <aside
          className="chat-instruments"
          aria-label={
            model
              ? 'Instruments for ' + modelMachine(model, known)
              : 'Instruments'
          }
        >
          {model && (
            <ChatInstrument
              state={state}
              known={known}
              model={model}
              trace={trace}
              restingReply={
                lastReply?.model === selectedModel ? lastReply : undefined
              }
              context={use}
              refresh={refresh}
              layout="aside"
            />
          )}
          {settingsRows}
        </aside>
      )}
      <Sheet open={historyOpen} onOpenChange={setHistoryOpen}>
        <SheetContent side="left" className="chat-history-sheet">
          <SheetHeader>
            <SheetTitle>Conversations</SheetTitle>
          </SheetHeader>
          <Button
            variant="secondary"
            className="chat-new"
            onClick={newConversation}
            disabled={busy}
          >
            <Plus />
            New conversation
          </Button>
          {conversationFilter}
          {conversationList}
        </SheetContent>
      </Sheet>
      <Dialog open={settings} onOpenChange={setSettings}>
        <DialogContent className="chat-settings-dialog">
          <DialogHeader>
            <DialogTitle>Chat settings</DialogTitle>
            <DialogDescription>
              Applies to the next message in this conversation. Output limits
              and effort do not require a reload.
            </DialogDescription>
          </DialogHeader>
          {settingsError && <ErrorBox message={settingsError} />}
          <div className="chat-settings-body">
            <label className="field">
              System prompt
              <Textarea
                aria-label="System prompt"
                value={system}
                onChange={(e) => setSystem(e.target.value)}
                placeholder="Set the model’s role and instructions"
                maxLength={64000}
              />
            </label>
            <div className="chat-settings-pair">
              <label className="field">
                Temperature
                <Input
                  aria-label="Temperature"
                  type="number"
                  min={0}
                  max={2}
                  step={0.1}
                  value={temperature}
                  onChange={(e) => setTemperature(e.target.value)}
                />
              </label>
              <label className="field">
                Maximum output tokens
                <Input
                  aria-label="Maximum output tokens"
                  type="number"
                  min={1}
                  max={model ? outputLimit(model) : 32768}
                  value={maxTokens}
                  onChange={(e) => setMaxTokens(e.target.value)}
                />
              </label>
            </div>
            <div className="chat-settings-pair">
              <label className="field">
                Top P
                <Input
                  aria-label="Top P"
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  value={topP}
                  onChange={(e) => setTopP(e.target.value)}
                />
              </label>
              <label className="field">
                Seed
                <Input
                  aria-label="Seed"
                  type="number"
                  step={1}
                  placeholder="Random"
                  value={seed}
                  onChange={(e) => setSeed(e.target.value)}
                />
              </label>
            </div>
            <ReasoningControls
              model={model}
              effort={effort}
              setEffort={setEffort}
              thinking={thinking}
              setThinking={setThinking}
            />
            <p className="helper">
              Context window: {tokens(model?.context)} tokens, shared by prompt
              and output. Change the runtime window in Library, under Model
              settings.
            </p>
          </div>
          <DialogFooter className="chat-settings-footer">
            <Button
              onClick={() => void saveSettings()}
              disabled={busy || active}
            >
              Save settings
            </Button>
            {chat && (
              <Button
                variant="destructive"
                onClick={() => deleteConversation(chat)}
              >
                <Trash2 />
                Delete conversation
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
