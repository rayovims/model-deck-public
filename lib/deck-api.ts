import { memoryChoice, type MemoryChoice } from './memory-choice';
export class DeckError extends Error {
  constructor(
    message: string,
    public status: number,
    public memoryChoice?: MemoryChoice,
    public outside = false,
  ) {
    super(message);
  }
}
export async function deckApi<T>(
  path: string,
  method = 'GET',
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch('/api/deck/' + path, {
    method,
    headers:
      body === undefined ? undefined : { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal,
    cache: 'no-store',
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new DeckError(
      'The machine connection is unavailable. Retry shortly.',
      response.status,
    );
  }
  const error = (
    data as {
      error?: { code?: string; memoryChoice?: unknown; outside?: unknown };
    }
  )?.error;
  if (!response.ok)
    throw new DeckError(
      (data as { error?: { message?: string } })?.error?.message ||
        'The operation could not finish.',
      response.status,
      response.status === 409 && error?.code === 'unload_required'
        ? memoryChoice(error.memoryChoice)
        : undefined,
      error?.outside === true,
    );
  return data as T;
}
export function bytes(value: number | undefined | null) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value < 1024) return value + ' B';
  const unit = Math.min(4, Math.floor(Math.log(value) / Math.log(1024)));
  return (
    (value / 1024 ** unit).toFixed(unit < 2 ? 0 : 1) +
    ' ' +
    ['B', 'KiB', 'MiB', 'GiB', 'TiB'][unit]
  );
}
export function tokens(value: number | undefined | null) {
  return value == null || !Number.isFinite(value)
    ? '—'
    : new Intl.NumberFormat('en-US', {
        notation: value >= 10000 ? 'compact' : 'standard',
        maximumFractionDigits: 1,
      }).format(value);
}
export function elapsed(value: number | undefined | null) {
  if (value == null || !Number.isFinite(value)) return '—';
  // Thresholds sit where rounding would carry into the next unit.
  if (value < 999.5) return Math.round(value) + ' ms';
  if (value < 59950) return (value / 1000).toFixed(1) + ' s';
  const seconds = Math.max(60, Math.floor(value / 1000));
  return Math.floor(seconds / 60) + 'm ' + (seconds % 60) + 's';
}
export function rate(value: number | undefined | null) {
  return value == null || !Number.isFinite(value)
    ? '—'
    : value.toFixed(1) + ' tok/s';
}
export function activeStatus(value: string) {
  return [
    'loading',
    'processing',
    'generating',
    'tools',
    'running',
    'queued',
    'downloading',
    'verifying',
    'pausing',
    'cancelling',
  ].includes(value);
}
export function labelStatus(value: string) {
  return (
    (
      {
        processing: 'Processing prompt',
        generating: 'Generating',
        tools: 'Using the web',
        loading: 'Loading model',
        completed: 'Completed',
        cancelled: 'Stopped',
        failed: 'Failed',
        rejected: 'Rejected',
        queued: 'Queued',
        paused: 'Paused',
        downloading: 'Downloading',
        verifying: 'Verifying',
        pausing: 'Pausing',
        cancelling: 'Cancelling',
        running: 'Running',
      } as Record<string, string>
    )[value] || value
  );
}
