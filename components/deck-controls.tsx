'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, CircleAlert, Copy, LoaderCircle } from 'lucide-react';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Button } from '@/components/ui/button';
import {
  Empty,
  EmptyDescription,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty';
import { Progress } from '@/components/ui/progress';
import { deckApi, DeckError, labelStatus } from '@/lib/deck-api';
import { StateMark, type StateForm } from './instruments';

export function Choice({
  value,
  onChange,
  options,
  label,
  disabled = false,
}: {
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string; group?: string }[];
  label: string;
  disabled?: boolean;
}) {
  const groups = options.some((o) => o.group)
    ? [...new Set(options.map((o) => o.group))]
    : null;
  const renderItems = (items: typeof options) =>
    items.map((o) => (
      <SelectItem value={o.value} key={o.value}>
        {o.label}
      </SelectItem>
    ));
  return (
    <Select
      value={value}
      onValueChange={(value) => {
        if (value !== null) onChange(String(value));
      }}
      disabled={disabled}
      items={options}
    >
      <SelectTrigger aria-label={label} className="deck-select">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {groups
          ? groups.map((group) => (
              <SelectGroup key={group ?? ''}>
                {group && <SelectLabel>{group}</SelectLabel>}
                {renderItems(options.filter((o) => o.group === group))}
              </SelectGroup>
            ))
          : renderItems(options)}
      </SelectContent>
    </Select>
  );
}
const STATUS_FORMS: Record<string, StateForm> = {
  ready: 'live',
  running: 'live',
  generating: 'live',
  completed: 'live',
  loading: 'changing',
  processing: 'changing',
  tools: 'changing',
  downloading: 'changing',
  verifying: 'changing',
  pausing: 'changing',
  cancelling: 'changing',
  waking: 'changing',
  queued: 'idle',
  paused: 'idle',
  unloaded: 'idle',
  asleep: 'idle',
  offline: 'idle',
  failed: 'unavailable',
  cancelled: 'unavailable',
  rejected: 'unavailable',
  error: 'unavailable',
};
export function Status({ value }: { value: string }) {
  return (
    <span className="state-status" data-status={value}>
      <StateMark form={STATUS_FORMS[value] || 'idle'} />
      {labelStatus(value)}
    </span>
  );
}
export function Meter({
  value,
  label,
  live = false,
}: {
  value: number | null;
  label: string;
  live?: boolean;
}) {
  return (
    <Progress
      aria-label={label}
      value={value}
      data-live={live || undefined}
      className={value === null ? 'indeterminate' : ''}
    />
  );
}
export function EmptyView({
  icon,
  title,
  description,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  description: string;
  children?: React.ReactNode;
}) {
  return (
    <Empty className="empty-state">
      <EmptyMedia>{icon}</EmptyMedia>
      <EmptyTitle>
        <h2>{title}</h2>
      </EmptyTitle>
      <EmptyDescription>{description}</EmptyDescription>
      {children}
    </Empty>
  );
}
export function ErrorBox({
  message,
  retry,
  children,
}: {
  message: string;
  retry?: () => void;
  children?: React.ReactNode;
}) {
  return (
    <div className="error-box" role="alert">
      <CircleAlert className="error-box-icon" aria-hidden="true" />
      <span className="error-box-message">{message}</span>
      {(retry || children) && (
        <span className="error-box-actions">
          {retry && (
            <Button variant="outline" size="sm" onClick={retry}>
              Retry
            </Button>
          )}
          {children}
        </span>
      )}
    </div>
  );
}
export function Busy({ label = 'Loading' }: { label?: string }) {
  return (
    <output className="busy">
      <LoaderCircle size={18} className="spin" />
      {label}
    </output>
  );
}
export function CopyButton({
  value,
  label = 'Copy',
  disabled = false,
}: {
  value: string;
  label?: string;
  disabled?: boolean;
}) {
  const [copied, setCopied] = useState(false),
    [failed, setFailed] = useState(false);
  return (
    <Button
      variant="ghost"
      size="sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } catch {
          setFailed(true);
        }
      }}
      aria-label={label}
      disabled={disabled}
    >
      {copied ? <Check size={15} /> : <Copy size={15} />}{' '}
      {copied ? 'Copied' : failed ? 'Select text to copy' : label}
    </Button>
  );
}
export function useRemote<T>(path: string | null, interval = 0) {
  const [snapshot, setSnapshot] = useState<{
      path: string | null;
      value: T | null;
    }>({ path: null, value: null }),
    [error, setError] = useState<DeckError | null>(null),
    [revision, setRevision] = useState(0),
    [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const refresh = useCallback(() => {
    generation.current++;
    setRevision((v) => v + 1);
  }, []);
  const setData = useCallback(
    (value: T | null, atPath: string | null = path) => {
      generation.current++;
      setSnapshot({ path: atPath, value });
    },
    [path],
  );
  useEffect(() => {
    if (!path) {
      setSnapshot({ path: null, value: null });
      setError(null);
      setLoading(false);
      return;
    }
    const target = path;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    setLoading(true);
    setError(null);
    async function poll() {
      const version = generation.current;
      try {
        const value = await deckApi<T>(
          target,
          'GET',
          undefined,
          controller.signal,
        );
        if (!controller.signal.aborted && version === generation.current) {
          setSnapshot({ path, value });
          setError(null);
        }
      } catch (e) {
        if (!controller.signal.aborted && version === generation.current) {
          const err =
            e instanceof DeckError
              ? e
              : new DeckError('The connection ended.', 503);
          setError(err);
          if ([401, 403].includes(err.status))
            setSnapshot({ path, value: null });
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (interval) timer = setTimeout(poll, interval);
        }
      }
    }
    void poll();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [path, interval, revision]);
  return {
    data: snapshot.path === path ? snapshot.value : null,
    error,
    loading,
    refresh,
    setData,
  };
}
