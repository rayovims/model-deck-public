'use client';
/* oxlint-disable next/no-img-element -- Images use the authenticated owner proxy. */
import { useCallback, useEffect, useRef, useState } from 'react';
import { prepareImage } from '@/lib/chat-media';
import type { ChatImage } from '@/lib/deck-types';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Textarea } from './ui/textarea';
import { Busy, Choice, ErrorBox } from './deck-controls';
import { InstrumentRow, StateMark } from './instruments';
import { bytes, deckApi, labelStatus } from '@/lib/deck-api';
import { fleet, machineLabel } from '@/lib/machines';
import type { DeckState } from '@/lib/deck-types';
import type { ConfirmAction } from './library';
import {
  imageUrl,
  type ImageIndex,
  type ImageInstance,
} from '@/lib/image-generation';

export function ImageGeneration({
  state,
  confirm,
}: {
  state: DeckState;
  confirm: (action: ConfirmAction) => void;
}) {
  const [index, setIndex] = useState<ImageIndex>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [preparingImage, setPreparingImage] = useState(false);
  const imageAttempt = useRef(0);
  const startingImageInput = useRef<HTMLInputElement>(null);
  const [instanceId, setInstanceId] = useState('');
  const [model, setModel] = useState('');
  const [kind, setKind] = useState('image');
  const [frames, setFrames] = useState('73');
  const [startingImage, setStartingImage] = useState<ChatImage>();
  const [prompt, setPrompt] = useState('');
  const [negative, setNegative] = useState('');
  const [size, setSize] = useState('1024');
  const [seed, setSeed] = useState('');
  const mounted = useRef(true);
  const reading = useRef(false);
  const known = fleet(state);
  const failedRead = useRef(false);
  const refresh = useCallback(async () => {
    if (reading.current) return;
    reading.current = true;
    try {
      const answer = await deckApi<ImageIndex>('images');
      if (mounted.current) {
        setIndex(answer);
        // Only a failed refresh is cleared here; a failed Generate stays.
        if (failedRead.current) setError('');
        failedRead.current = false;
      }
    } catch (e) {
      if (mounted.current) {
        failedRead.current = true;
        setError((e as Error).message);
      }
    } finally {
      reading.current = false;
    }
  }, []);
  useEffect(() => {
    mounted.current = true;
    void refresh();
    const timer = setInterval(() => {
      if (!document.hidden) void refresh();
    }, 5000);
    return () => {
      mounted.current = false;
      clearInterval(timer);
    };
  }, [refresh]);
  const selected =
    index?.instances.find((i) => i.id === instanceId) ??
    index?.instances.find((i) => i.online) ??
    index?.instances[0];
  const models = (selected?.models ?? []).filter((m) => m.kind === kind);
  const choices = models.map((m) => ({ value: m.id, label: m.name }));
  const chosen = choices.some((c) => c.value === model)
    ? model
    : (choices[0]?.value ?? '');
  const selectedModel = models.find((m) => m.id === chosen);
  async function control(instance: ImageInstance, action: string) {
    setBusy(true);
    try {
      await deckApi(`images/instances/${instance.id}/${action}`, 'POST', {});
      await refresh();
    } finally {
      setBusy(false);
    }
  }
  function ask(instance: ImageInstance, action: 'start' | 'stop' | 'free') {
    const verb =
      action === 'free'
        ? 'Unload ComfyUI models'
        : action === 'start'
          ? 'Start ComfyUI'
          : 'Stop ComfyUI';
    confirm({
      title: verb,
      cancel: 'Cancel',
      label: verb,
      description: `${verb} for ${instance.name} on ${machineLabel(instance.machine, known)}. ${action === 'free' ? 'ComfyUI will release its cached models when it handles the request. Refresh to check memory.' : action === 'stop' ? 'The instance must have no running or queued work.' : 'This uses the service command configured by the owner.'}`,
      action: () => control(instance, action),
    });
  }
  async function generate() {
    if (!selected) return;
    setBusy(true);
    setError('');
    try {
      await deckApi('images/jobs', 'POST', {
        instance: selected.id,
        model: chosen,
        ...(kind === 'video' ? { frames: Number(frames) } : {}),
        ...(selectedModel?.acceptsImage && startingImage
          ? { image: startingImage }
          : {}),
        prompt,
        negative,
        width: Number(size),
        height: kind === 'video' && size === '768' ? 512 : Number(size),
        steps: 20,
        ...(seed.trim() ? { seed: Number(seed) } : {}),
      });
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="images-page">
      <header className="images-heading">
        <h1>Create</h1>
        <p>Images and silent videos on your machines.</p>
      </header>
      {error && <ErrorBox message={error} retry={() => void refresh()} />}
      {!index ? (
        !error && <Busy label="Detecting ComfyUI instances" />
      ) : (
        <div className="images-layout">
          <div className="images-creative-workspace">
            <form
              className="images-form"
              onSubmit={(e) => {
                e.preventDefault();
                void generate();
              }}
            >
              <h2>Create {kind === 'video' ? 'a video' : 'an image'}</h2>
              <Choice
                label="Create"
                value={kind}
                onChange={(v) => {
                  setKind(v);
                  setModel('');
                  setSize(v === 'video' ? '768' : '1024');
                }}
                options={[
                  { value: 'image', label: 'Image' },
                  { value: 'video', label: 'Video' },
                ]}
              />
              <Choice
                label="Instance"
                value={selected?.id ?? ''}
                onChange={(v) => {
                  setInstanceId(v);
                  setModel('');
                }}
                options={index.instances.map((i) => ({
                  value: i.id,
                  label: `${machineLabel(i.machine, known)} — ${i.name}`,
                }))}
              />
              <Choice
                label="Model"
                value={chosen}
                onChange={setModel}
                options={choices}
                disabled={!choices.length}
              />
              {!choices.length && (
                <p>
                  No supported {kind} models are available here. Start an
                  instance with an SD / SDXL image model or LTX 2 video model
                  and its text encoder, then refresh.
                </p>
              )}
              <label htmlFor="image-prompt">Prompt</label>
              <Textarea
                id="image-prompt"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder={
                  kind === 'video'
                    ? 'Describe the scene and motion'
                    : 'Describe the image'
                }
                maxLength={8000}
                required
                rows={4}
              />
              <label htmlFor="image-negative">Negative prompt</label>
              <Input
                id="image-negative"
                value={negative}
                onChange={(e) => setNegative(e.target.value)}
                maxLength={8000}
                placeholder="Optional details to avoid"
              />
              {kind === 'video' && (
                <Choice
                  label="Duration"
                  value={frames}
                  onChange={setFrames}
                  options={[
                    { value: '49', label: '2 seconds' },
                    { value: '73', label: '3 seconds' },
                    { value: '121', label: '5 seconds' },
                  ]}
                />
              )}
              {selectedModel?.acceptsImage && (
                <div>
                  <label htmlFor="generation-starting-image">
                    Starting image (optional)
                  </label>
                  <Input
                    id="generation-starting-image"
                    ref={startingImageInput}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    onChange={async (e) => {
                      const file = e.target.files?.[0];
                      const attempt = ++imageAttempt.current;
                      setStartingImage(undefined);
                      setPreparingImage(!!file);
                      if (file)
                        try {
                          const prepared = await prepareImage(file);
                          if (attempt === imageAttempt.current)
                            setStartingImage(prepared);
                        } catch (e) {
                          if (attempt === imageAttempt.current) {
                            if (startingImageInput.current)
                              startingImageInput.current.value = '';
                            setError((e as Error).message);
                          }
                        } finally {
                          if (attempt === imageAttempt.current)
                            setPreparingImage(false);
                        }
                    }}
                  />
                  {startingImage && (
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() => {
                        setStartingImage(undefined);
                        if (startingImageInput.current)
                          startingImageInput.current.value = '';
                      }}
                    >
                      Remove starting image
                    </Button>
                  )}
                </div>
              )}
              <div className="images-options">
                <label>
                  Size
                  <Choice
                    label="Size"
                    value={size}
                    onChange={setSize}
                    options={(kind === 'video'
                      ? ['512', '768']
                      : ['512', '768', '1024']
                    ).map((v) => ({
                      value: v,
                      label: `${v} × ${kind === 'video' && v === '768' ? '512' : v}`,
                    }))}
                  />
                </label>
                <label>
                  Seed
                  <Input
                    aria-label="Seed"
                    value={seed}
                    onChange={(e) => setSeed(e.target.value)}
                    type="number"
                    min={0}
                    max={4294967295}
                    step={1}
                    placeholder="Random"
                  />
                </label>
              </div>
              <Button
                type="submit"
                disabled={
                  busy ||
                  preparingImage ||
                  !!error ||
                  state.locked ||
                  !selected?.online ||
                  !chosen ||
                  !prompt.trim()
                }
              >
                {busy ? 'Working' : `Generate ${kind}`}
              </Button>
              <p>
                Models already in memory stay loaded. Generation may need you to
                unload other models first.
              </p>
            </form>
            <section className="images-history" aria-label="Generation history">
              <h2>Generation history</h2>
              {!index.jobs.length && (
                <p>
                  Nothing generated yet. Select a model and describe what to
                  create.
                </p>
              )}
              {index.jobs.map((job) => (
                <article key={job.id} className="image-job">
                  <p>
                    <StateMark
                      form={
                        ['queued', 'running', 'submitting'].includes(job.status)
                          ? 'changing'
                          : job.status === 'completed'
                            ? 'live'
                            : 'unavailable'
                      }
                    />
                    {job.status === 'unknown'
                      ? 'Status unknown'
                      : labelStatus(job.status)}{' '}
                    on {machineLabel(job.machine, known)}
                  </p>
                  <p>{job.prompt}</p>
                  <InstrumentRow title="Seed" value={String(job.seed)} />
                  {job.error && <output>{job.error}</output>}
                  <div className="image-results">
                    {(
                      job.media ??
                      job.images.map((path) => ({
                        path,
                        kind: 'image' as const,
                      }))
                    ).map((media, n) => (
                      <ImagePreview
                        key={media.path}
                        path={media.path}
                        kind={media.kind}
                        prompt={job.prompt}
                        number={n + 1}
                      />
                    ))}
                  </div>
                </article>
              ))}
            </section>
          </div>
          <aside className="images-instances" aria-label="ComfyUI instances">
            <h2>ComfyUI instances</h2>
            <p>
              Discovery checks known GPU machines on ports 8188 and 8189. Other
              ports and service controls come from server configuration.
            </p>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => void refresh()}
            >
              Refresh instances
            </Button>
            {(index.storage ?? []).map((disk) => (
              <section className="image-instance" key={disk.id}>
                <h3>Storage on {machineLabel(disk.machine, known)}</h3>
                {disk.groups.map((group) => (
                  <InstrumentRow
                    key={group.name}
                    title={group.name}
                    value={`${bytes(group.bytes)} in ${group.files} files`}
                  />
                ))}
                <p>
                  File sizes measured{' '}
                  {new Date(disk.checkedAt * 1000).toLocaleTimeString()}. Shared
                  folders appear once. Nested links are excluded.
                </p>
                {disk.problem && <output>{disk.problem}</output>}
              </section>
            ))}
            {index.instances.map((instance) => (
              <section className="image-instance" key={instance.id}>
                <h3>{machineLabel(instance.machine, known)}</h3>
                <p>{instance.name}</p>
                <p>
                  <StateMark
                    form={
                      !instance.online
                        ? 'unavailable'
                        : instance.running
                          ? 'live'
                          : 'idle'
                    }
                  />
                  {instance.online
                    ? `${instance.running} running, ${instance.queued} queued`
                    : 'Unreachable'}
                </p>
                {instance.problem && <p>{instance.problem}</p>}
                {instance.devices.map((device, n) => (
                  <div key={n}>
                    <p>{device.name}</p>
                    <InstrumentRow
                      title="Device memory free"
                      value={bytes(device.vram_free)}
                    />
                    <InstrumentRow
                      title="ComfyUI PyTorch reserved"
                      value={bytes(device.torch_vram_total)}
                    />
                  </div>
                ))}
                {instance.online && (
                  <p>
                    Reserved memory can include cached models while the queue is
                    empty. Device memory includes other processes; these figures
                    are not added together.
                  </p>
                )}
                <div className="images-actions">
                  {!instance.online && instance.canStart && (
                    <Button
                      disabled={busy || state.locked}
                      onClick={() => ask(instance, 'start')}
                    >
                      Start ComfyUI
                    </Button>
                  )}
                  {instance.online && (
                    <Button
                      variant="outline"
                      disabled={
                        busy ||
                        state.locked ||
                        !!instance.running ||
                        !!instance.queued
                      }
                      onClick={() => ask(instance, 'free')}
                    >
                      Unload ComfyUI models
                    </Button>
                  )}
                  {instance.online && instance.canStop && (
                    <Button
                      variant="outline"
                      disabled={
                        busy ||
                        state.locked ||
                        !!instance.running ||
                        !!instance.queued
                      }
                      onClick={() => ask(instance, 'stop')}
                    >
                      Stop ComfyUI
                    </Button>
                  )}
                </div>
                {!instance.canStart && !instance.canStop && (
                  <p>Service controls are not configured for this endpoint.</p>
                )}
              </section>
            ))}
          </aside>
        </div>
      )}
    </div>
  );
}

/* oxlint-disable jsx-a11y/media-has-caption -- Generated videos have no supplied caption track. */
function ImagePreview({
  path,
  prompt,
  number,
  kind,
}: {
  path: string;
  prompt: string;
  number: number;
  kind: 'image' | 'video';
}) {
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const url = imageUrl(path);
  if (!url) return null;
  return failed ? (
    <ErrorBox
      message="This media could not be loaded. Check that ComfyUI is reachable and its output still exists."
      retry={() => {
        setFailed(false);
        setAttempt((n) => n + 1);
      }}
    />
  ) : kind === 'video' ? (
    <video
      key={attempt}
      controls
      playsInline
      preload="metadata"
      src={`${url}?attempt=${attempt}`}
      aria-label={`Generated video ${number}`}
      onError={() => setFailed(true)}
    />
  ) : (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      aria-label={`Open generated image ${number}`}
    >
      <img
        src={`${url}?attempt=${attempt}`}
        alt={`Generated: ${prompt}`}
        loading="lazy"
        onError={() => setFailed(true)}
      />
    </a>
  );
}
