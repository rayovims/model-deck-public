'use client';
import { useEffect, useState } from 'react';
import { Meter } from './deck-controls';
import { RateFigure, StateMark, type StateForm } from './instruments';
import {
  activeStatus,
  elapsed,
  labelStatus,
  rate,
  tokens,
} from '@/lib/deck-api';
import type { RequestTrace } from '@/lib/deck-types';
import { contextUse, outputTokens, percent } from '@/lib/live-metrics';

export function LiveElapsed({
  trace,
  phase = false,
}: {
  trace: RequestTrace;
  phase?: boolean;
}) {
  const [now, setNow] = useState(() => Date.now());
  const active = activeStatus(trace.status);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return (
    <>
      {elapsed(
        Math.max(
          0,
          (trace.completedAt ? trace.completedAt * 1000 : now) -
            (phase
              ? trace.phaseStartedAt || trace.startedAt
              : trace.startedAt) *
              1000,
        ),
      )}
    </>
  );
}

/** The measured share of the prompt already processed, when the runtime reports one. */
export function promptShare(trace: RequestTrace) {
  const p = trace.promptProgress;
  return p && p.total > 0 ? Math.min(100, (p.processed / p.total) * 100) : null;
}

/** Why a running request shows the progress it does, in the owner's words. */
export function progressHelper(trace: RequestTrace) {
  const processing = trace.status === 'processing';
  if (trace.promptProgress && (processing || trace.status === 'loading'))
    return trace.promptProgressSource === 'counters'
      ? 'Token counts read from the runtime’s scheduler counters. Remaining time is an estimate.'
      : 'Token counts measured by llama.cpp. Remaining time is an estimate.';
  if (processing)
    return trace.promptProgressSource === 'calibrating'
      ? `Processing ${tokens(trace.promptTokens)} tokens. A percentage appears once this model has finished one prompt and the size of its cache is known.`
      : trace.promptProgressSource === 'shared'
        ? 'Several requests are processing prompts on this model, so its token counters cannot be split between them. Elapsed time still updates.'
        : trace.promptProgressSource === 'unmeasured'
          ? 'The runtime had already taken this prompt when measurement began, so no percentage is available for it. Elapsed time still updates.'
          : trace.engine === 'vllm'
            ? 'Waiting for the runtime to admit this prompt. A percentage appears once vLLM schedules it on its own.'
            : trace.engine === 'mlx'
              ? 'MLX does not report prompt progress, so no percentage is shown. Elapsed time still updates.'
              : 'Waiting for the runtime’s first token count. llama.cpp streams report progress when return_progress is enabled.';
  if (trace.status === 'loading')
    return 'Loading weights into memory. Prompt processing starts when the model is ready.';
  if (trace.status === 'queued')
    return 'Waiting for a free sequence. Requests run in the order they arrived.';
  return null;
}

export function PrefillMetrics({ trace }: { trace: RequestTrace }) {
  const p = trace.promptProgress;
  if (!p) return null;
  const remaining =
    trace.promptTps && trace.promptTps > 0
      ? (p.total - p.processed) / trace.promptTps
      : null;
  return (
    <div className="prefill-metrics">
      <span>
        <b>{tokens(p.processed)}</b> of {tokens(p.total)} tokens
      </span>
      <span>{tokens(p.cache)} cached</span>
      {trace.promptTps != null && (
        <span>processing at {rate(trace.promptTps)}</span>
      )}
      {remaining != null && remaining > 0 && (
        <span>about {elapsed(remaining * 1000)} remaining</span>
      )}
    </div>
  );
}

function summaryForm(status: string): StateForm {
  return status === 'generating'
    ? 'live'
    : status === 'queued'
      ? 'idle'
      : 'changing';
}

export function ProgressSummary({ trace }: { trace: RequestTrace }) {
  const share = promptShare(trace);
  const out = outputTokens(trace);
  return (
    <span className="progress-summary">
      <StateMark form={summaryForm(trace.status)} />
      {trace.status === 'generating' && trace.decodeTps != null ? (
        <>
          <RateFigure
            value={trace.decodeTps}
            unit="tok/s"
            estimated={!!trace.decodeTpsEstimated}
            size="row"
          />
          {out != null && <span>{tokens(out)} tokens</span>}
        </>
      ) : (
        <span>
          {trace.status === 'processing' && share != null
            ? `Prompt ${Math.round(share)}%`
            : labelStatus(trace.status)}
        </span>
      )}
      <span>
        <LiveElapsed trace={trace} phase /> elapsed
      </span>
    </span>
  );
}

const stages = [
  ['loading', 'Model loading'],
  ['processing', 'Prompt processing'],
  ['generating', 'Generation'],
] as const;

function figureParts(reading: string) {
  const split = /^(.+?) (ms|s|tok\/s)$/.exec(reading);
  return split ? { value: split[1], unit: split[2] } : { value: reading };
}

function Figure({
  label,
  reading,
  unit,
  note,
}: {
  label: string;
  reading: string;
  unit?: string;
  note?: string;
}) {
  const parts = figureParts(reading);
  const empty = parts.value === '—';
  const suffix = empty
    ? ''
    : [parts.unit || unit, note].filter(Boolean).join(' ');
  return (
    <div className="request-figure">
      <dt>{label}</dt>
      <dd>
        <span className="request-figure-value" data-empty={empty || undefined}>
          {parts.value}
        </span>
        {suffix && <span className="request-figure-unit"> {suffix}</span>}
      </dd>
    </div>
  );
}

/** A generating or finished request read as figures, for the workbench. */
function RequestFigures({ trace }: { trace: RequestTrace }) {
  const out = outputTokens(trace);
  const use = contextUse(trace);
  const cache = trace.promptProgress?.cache ?? trace.cacheTokens;
  return (
    <dl className="request-figures">
      <Figure
        label="Output"
        reading={tokens(out)}
        unit={trace.completionTokens == null ? 'chunks' : 'tokens'}
      />
      <Figure
        label="Generation"
        reading={rate(trace.decodeTps)}
        note={trace.decodeTpsEstimated ? 'estimated' : undefined}
      />
      <Figure
        label="Input"
        reading={tokens(trace.promptTokens)}
        unit="tokens"
      />
      {cache != null && <Figure label="Cached" reading={tokens(cache)} />}
      <Figure label="First token" reading={elapsed(trace.ttftMs)} />
      <Figure
        label="Context used"
        reading={percent(use?.percent)}
        unit={use ? `of ${tokens(use.total)}` : undefined}
      />
      {trace.queuedMs != null && trace.queuedMs > 0 && (
        <Figure label="Queued" reading={elapsed(trace.queuedMs)} />
      )}
    </dl>
  );
}

export function RequestProgress({
  trace,
  layout = 'sheet',
}: {
  trace: RequestTrace;
  layout?: 'sheet' | 'bench';
}) {
  const p = trace.promptProgress;
  const processing = trace.status === 'processing';
  const active = activeStatus(trace.status);
  const ready = ['generating', 'tools', 'completed'].includes(trace.status);
  const share = promptShare(trace);
  const helper = progressHelper(trace);
  const use = contextUse(trace);
  const out = outputTokens(trace);
  const bench = layout === 'bench';
  const timing = (
    <>
      <LiveElapsed trace={trace} phase={active} />
      {active ? ' elapsed' : ' total'}
      {(trace.round || 0) > 1 ? ` in call ${trace.round}` : ''}
    </>
  );
  return (
    <div
      className="request-progress"
      data-layout={layout}
      aria-label="Request progress"
    >
      <div className="stage-track">
        {stages.map(([phase, label], i) => {
          const current = trace.status === phase;
          const passed = !current && (ready || (processing && i === 0));
          return (
            <span
              key={phase}
              className={current ? 'current' : passed ? 'passed' : ''}
            >
              <StateMark
                form={current ? 'changing' : passed ? 'live' : 'idle'}
              />
              {label}
            </span>
          );
        })}
        {bench && (
          <span className="stage-elapsed">
            {processing && share != null && <b>{Math.round(share)}%</b>}
            <span>{timing}</span>
          </span>
        )}
      </div>
      {!bench && (
        <div className="progress-caption">
          <strong>
            {processing && share != null
              ? `${Math.round(share)}%`
              : labelStatus(trace.status)}
          </strong>
          <span>{timing}</span>
        </div>
      )}
      {p && (processing || trace.status === 'loading') ? (
        <>
          <Meter label="Prompt processing progress" value={share} />
          <PrefillMetrics trace={trace} />
          <p className="helper">{helper}</p>
        </>
      ) : processing ? (
        <>
          <Meter label="Prompt processing" value={null} />
          <p className="helper">{helper}</p>
        </>
      ) : trace.status === 'loading' ? (
        <>
          <Meter label="Model loading" value={null} />
          <p className="helper">{helper}</p>
        </>
      ) : trace.status === 'queued' ? (
        <>
          <Meter label="Waiting for a sequence" value={null} />
          <p className="helper">{helper}</p>
        </>
      ) : bench ? (
        <RequestFigures trace={trace} />
      ) : (
        <div className="prefill-metrics">
          {trace.promptTokens != null && (
            <span>{tokens(trace.promptTokens)} input tokens</span>
          )}
          {p && <span>{tokens(p.cache)} cached</span>}
          {out != null && (
            <span>
              <b>{tokens(out)}</b>{' '}
              {trace.completionTokens == null
                ? 'output chunks'
                : 'output tokens'}
            </span>
          )}
          {trace.decodeTps != null && (
            <span>
              {rate(trace.decodeTps)}
              {trace.decodeTpsEstimated ? ' estimated' : ''}
            </span>
          )}
          {use && <span>{percent(use.percent)} of context</span>}
          {trace.queuedMs != null && trace.queuedMs > 0 && (
            <span>{elapsed(trace.queuedMs)} queued</span>
          )}
        </div>
      )}
    </div>
  );
}
