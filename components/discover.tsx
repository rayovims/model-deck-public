'use client';
import { useEffect, useEffectEvent, useRef, useState } from 'react';
import { Radio } from '@base-ui/react/radio';
import { RadioGroup } from '@base-ui/react/radio-group';
import {
  ArrowDownToLine,
  ArrowUpRight,
  ChevronRight,
  FileText,
  LoaderCircle,
  LockKeyhole,
  Search,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet';
import { useMediaQuery } from '@/hooks/use-mobile';
import { InstrumentRow, StateMark, type StateForm } from './instruments';
import { Busy, EmptyView, ErrorBox } from './deck-controls';
import { bytes, deckApi, tokens } from '@/lib/deck-api';
import {
  destinationLabel,
  engineLabel,
  engineFor,
  fleet,
  formatLabel,
  laneLabel,
  machineLabel,
  modelTitle,
  type Fleet,
  type FleetMachine,
} from '@/lib/machines';
import type {
  DeckState,
  DownloadOption,
  HubModel,
  Repository,
} from '@/lib/deck-types';
import { useProductName } from './product-name';

const RESERVE = 8 * 1024 ** 3;
const VISION = '::vision:';
const SHARD = /-\d{5}-of-\d{5}(\.gguf)$/i;
// The repository pane sits beside the list from this width; below it, a
// chosen model opens in a sheet.
const SPLIT_QUERY = '(min-width: 1200px)';
// The format options render as plain buttons so a click never submits the
// search form around them; the option text is their label.
/* oxlint-disable-next-line jsx-a11y/control-has-associated-label */
const plainButton = <button type="button" />;
const FORMATS = [
  { value: 'gguf', short: 'GGUF' },
  { value: 'safetensors', short: 'Safetensors' },
  { value: 'mlx', short: 'MLX' },
  { value: 'ninfer', short: 'NInfer' },
  { value: 'all', short: 'All' },
];
const COPY_WORDS: Record<string, string> = {
  queued: 'Queued for',
  downloading: 'Downloading to',
  verifying: 'Verifying on',
  pausing: 'Pausing on its way to',
  paused: 'Paused on its way to',
  cancelling: 'Cancelling on its way to',
};

function formatWords(format: string, mac: string) {
  if (format === 'gguf') return 'GGUF for llama.cpp';
  if (format === 'safetensors') return 'Safetensors for vLLM';
  if (format === 'mlx') return 'MLX for ' + mac;
  if (format === 'ninfer') return 'NInfer for RTX 5090';
  return 'All formats';
}

function namesRepository(query: string) {
  const value = query.trim();
  return value.startsWith('https://') || /^[\w.-]+\/[\w.-]+$/.test(value);
}

function needsAccess(message: string) {
  return message.includes('Hugging Face access');
}

function placeLabel(ids: string[], known?: Fleet) {
  const group = known?.groups.find(
    (g) =>
      g.members.length === ids.length &&
      g.members.every((id) => ids.includes(id)),
  );
  return group
    ? group.label
    : ids.map((id) => machineLabel(id, known)).join(' and ');
}

function copyReading(
  state: DeckState,
  repo: string,
  known?: Fleet,
): { form: StateForm; text: string; size: number; place: string } | null {
  const job = state.downloads.find(
    (d) => d.repo === repo && Object.hasOwn(COPY_WORDS, d.status),
  );
  if (job) {
    const text =
      COPY_WORDS[job.status] + ' ' + placeLabel(job.destinations, known);
    return {
      form: job.status === 'paused' ? 'idle' : 'changing',
      text,
      size: job.total,
      place: text,
    };
  }
  const copies = state.artifacts.filter((a) => a.repo === repo);
  if (!copies.length) return null;
  const place = placeLabel(
    [...new Set(copies.flatMap((a) => a.destinations))],
    known,
  );
  return { form: 'live', text: 'On ' + place, size: copies[0].total, place };
}

function sizeText(sizes: number[] | undefined, copy: number | undefined) {
  if (sizes?.length) {
    const low = Math.min(...sizes),
      high = Math.max(...sizes);
    return low === high ? bytes(low) : bytes(low) + ' to ' + bytes(high);
  }
  return copy == null ? null : bytes(copy);
}

function orderOptions(options: DownloadOption[]) {
  const first = new Map<string, number>();
  options.forEach((o, index) => {
    const base = o.id.split(VISION)[0];
    if (!first.has(base)) first.set(base, index);
  });
  const rank = (o: DownloadOption) => first.get(o.id.split(VISION)[0]) ?? 0;
  return [...options].sort((a, b) => rank(a) - rank(b) || a.size - b.size);
}

function optionText(option: DownloadOption) {
  const projector = option.id.split(VISION)[1];
  const files =
    option.fileCount + (option.fileCount === 1 ? ' file' : ' files');
  if (projector)
    return {
      title: option.label.split(' + ')[0].replace(SHARD, '$1'),
      detail:
        'With vision projector ' + projector.split('/').at(-1) + ', ' + files,
    };
  if (option.id === 'snapshot')
    return {
      title: formatLabel(option.format) + ' snapshot',
      detail: 'Weights, tokenizer and configuration, ' + files,
    };
  return { title: option.label.replace(SHARD, '$1'), detail: files };
}

function available(machine: FleetMachine) {
  return machine.disk ? machine.disk.free - machine.disk.reserved : 0;
}

function powerReading(machine: FleetMachine): {
  form: StateForm;
  text: string;
} {
  if (machine.disk?.online) return { form: 'live', text: '' };
  const power = machine.telemetry?.power?.state;
  if (power === 'asleep') return { form: 'idle', text: 'Asleep' };
  if (power === 'sleeping') return { form: 'changing', text: 'Going to sleep' };
  if (power === 'waking') return { form: 'changing', text: 'Waking up' };
  return { form: 'unavailable', text: 'Offline' };
}

function destinationDetail(machines: FleetMachine[], format?: string) {
  if (machines.length > 1)
    return 'Each keeps a copy, which two-machine profiles need.';
  const [machine] = machines;
  if (!machine) return '';
  if (!machine.standalone)
    return machine.group
      ? 'Stores copies for two-machine models only.'
      : 'Stores copies only. It runs no profiles by itself.';
  const runs = (engines: string, mismatch: boolean) =>
    'Runs ' +
    engines +
    ' profiles.' +
    (format && mismatch
      ? ' ' + formatLabel(format) + ' files stored there are storage only.'
      : '');
  if (machine.kind === 'dgx-spark')
    return runs('llama.cpp and vLLM', format === 'mlx' || format === 'ninfer');
  const engines = machine.telemetry?.engines;
  if (!engines?.length)
    return machine.kind === 'mac-studio' ? runs('MLX', format !== 'mlx') : '';
  return runs(
    engines.map(engineLabel).join(' and '),
    !!format && !engines.includes(engineFor(format)),
  );
}

function heldNote(state: DeckState, machines: FleetMachine[], known?: Fleet) {
  return (state.lanes || [])
    .filter(
      (lane) =>
        lane.held &&
        lane.machines.some((id) => machines.some((m) => m.id === id)),
    )
    .map((lane) => {
      const model = state.models.find((m) => m.id === lane.model);
      const name = model ? modelTitle(model, known) : 'a model';
      const place = laneLabel(lane, known);
      if (lane.operation === 'load') return place + ' is loading ' + name + '.';
      if (lane.operation === 'unload')
        return place + ' is unloading ' + name + '.';
      return place + ' is busy with a control operation.';
    })
    .join(' ');
}

function offlineReason(machines: FleetMachine[]) {
  const names = machines.map((m) => m.label).join(' and ');
  const plural = machines.length > 1;
  const power = machines.map((m) => m.telemetry?.power?.state);
  if (power.every((s) => s === 'waking'))
    return (
      names +
      (plural ? ' are' : ' is') +
      ' waking up. The download can start once ' +
      (plural ? 'they are' : 'it is') +
      ' online.'
    );
  if (power.every((s) => s === 'asleep' || s === 'sleeping'))
    return (
      names +
      (plural ? ' are asleep. Wake them' : ' is asleep. Wake it') +
      ' in Machines or choose another destination.'
    );
  return (
    names +
    (plural ? ' are' : ' is') +
    ' offline. Choose another destination, or retry when ' +
    (plural ? 'they are' : 'it is') +
    ' back.'
  );
}

function AccessNote({
  hasToken,
  explained = false,
  onOpenSettings,
}: {
  hasToken: boolean;
  explained?: boolean;
  onOpenSettings?: () => void;
}) {
  const text = !explained
    ? 'This model is gated and no Hugging Face read token is saved. Add one in Settings and accept the model’s access terms on Hugging Face.'
    : hasToken
      ? 'A read token is saved. If it has expired, replace it in Settings.'
      : 'No Hugging Face read token is saved yet.';
  return (
    <div className="discover-access">
      <LockKeyhole />
      <p>{text}</p>
      {onOpenSettings && (
        <Button variant="outline" onClick={onOpenSettings}>
          Open settings
        </Button>
      )}
    </div>
  );
}

function FormatChoice({
  value,
  options,
  onChange,
}: {
  value: string;
  options: { value: string; label: string; short: string }[];
  onChange: (value: string) => void;
}) {
  return (
    <RadioGroup
      aria-label="Model format"
      className="segmented"
      value={value}
      onValueChange={(next: string) => onChange(next)}
    >
      {options.map((o) => (
        <Radio.Root
          key={o.value}
          value={o.value}
          className="segmented-option"
          title={o.label}
          render={plainButton}
          nativeButton
        >
          {o.short}
        </Radio.Root>
      ))}
    </RadioGroup>
  );
}

export function Discover({
  state,
  onDownload,
  notify,
  onOpenSettings,
}: {
  state: DeckState | null;
  onDownload: () => void;
  notify: (text: string, tone?: 'success' | 'failure') => void;
  onOpenSettings?: () => void;
}) {
  const appName = useProductName();
  const wide = useMediaQuery(SPLIT_QUERY);
  const [query, setQuery] = useState(''),
    [searched, setSearched] = useState(''),
    [format, setFormat] = useState('gguf'),
    [results, setResults] = useState<HubModel[]>([]),
    [loading, setLoading] = useState(false),
    [error, setError] = useState(''),
    [sizes, setSizes] = useState<Record<string, number[]>>({});
  const [repo, setRepo] = useState<Repository | null>(null),
    [repoId, setRepoId] = useState(''),
    [repoLoading, setRepoLoading] = useState(false),
    [repoError, setRepoError] = useState(''),
    [downloadError, setDownloadError] = useState(''),
    [option, setOption] = useState(''),
    [target, setTarget] = useState('head'),
    [starting, setStarting] = useState(false);
  const searchRef = useRef(0),
    repoRef = useRef(0);
  async function search(q = query, f = format) {
    const sequence = ++searchRef.current;
    setLoading(true);
    setError('');
    try {
      const data = await deckApi<{ models: HubModel[] }>(
        'hub/search?q=' + encodeURIComponent(q) + '&format=' + f,
      );
      if (sequence !== searchRef.current) return;
      setResults(data.models);
      setSearched(q.trim());
      if (namesRepository(q) && data.models.length === 1)
        void inspect(data.models[0].id);
    } catch (e) {
      if (sequence === searchRef.current) {
        setError((e as Error).message);
        setSearched(q.trim());
      }
    } finally {
      if (sequence === searchRef.current) setLoading(false);
    }
  }
  async function inspect(id: string) {
    const sequence = ++repoRef.current;
    setRepoId(id);
    setRepo(null);
    setRepoError('');
    setDownloadError('');
    setRepoLoading(true);
    try {
      const result = await deckApi<Repository>(
        'hub/repository?repo=' + encodeURIComponent(id),
      );
      if (sequence === repoRef.current) {
        setRepo(result);
        setOption(result.options[0]?.id || '');
        setSizes((current) => ({
          ...current,
          [id]: result.options.map((o) => o.size),
        }));
      }
    } catch (e) {
      if (sequence === repoRef.current) setRepoError((e as Error).message);
    } finally {
      if (sequence === repoRef.current) setRepoLoading(false);
    }
  }
  function closePane() {
    repoRef.current++;
    setRepoId('');
  }
  function openSettings() {
    closePane();
    onOpenSettings?.();
  }
  const searchAgain = useEffectEvent(() => void search(searched, format));
  useEffect(() => {
    if (state?.online) searchAgain();
    return () => {
      searchRef.current += 1;
    };
  }, [state?.online]);
  useEffect(() => {
    const context = (
      document as unknown as {
        modelContext?: {
          registerTool: (tool: unknown, options: unknown) => Promise<void>;
        };
      }
    ).modelContext;
    if (!context?.registerTool) return;
    const controller = new AbortController();
    void Promise.resolve(
      context.registerTool(
        {
          name: 'search_model_deck',
          title: 'Search models',
          description:
            'Search Hugging Face and display matching models in Model Deck. Does not download or load a model.',
          inputSchema: {
            type: 'object',
            properties: { query: { type: 'string', maxLength: 300 } },
            required: ['query'],
            additionalProperties: false,
          },
          annotations: { readOnlyHint: true, untrustedContentHint: true },
          async execute(input: unknown) {
            if (
              !input ||
              typeof input !== 'object' ||
              typeof (input as { query?: unknown }).query !== 'string'
            )
              throw new Error('query must be a string');
            const q = (input as { query: string }).query;
            if (q.length > 300) throw new Error('query is too long');
            const sequence = ++searchRef.current;
            setQuery(q);
            setError('');
            setLoading(false);
            const data = await deckApi<{ models: HubModel[] }>(
              'hub/search?q=' + encodeURIComponent(q) + '&format=' + format,
            );
            if (sequence === searchRef.current) {
              setResults(data.models);
              setSearched(q.trim());
            }
            return {
              models: data.models.map((m) => ({
                id: m.id,
                formats: m.formats,
              })),
            };
          },
        },
        { signal: controller.signal },
      ),
    ).catch(() => {});
    return () => controller.abort();
  }, [format]);
  const selected = repo?.options.find((o) => o.id === option);
  const options = repo ? orderOptions(repo.options) : [];
  const paired = options.some((o) => o.id.includes(VISION));
  const known = state ? fleet(state) : undefined;
  const macs = known?.machines.filter((m) => m.kind === 'mac-studio') || [];
  const macName = macs.length === 1 ? 'the ' + macs[0].label : 'Mac';
  const formatOptions = FORMATS.map((f) => ({
    ...f,
    label: formatWords(f.value, macName),
  }));
  const stores = known?.machines.filter((m) => m.disk) || [];
  const storedMacs = stores.filter((m) => m.kind === 'mac-studio');
  // An offline Mac stays the MLX default so the owner is told to wake it.
  const macDefault = (storedMacs.find((m) => m.online) || storedMacs[0])?.id;
  const selectedFormat = selected?.format;
  const ninferDefault = stores.find((m) =>
    m.telemetry?.engines?.includes('ninfer'),
  )?.id;
  useEffect(() => {
    if (!selectedFormat) return;
    setTarget(
      selectedFormat === 'ninfer' && ninferDefault
        ? ninferDefault
        : selectedFormat === 'mlx' && macDefault
          ? macDefault
          : 'head',
    );
  }, [repo, selectedFormat, macDefault, ninferDefault]);
  const pair = known?.groups.find((g) =>
    g.members.every((id) => stores.some((m) => m.id === id)),
  );
  const targets = stores.flatMap((m) => [
    { value: m.id, label: m.label, machines: [m] },
    ...(pair && m.id === pair.members.at(-1)
      ? [
          {
            value: 'both',
            label: destinationLabel(pair.members, known),
            machines: stores.filter((s) => pair.members.includes(s.id)),
          },
        ]
      : []),
  ]);
  const chosen = targets.find((t) => t.value === target);
  const offline = (chosen?.machines || []).filter((m) => !m.disk?.online);
  const held = state ? heldNote(state, stores, known) : '';
  const gatedWithoutToken =
    !!repo?.summary.gated && !!state && !state.hasHubToken;
  function blocked(): { text: string; tone?: 'error' } | null {
    if (!state)
      return {
        text: `Destinations appear once ${appName} reaches your machines.`,
      };
    if (gatedWithoutToken)
      return {
        text: 'Save a Hugging Face read token in Settings to download this gated model.',
      };
    if (state.locked)
      return {
        text:
          (state.lockReason || 'Model controls are paused.') +
          ' Downloads can start once that clears.',
      };
    if (!chosen) return { text: 'Choose a destination for these files.' };
    if (offline.length) return { text: offlineReason(offline), tone: 'error' };
    const short =
      selected &&
      chosen.machines.find((m) => available(m) - selected.size < RESERVE);
    if (short && selected)
      return {
        text:
          short.label +
          ' has ' +
          bytes(available(short)) +
          ' available. This download needs ' +
          bytes(selected.size) +
          ' plus the 8 GiB reserve.',
        tone: 'error',
      };
    return null;
  }
  const reason = blocked();
  async function download() {
    if (!repo || !selected) return;
    setStarting(true);
    setDownloadError('');
    try {
      await deckApi('downloads', 'POST', {
        repo: repo.repo,
        revision: repo.revision,
        option: selected.id,
        destination: target,
      });
      notify(
        'Download added. Its progress is saved on your machines.',
        'success',
      );
      onDownload();
      closePane();
    } catch (e) {
      setDownloadError((e as Error).message);
    } finally {
      setStarting(false);
    }
  }
  const listed = !error && results.length > 0;
  const repoName = repoId.split('/').slice(1).join('/') || 'Model files';
  const repoCreator = repoId.split('/')[0];
  const repoCopy = repo && state ? copyReading(state, repo.repo, known) : null;
  const hubLink = repoId ? (
    <a
      className="repo-link"
      href={'https://huggingface.co/' + repoId}
      target="_blank"
      rel="noreferrer"
    >
      Open on Hugging Face
      <ArrowUpRight size={14} />
    </a>
  ) : null;
  const repoBody = repoLoading ? (
    <Busy label="Inspecting files and checksums" />
  ) : repoError ? (
    <>
      <ErrorBox message={repoError} retry={() => void inspect(repoId)} />
      {needsAccess(repoError) && state && (
        <AccessNote
          hasToken={state.hasHubToken}
          explained
          onOpenSettings={onOpenSettings && openSettings}
        />
      )}
    </>
  ) : (
    repo && (
      <>
        <div className="repo-facts">
          <InstrumentRow
            title="Revision"
            value={<code>{repo.revision.slice(0, 8)}</code>}
          />
          <InstrumentRow title="License" value={repo.summary.license || '—'} />
          <InstrumentRow
            title="Access"
            value={
              !repo.summary.gated
                ? 'Public'
                : state?.hasHubToken
                  ? 'Gated, uses your saved token'
                  : 'Gated, no token saved'
            }
          />
          <InstrumentRow
            title="Already on"
            value={
              repoCopy ? (
                <>
                  <StateMark form={repoCopy.form} />
                  {repoCopy.place}
                </>
              ) : (
                'Nowhere yet'
              )
            }
          />
        </div>
        {gatedWithoutToken && (
          <AccessNote
            hasToken={false}
            onOpenSettings={onOpenSettings && openSettings}
          />
        )}
        {options.length ? (
          <>
            <fieldset className="repo-choice">
              <legend>
                Files
                <span>
                  {options.length} {options.length === 1 ? 'choice' : 'choices'}
                </span>
              </legend>
              {paired && (
                <p className="repo-note">
                  A choice with a vision projector lets the model read images in
                  chat. Without one it reads text only.
                </p>
              )}
              <div className="repo-group">
                {options.map((o) => {
                  const text = optionText(o);
                  return (
                    <label className="repo-option" key={o.id}>
                      <input
                        type="radio"
                        name="repo-files"
                        value={o.id}
                        checked={o.id === option}
                        onChange={() => setOption(o.id)}
                      />
                      <span className="repo-radio" />
                      <span className="repo-option-text">
                        <strong>{text.title}</strong>
                        <span>{text.detail}</span>
                      </span>
                      <span className="repo-option-value">{bytes(o.size)}</span>
                    </label>
                  );
                })}
              </div>
            </fieldset>
            <fieldset className="repo-choice">
              <legend>Destination</legend>
              {held && <p className="repo-note">{held}</p>}
              {targets.length ? (
                <div className="repo-group">
                  {targets.map((t) => {
                    const down = t.machines.find((m) => !m.disk?.online);
                    const mark = down ? powerReading(down).form : 'live';
                    return (
                      <label className="repo-option" key={t.value}>
                        <input
                          type="radio"
                          name="repo-destination"
                          value={t.value}
                          checked={t.value === target}
                          onChange={() => setTarget(t.value)}
                        />
                        <span className="repo-radio" />
                        <span className="repo-option-text">
                          <strong>
                            <StateMark form={mark} />
                            {t.label}
                          </strong>
                          <span>
                            {destinationDetail(t.machines, selectedFormat)}
                          </span>
                        </span>
                        <span className="repo-option-value">
                          {t.machines.map((m) => (
                            <span key={m.id}>
                              {m.disk?.online
                                ? bytes(available(m)) +
                                  (t.machines.length > 1
                                    ? ' on ' + m.label
                                    : ' free')
                                : t.machines.length > 1
                                  ? m.label +
                                    ' ' +
                                    powerReading(m).text.toLowerCase()
                                  : powerReading(m).text}
                            </span>
                          ))}
                        </span>
                      </label>
                    );
                  })}
                </div>
              ) : (
                <p className="repo-note">
                  No machine reports a disk yet. Destinations appear once{' '}
                  {appName} reads your machines’ storage.
                </p>
              )}
            </fieldset>
          </>
        ) : (
          <EmptyView
            icon={<FileText size={28} />}
            title="No supported model files"
            description="Choose GGUF weights, an official NInfer artifact, an MLX snapshot, or safetensors with config.json."
          />
        )}
      </>
    )
  );
  const repoFooter =
    repo && !repoLoading && !repoError && options.length > 0 ? (
      <>
        {downloadError && (
          <ErrorBox message={downloadError} retry={() => void download()} />
        )}
        <div className="repo-download">
          <p className="repo-summary" data-tone={reason?.tone}>
            {reason
              ? reason.text
              : selected && chosen
                ? bytes(selected.size) +
                  ' in ' +
                  selected.fileCount +
                  (selected.fileCount === 1 ? ' file' : ' files') +
                  ' to ' +
                  chosen.label +
                  '.'
                : 'Choose the files to download.'}
          </p>
          <Button
            className="repo-download-button"
            onClick={() => void download()}
            disabled={starting || !!reason || !selected}
          >
            <ArrowDownToLine size={16} />
            {starting ? 'Adding download…' : 'Download'}
          </Button>
        </div>
        <p className="repo-note">
          Files are verified against the pinned revision before they appear in
          Library. 8 GiB of disk stays reserved.
        </p>
      </>
    ) : null;
  return (
    <div className="page-body discover-page">
      <div className="page-heading discover-heading">
        <h1>Discover</h1>
        <p className="muted">Search Hugging Face or paste a repository URL.</p>
      </div>
      <div className="discover-search">
        <form
          className="searchbar"
          onSubmit={(e) => {
            e.preventDefault();
            void search();
          }}
        >
          <div className="discover-field">
            <Search />
            <Input
              aria-label="Search Hugging Face"
              maxLength={300}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Model, creator or URL"
              enterKeyHint="search"
              autoComplete="off"
              spellCheck={false}
            />
          </div>
          <FormatChoice
            value={format}
            options={formatOptions}
            onChange={(value) => {
              setFormat(value);
              void search(query, value);
            }}
          />
          <Button
            type="submit"
            variant="secondary"
            className="discover-search-button"
            disabled={loading || !state}
          >
            <Search className="discover-search-icon" />
            <span className="discover-search-label">Search</span>
          </Button>
        </form>
      </div>
      <div className="discover-split">
        <section
          className="discover-results"
          aria-labelledby="discover-results-title"
        >
          <div className="discover-head">
            <div className="discover-title">
              <h2 id="discover-results-title">
                {searched ? 'Search results' : 'Popular models'}
              </h2>
              {listed && (
                <span className="discover-count">
                  {results.length} {results.length === 1 ? 'model' : 'models'},{' '}
                  {formatWords(format, macName)}
                </span>
              )}
              {loading && results.length > 0 && (
                <span className="discover-searching">
                  <LoaderCircle size={14} className="spin" />
                  Searching Hugging Face
                </span>
              )}
            </div>
            {listed && (
              <>
                <span className="discover-col" aria-hidden="true">
                  Size
                </span>
                <span className="discover-col" aria-hidden="true">
                  Downloads
                </span>
                <span />
              </>
            )}
          </div>
          {error ? (
            <div className="discover-error">
              <ErrorBox message={error} retry={() => void search()} />
              {needsAccess(error) && state && (
                <AccessNote
                  hasToken={state.hasHubToken}
                  explained
                  onOpenSettings={onOpenSettings}
                />
              )}
            </div>
          ) : loading && results.length === 0 ? (
            <Busy label="Searching Hugging Face" />
          ) : results.length === 0 ? (
            state?.online ? (
              <EmptyView
                icon={<Search size={30} />}
                title="No models found"
                description="Try a shorter model name, a creator, or a repository URL."
              >
                {searched && (
                  <Button
                    variant="outline"
                    onClick={() => {
                      setQuery('');
                      void search('', format);
                    }}
                  >
                    Show popular models
                  </Button>
                )}
              </EmptyView>
            ) : (
              <EmptyView
                icon={<Search size={30} />}
                title="Waiting for your machines"
                description={`Search opens when ${appName} reaches your machines. Popular models on Hugging Face load here first.`}
              />
            )
          ) : (
            <ul className="hub-results" aria-busy={loading}>
              {results.map((m) => {
                const [creator, ...name] = m.id.split('/');
                const copy = state ? copyReading(state, m.id, known) : null;
                const size = sizeText(sizes[m.id], copy?.size);
                const chosenRow = m.id === repoId;
                return (
                  <li key={m.id}>
                    <button
                      type="button"
                      className="hub-row"
                      aria-pressed={chosenRow}
                      onClick={() => {
                        if (!chosenRow || repoError) void inspect(m.id);
                      }}
                    >
                      <span className="hub-name">
                        <strong>{name.join('/') || m.id}</strong>
                        <span className="hub-meta">
                          <span>
                            {creator}
                            {m.pipeline
                              ? ', ' + m.pipeline.replaceAll('-', ' ')
                              : ''}
                            {format === 'all' && m.formats.length
                              ? ', ' + m.formats.map(formatLabel).join(', ')
                              : ''}
                          </span>
                          {copy && (
                            <span className="hub-status">
                              <StateMark form={copy.form} />
                              {copy.text}
                            </span>
                          )}
                          {m.gated && (
                            <span className="hub-status">
                              <LockKeyhole />
                              {state?.hasHubToken
                                ? 'Access required'
                                : 'Access required, no token saved'}
                            </span>
                          )}
                        </span>
                      </span>
                      <span className="hub-facts">
                        <span
                          className="hub-size"
                          data-missing={!size || undefined}
                        >
                          {size || '—'}
                        </span>
                        <span
                          className="hub-popularity"
                          data-missing={m.downloads == null || undefined}
                        >
                          {m.downloads == null ? (
                            '—'
                          ) : (
                            <>
                              {tokens(m.downloads)}
                              <span className="hub-unit"> downloads</span>
                              {m.likes != null && (
                                <small>{tokens(m.likes)} likes</small>
                              )}
                            </>
                          )}
                        </span>
                      </span>
                      <ChevronRight className="hub-chevron" />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
        <aside className="repo-pane" aria-label="Model files">
          {wide !== false &&
            (repoId ? (
              <>
                <div className="repo-head">
                  <h2>{repoName}</h2>
                  <p>{repoCreator}</p>
                  {hubLink}
                </div>
                <div className="repo-body">{repoBody}</div>
                {repoFooter && <div className="repo-footer">{repoFooter}</div>}
              </>
            ) : (
              <div className="repo-pane-empty">
                <h2>No model chosen</h2>
                <p>
                  Pick a model from the list to see its files, choose the
                  machine that keeps them, and start the download.
                </p>
              </div>
            ))}
        </aside>
      </div>
      <Sheet
        open={!!repoId && wide === false}
        onOpenChange={(open) => {
          if (!open) closePane();
        }}
      >
        <SheetContent className="repo-sheet">
          <SheetHeader className="repo-head">
            <SheetTitle>{repoName}</SheetTitle>
            <SheetDescription>{repoCreator}</SheetDescription>
            {hubLink}
          </SheetHeader>
          <div className="repo-body">{repoBody}</div>
          {repoFooter && (
            <SheetFooter className="repo-footer">{repoFooter}</SheetFooter>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}
