import { activeStatus, elapsed, labelStatus, rate, tokens } from './deck-api';
import type { RequestTrace, RuntimeCounters } from './deck-types';

// The server writes model-deck, gateway and personal. Older state directories
// may still hold traces from other sources.
export function sourceLabel(source: string, app: string) {
  return source === 'ownlight' || source === 'model-deck'
    ? app + ' chat'
    : source === 'gateway'
      ? 'Gateway'
      : source === 'personal'
        ? 'Personal API'
        : 'Other client';
}
export function percent(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—';
  return (value < 10 ? value.toFixed(1) : String(Math.round(value))) + '%';
}
export function contextUse(trace: RequestTrace | null | undefined) {
  if (!trace || trace.contextUsed == null || !trace.contextTotal) return null;
  const used = Math.min(trace.contextUsed, trace.contextTotal);
  return {
    used,
    total: trace.contextTotal,
    percent: (used / trace.contextTotal) * 100,
  };
}
/** Tokens over time across these requests, never a mean of their speeds. */
export function averageRate(
  traces: RequestTrace[],
  phase: 'prefill' | 'decode',
) {
  let count = 0,
    ms = 0;
  for (const t of traces) {
    count += t[`${phase}TokenSum`] || 0;
    ms += t[`${phase}MsSum`] || 0;
  }
  return ms > 0 ? (count * 1000) / ms : null;
}
/** A request's prefill speed, or the least it was when a finished prompt had too few new tokens for one. */
export function promptSpeed(trace: RequestTrace | null | undefined) {
  if (trace?.promptTps != null)
    return { value: trace.promptTps, atLeast: false };
  return trace?.promptTpsAtLeast != null && trace.status !== 'processing'
    ? { value: trace.promptTpsAtLeast, atLeast: true }
    : null;
}
export function promptRate(trace: RequestTrace | null | undefined) {
  const speed = promptSpeed(trace);
  return speed && (speed.atLeast ? '≥ ' : '') + rate(speed.value);
}
export function outputTokens(trace: RequestTrace) {
  return trace.completionTokens ?? trace.generatedChunks ?? null;
}
export function generationRate(
  traces: RequestTrace[],
  counters: RuntimeCounters[],
): { value: number | null; estimated: boolean; requests: number } {
  const generating = traces.filter((t) => t.status === 'generating');
  if (!generating.length) return { value: null, estimated: false, requests: 0 };
  const known = generating.filter((t) => t.decodeTps != null);
  if (known.length)
    return {
      value: known.reduce((sum, t) => sum + (t.decodeTps || 0), 0),
      estimated: known.some((t) => !!t.decodeTpsEstimated),
      requests: generating.length,
    };
  const models = new Set(generating.map((t) => t.model));
  const measured = counters.filter(
    (c) => models.has(c.model) && c.decodeTps != null && c.decodeTps > 0,
  );
  if (!measured.length)
    return { value: null, estimated: false, requests: generating.length };
  return {
    value: measured.reduce((sum, c) => sum + (c.decodeTps || 0), 0),
    estimated: false,
    requests: generating.length,
  };
}
export type LogLine = {
  at: number;
  id: string;
  kind: 'request' | 'queue' | 'prompt' | 'first' | 'done' | 'failed';
  text: string;
};
export function requestLog(
  traces: RequestTrace[],
  name: (model: string) => string,
  app: string,
  limit = 160,
): LogLine[] {
  const lines: LogLine[] = [];
  for (const t of traces) {
    const admitted = t.admittedAt || t.startedAt;
    lines.push({
      at: t.startedAt,
      id: t.id,
      kind: 'request',
      text: `${t.method || 'POST'} ${t.endpoint || '/v1/chat/completions'} from ${sourceLabel(t.source, app)} for ${name(t.model)}`,
    });
    if (t.queuedMs != null && t.admittedAt)
      lines.push({
        at: t.admittedAt,
        id: t.id,
        kind: 'queue',
        text: `waited ${elapsed(t.queuedMs)} for a free sequence`,
      });
    else if (t.status === 'queued')
      lines.push({
        at: t.startedAt,
        id: t.id,
        kind: 'queue',
        text: 'waiting for a free sequence',
      });
    const promptDone =
      t.promptTokens != null &&
      (t.ttftMs != null ||
        !activeStatus(t.status) ||
        (t.promptProgress != null &&
          t.promptProgress.processed >= t.promptProgress.total));
    if (promptDone) {
      const cache = t.promptProgress?.cache || t.cacheTokens || 0;
      const speed = promptRate(t);
      lines.push({
        at: admitted + (t.ttftMs || 0) / 1000,
        id: t.id,
        kind: 'prompt',
        text:
          `prompt ${tokens(t.promptTokens)} tokens` +
          (cache ? `, ${tokens(cache)} cached` : '') +
          (speed ? ` at ${speed}` : ''),
      });
    }
    if (t.ttftMs != null)
      lines.push({
        at: admitted + t.ttftMs / 1000,
        id: t.id,
        kind: 'first',
        text: `first token after ${elapsed(t.ttftMs)}`,
      });
    if (t.completedAt) {
      const calls = t.round || 1;
      const took = elapsed((t.completedAt - admitted) * 1000);
      // Per-call counters reset each round; the total covers every call.
      const finished = `finished ${tokens(t.totalCompletionTokens || t.completionTokens)} tokens`;
      if (t.status === 'completed')
        lines.push({
          at: t.completedAt,
          id: t.id,
          kind: 'done',
          text:
            (calls > 1
              ? `${finished} in ${took} over ${calls} model calls` +
                (t.decodeTps != null
                  ? `, the last at ${rate(t.decodeTps)}`
                  : '')
              : finished +
                (t.decodeTps != null ? ` at ${rate(t.decodeTps)}` : '') +
                ` in ${took}`) +
            (t.finishReason ? `, stop reason ${t.finishReason}` : ''),
        });
      else
        lines.push({
          at: t.completedAt,
          id: t.id,
          kind: 'failed',
          text:
            labelStatus(t.status).toLowerCase() +
            (t.error ? `: ${t.error}` : ''),
        });
    }
  }
  return lines.sort((a, b) => a.at - b.at).slice(-limit);
}
