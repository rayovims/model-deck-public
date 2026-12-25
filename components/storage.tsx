'use client';
import { useEffect, useState } from 'react';
import { HardDrive, RefreshCw, Search, ShieldCheck } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogCancel,
} from '@/components/ui/alert-dialog';
import { Busy, Choice, EmptyView, ErrorBox, useRemote } from './deck-controls';
import { StateMark, type StateForm } from './instruments';
import { bytes, deckApi } from '@/lib/deck-api';
import { fleet, laneHeld, machineLabel, reloadCost } from '@/lib/machines';
import type {
  DeckState,
  Disk,
  Operation,
  StorageItem,
  StoragePreview,
} from '@/lib/deck-types';
import { useProductName } from './product-name';

export function StoragePanel({
  state,
  refresh,
  notify,
  initialDestination = 'head',
}: {
  state: DeckState;
  refresh: () => void;
  notify: (text: string, tone?: 'success' | 'failure') => void;
  initialDestination?: string;
}) {
  const appName = useProductName();
  function modelName(item: StorageItem) {
    const artifact = state.artifacts.find((a) => a.id === item.artifactId);
    return artifact ? artifact.repo + ': ' + item.name : item.name;
  }
  const storage = useRemote<{ items: StorageItem[]; disks: Disk[] }>('storage');
  const disks = storage.data?.disks || state.disks;
  const known = fleet({ ...state, disks });
  const [query, setQuery] = useState(''),
    [destination, setDestination] = useState(initialDestination);
  const [preview, setPreview] = useState<StoragePreview | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const [operation, setOperation] = useState<string | null>(null);
  const current = state.operations.find((item) => item.id === operation);
  const currentStatus = current?.status,
    refreshStorage = storage.refresh;
  useEffect(() => {
    if (currentStatus && currentStatus !== 'running') {
      refreshStorage();
      setOperation(null);
    }
  }, [currentStatus, refreshStorage]);
  // Deletion waits only while this machine loads or unloads a model;
  // requests here or elsewhere never block it.
  const locked = state.locked || laneHeld(state, [destination]);
  // Only removing a profile with the files restarts a model runtime.
  const cost = preview?.profiles.length
    ? reloadCost(state, preview.destination, known, preview.profiles)
    : null;
  const items = (
    storage.data?.items.filter(
      (item) =>
        item.destination === destination &&
        modelName(item).toLowerCase().includes(query.toLowerCase()),
    ) || []
  ).sort((a, b) => b.reclaimBytes - a.reclaimBytes);
  function diskState(disk: Disk): [StateForm, string] {
    if (disk.online) return ['live', 'Online'];
    const power = known.machines.find((m) => m.id === disk.id)?.telemetry?.power
      ?.state;
    if (power === 'asleep') return ['idle', 'Asleep'];
    if (power === 'waking') return ['changing', 'Waking up'];
    if (power === 'sleeping') return ['changing', 'Going to sleep'];
    return ['unavailable', 'Offline'];
  }
  function diskReading(disk: Disk) {
    if (!disk.online)
      return (
        diskState(disk)[1] +
        (disk.total ? ', ' + bytes(disk.total) + ' total' : '')
      );
    return (
      bytes(disk.free) +
      ' free of ' +
      bytes(disk.total) +
      (disk.reserved
        ? ', ' + bytes(disk.reserved) + ' reserved for downloads'
        : '')
    );
  }
  async function review(item: StorageItem) {
    setBusy(true);
    setError('');
    try {
      setPreview(
        await deckApi<StoragePreview>('storage/preview-delete', 'POST', {
          id: item.id,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function remove() {
    if (!preview) return;
    setBusy(true);
    setError('');
    try {
      const result = await deckApi<Operation>('storage/delete', 'POST', {
        token: preview.token,
        ...(cost ? { unloads: cost.unloads } : {}),
      });
      setOperation(result.id);
      setPreview(null);
      refresh();
      storage.refresh();
      notify(
        'Deletion started. Storage refreshes when the operation finishes.',
        'success',
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="storage-panel">
      <div className="storage-intro">
        <h2>Delete model copies</h2>
        <p className="helper">
          Choose a machine, then select Delete beside a model to review its
          files and the space you can reclaim.
        </p>
        {locked && (
          <output className="storage-lock-note">
            Deletion is temporarily disabled.{' '}
            {state.lockReason ||
              'A model operation is running on ' +
                machineLabel(destination, known) +
                '. Wait for it to finish.'}{' '}
            You can still browse model storage.
          </output>
        )}
      </div>
      <div className="storage-disks">
        {disks.map((disk) => {
          const [form, words] = diskState(disk);
          return (
            <button
              type="button"
              key={disk.id}
              className="storage-disk"
              aria-pressed={destination === disk.id}
              onClick={() => setDestination(disk.id)}
            >
              <StateMark form={form} label={words} />
              <strong>{machineLabel(disk.id, known)}</strong>
              <span>{diskReading(disk)}</span>
            </button>
          );
        })}
      </div>
      <div className="storage-toolbar">
        <div className="library-search">
          <Search aria-hidden="true" />
          <Input
            aria-label="Filter stored models"
            placeholder="Find stored models"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <Choice
          label="Storage machine"
          value={destination}
          onChange={setDestination}
          options={known.machines
            .filter((machine) => machine.disk)
            .map((machine) => ({ value: machine.id, label: machine.label }))}
        />
        <Button
          variant="outline"
          aria-label="Refresh storage"
          onClick={storage.refresh}
          disabled={busy || storage.loading}
        >
          <RefreshCw />
          Refresh
        </Button>
      </div>
      <p className="helper storage-help">
        {destination === 'head'
          ? 'Includes existing personal models on ' +
            machineLabel('head', known) +
            ' and ' +
            appName +
            ' downloads.'
          : 'Copies downloaded to ' +
            machineLabel(destination, known) +
            ' through ' +
            appName +
            '.'}{' '}
        Largest copies appear first. Files used by existing runtime profiles are
        protected. Reclaimed space is an estimate.
      </p>
      {storage.error && (
        <ErrorBox message={storage.error.message} retry={storage.refresh} />
      )}
      {error && !preview && <ErrorBox message={error} />}
      {storage.loading && !storage.data ? (
        <Busy label="Inspecting model storage" />
      ) : items.length ? (
        <div className="storage-list">
          {items.map((item) => (
            <article className="storage-item" key={item.id}>
              <div className="storage-model">
                <strong>{modelName(item)}</strong>
                <span>
                  {item.origin === 'existing'
                    ? 'Existing model'
                    : appName + ' download'}{' '}
                  {item.profiles.length
                    ? 'with ' +
                      item.profiles.length +
                      ' runtime profile' +
                      (item.profiles.length === 1 ? '' : 's')
                    : 'with no runtime profiles'}
                </span>
                {item.reason && <p className="helper">{item.reason}</p>}
              </div>
              <div className="storage-size">
                <strong>{bytes(item.reclaimBytes)}</strong>
                <span>estimated space</span>
              </div>
              {item.protected ? (
                <span className="storage-protected">
                  <ShieldCheck aria-hidden="true" />
                  <span>Protected</span>
                </span>
              ) : (
                <Button
                  variant="destructive"
                  size="sm"
                  disabled={locked || busy || !!storage.error}
                  aria-label={
                    'Delete ' +
                    modelName(item) +
                    ' from ' +
                    machineLabel(destination, known)
                  }
                  onClick={() => void review(item)}
                >
                  Delete
                </Button>
              )}
            </article>
          ))}
        </div>
      ) : (
        !storage.error && (
          <EmptyView
            icon={<HardDrive size={28} />}
            title="No matching model copies"
            description="Try a different filter or machine, or refresh after a download completes."
          >
            {query && (
              <Button variant="outline" onClick={() => setQuery('')}>
                Clear the filter
              </Button>
            )}
          </EmptyView>
        )
      )}
      <AlertDialog
        open={!!preview}
        onOpenChange={(open) => {
          if (!open && !busy) {
            setPreview(null);
            setError('');
          }
        }}
      >
        <AlertDialogContent className="storage-delete-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this model copy?</AlertDialogTitle>
            <AlertDialogDescription>
              This permanently removes the selected files from{' '}
              {preview
                ? machineLabel(preview.destination, known)
                : 'this machine'}
              .
            </AlertDialogDescription>
          </AlertDialogHeader>
          {preview && (
            <div className="deletion-summary">
              <strong>{modelName(preview)}</strong>
              <p>
                Approximately <b>{bytes(preview.reclaimBytes)}</b> can be
                reclaimed.
              </p>
              {preview.profiles.length > 0 && (
                <>
                  <p>These personal profiles will also be removed:</p>
                  <ul>
                    {preview.profiles.map((id) => (
                      <li key={id}>
                        {state.models.find((m) => m.id === id)?.name || id}
                      </li>
                    ))}
                  </ul>
                </>
              )}
              <p>
                Copies on other machines stay available.{' '}
                {cost
                  ? cost.text
                  : !state.residentModels &&
                    'Loaded models will be unloaded before deletion.'}
              </p>
            </div>
          )}
          {error && <ErrorBox message={error} />}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>Keep model</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={busy || locked}
              onClick={() => void remove()}
            >
              {busy
                ? 'Starting…'
                : cost
                  ? `Unload ${cost.count} and delete`
                  : 'Delete model copy'}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
