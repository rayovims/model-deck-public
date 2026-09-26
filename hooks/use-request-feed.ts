'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { deckApi, DeckError } from '@/lib/deck-api';
import type { RequestTrace } from '@/lib/deck-types';

const RETAINED = 500;

/** Polls the request monitor incrementally: after the first page only rows written since the last poll travel. */
export function useRequestFeed(interval: number, session?: string) {
  const [traces, setTraces] = useState<RequestTrace[]>([]);
  const [error, setError] = useState<DeckError | null>(null);
  const [revision, setRevision] = useState(0);
  const [nextBefore, setNextBefore] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const currentSession = useRef<string | undefined>(undefined);
  const generation = useRef(0);
  const since = useRef(0);
  const rows = useRef(new Map<string, RequestTrace>());
  // The interval follows in-flight traffic; changing it must not reset the feed.
  const delay = useRef(interval);
  delay.current = interval;
  // A refresh keeps the rows on screen until its first page replaces them;
  // only a different session starts from an empty list.
  const shownSession = useRef(session);
  const refresh = useCallback(() => {
    generation.current += 1;
    since.current = 0;
    rows.current = new Map();
    setRevision((v) => v + 1);
  }, []);
  useEffect(() => {
    generation.current += 1;
    since.current = 0;
    rows.current = new Map();
    if (shownSession.current !== session) {
      shownSession.current = session;
      setTraces([]);
      setNextBefore(null);
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function poll() {
      try {
        const page = await deckApi<{
          requests: RequestTrace[];
          serverTime?: number;
          currentSessionId?: string;
          nextBefore?: string | null;
        }>(
          'requests?' +
            new URLSearchParams({
              ...(session ? { session } : {}),
              ...(since.current ? { since: String(since.current) } : {}),
            }),
          'GET',
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (
          currentSession.current &&
          page.currentSessionId !== currentSession.current
        ) {
          currentSession.current = page.currentSessionId;
          refresh();
          return;
        }
        currentSession.current = page.currentSessionId;
        if (!since.current) setNextBefore(page.nextBefore || null);
        for (const row of page.requests) rows.current.set(row.id, row);
        if (page.serverTime) since.current = page.serverTime;
        const list = [...rows.current.values()]
          .sort((a, b) => b.startedAt - a.startedAt)
          .slice(0, session ? undefined : RETAINED);
        rows.current = new Map(list.map((row) => [row.id, row]));
        setTraces(list);
        setError(null);
      } catch (e) {
        if (!controller.signal.aborted)
          setError(
            e instanceof DeckError
              ? e
              : new DeckError('The connection ended.', 503),
          );
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, delay.current);
      }
    }
    void poll();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [revision, session, refresh]);
  const pageSession = useRef(session);
  pageSession.current = session;
  const loadMore = async () => {
    if (!nextBefore || loadingMore) return;
    const requestedGeneration = generation.current;
    setLoadingMore(true);
    try {
      const page = await deckApi<{
        requests: RequestTrace[];
        nextBefore: string | null;
      }>(
        'requests?' +
          new URLSearchParams({
            ...(session ? { session } : {}),
            before: nextBefore,
          }),
      );
      if (
        pageSession.current !== session ||
        generation.current !== requestedGeneration
      )
        return;
      for (const row of page.requests) {
        const existing = rows.current.get(row.id);
        if (!existing || existing.updatedAt < row.updatedAt)
          rows.current.set(row.id, row);
      }
      setTraces(
        [...rows.current.values()].sort((a, b) => b.startedAt - a.startedAt),
      );
      setNextBefore(page.nextBefore);
      setError(null);
    } catch (e) {
      if (
        pageSession.current !== session ||
        generation.current !== requestedGeneration
      )
        return;
      setError(
        e instanceof DeckError
          ? e
          : new DeckError(
              'Older requests could not be loaded. Try again.',
              503,
            ),
      );
    } finally {
      setLoadingMore(false);
    }
  };
  return { traces, error, refresh, nextBefore, loadMore, loadingMore };
}
