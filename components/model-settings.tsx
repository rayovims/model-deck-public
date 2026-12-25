'use client';
import { useId, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Choice, ErrorBox } from './deck-controls';
import { deckApi, tokens } from '@/lib/deck-api';
import { modelDefaults, outputLimit } from '@/lib/model-settings';
import {
  modelMachine,
  modelTitle,
  type Fleet,
  type reloadCost,
} from '@/lib/machines';
import type { Model } from '@/lib/deck-types';
import { NInferControls, ninferMissing } from './ninfer-controls';

export function ReasoningControls({
  model,
  effort,
  setEffort,
  thinking,
  setThinking,
}: {
  model?: Model;
  effort: string;
  setEffort: (value: string) => void;
  thinking: string;
  setThinking: (value: string) => void;
}) {
  const levels = model?.capabilities?.effortLevels || [];
  return (
    <>
      {!!levels.length && (
        <label className="field">
          Reasoning effort
          <Choice
            label="Reasoning effort"
            value={effort}
            onChange={setEffort}
            options={[
              { value: 'default', label: 'Model default' },
              ...levels.map((value) => ({
                value,
                label:
                  value === 'xhigh'
                    ? 'Extra high'
                    : value[0].toUpperCase() + value.slice(1),
              })),
            ]}
          />
        </label>
      )}
      {model?.capabilities?.thinking && (
        <label className="field">
          Thinking
          <Choice
            label="Thinking"
            value={thinking}
            onChange={setThinking}
            options={[
              { value: 'default', label: 'Model default' },
              { value: 'on', label: 'On' },
              { value: 'off', label: 'Off' },
            ]}
          />
        </label>
      )}
      {!levels.length && !model?.capabilities?.thinking && (
        <p className="helper">
          This profile has no verified adjustable reasoning control.
        </p>
      )}
    </>
  );
}

export function ModelSettings({
  model,
  locked,
  close,
  refresh,
  notify,
  known,
  cost,
}: {
  model: Model;
  known?: Fleet;
  locked: boolean;
  cost: ReturnType<typeof reloadCost>;
  close: () => void;
  refresh: () => void;
  notify: (text: string, tone?: 'success' | 'failure') => void;
}) {
  const sectionId = useId();
  const defaults = modelDefaults(model);
  const [temperature, setTemperature] = useState(String(defaults.temperature));
  const [topP, setTopP] = useState(String(defaults.top_p));
  const [maxTokens, setMaxTokens] = useState(String(defaults.max_tokens));
  const [seed, setSeed] = useState(String(defaults.seed ?? ''));
  const [effort, setEffort] = useState(defaults.reasoning_effort || 'default');
  const [thinking, setThinking] = useState(
    defaults.thinking === undefined
      ? 'default'
      : defaults.thinking
        ? 'on'
        : 'off',
  );
  const [context, setContext] = useState(String(model.context));
  const [parallel, setParallel] = useState(String(model.concurrency || 1));
  const parallelEditable = !!model.capabilities?.parallelEditable;
  const imagesEditable = !!model.capabilities?.imagesEditable;
  const savedImages = model.capabilities?.maxImages ?? 4;
  const [images, setImages] = useState(String(savedImages));
  const [ninfer, setNinfer] = useState(model.runtimeSettings?.ninfer);
  const runtimeChanged =
    Number(context) !== model.context ||
    (parallelEditable && Number(parallel) !== (model.concurrency || 1)) ||
    (imagesEditable && Number(images) !== savedImages) ||
    JSON.stringify(ninfer) !== JSON.stringify(model.runtimeSettings?.ninfer);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  async function save() {
    setBusy(true);
    setError('');
    try {
      if (!temperature.trim() || !maxTokens.trim() || !topP.trim())
        throw new Error('Enter temperature, top P, and maximum output.');
      await deckApi('models/settings', 'PUT', {
        model: model.id,
        parameters: {
          temperature: Number(temperature),
          top_p: Number(topP),
          max_tokens: Number(maxTokens),
          ...(seed.trim() ? { seed: Number(seed) } : {}),
          ...(effort === 'default' ? {} : { reasoning_effort: effort }),
          ...(thinking === 'default' ? {} : { thinking: thinking === 'on' }),
        },
      });
      refresh();
      close();
      notify('Model defaults saved for new chats and LAN requests.', 'success');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function applyContext() {
    setBusy(true);
    setError('');
    try {
      const missing = ninfer ? ninferMissing(ninfer) : '';
      if (missing) throw new Error(missing);
      await deckApi('models/configure', 'POST', {
        model: model.id,
        context: Number(context),
        ...(parallelEditable ? { parallel: Number(parallel) } : {}),
        ...(imagesEditable ? { maxImages: Number(images) } : {}),
        ...(ninfer ? { ninfer } : {}),
        ...(cost ? { unloads: cost.unloads } : {}),
      });
      refresh();
      close();
      notify(
        model.capabilities?.contextMode === 'clone'
          ? 'Creating a personal profile. It will appear in Library after verification.'
          : 'Applying runtime settings. The model will load with them on its next request.',
        'success',
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) close();
      }}
    >
      <DialogContent className="profile-dialog model-settings-dialog">
        <DialogHeader>
          <DialogTitle>Model settings</DialogTitle>
          <DialogDescription>
            {modelTitle(model, known)} on {modelMachine(model, known)}
          </DialogDescription>
        </DialogHeader>
        {error && <ErrorBox message={error} />}
        <section
          className="settings-section"
          aria-labelledby={sectionId + 'defaults'}
        >
          <h3 id={sectionId + 'defaults'}>Generation defaults</h3>
          <p className="helper">
            Defaults apply to new chats and LAN requests. A client’s explicit
            settings take priority. Existing chats keep their saved settings.
            Output limits and effort apply per request; no reload is needed.
          </p>
          <div className="two-fields">
            <ReasoningControls
              model={model}
              effort={effort}
              setEffort={setEffort}
              thinking={thinking}
              setThinking={setThinking}
            />
          </div>
          <div className="two-fields">
            <label className="field">
              Temperature
              <Input
                aria-label="Default temperature"
                type="number"
                inputMode="decimal"
                min={0}
                max={2}
                step={0.1}
                value={temperature}
                onChange={(e) => setTemperature(e.target.value)}
              />
            </label>
            <label className="field">
              Top P
              <Input
                aria-label="Default top P"
                type="number"
                inputMode="decimal"
                min={0}
                max={1}
                step={0.05}
                value={topP}
                onChange={(e) => setTopP(e.target.value)}
              />
            </label>
            <label className="field">
              Maximum output tokens
              <Input
                aria-label="Default maximum output tokens"
                type="number"
                inputMode="numeric"
                min={1}
                max={outputLimit(model)}
                value={maxTokens}
                onChange={(e) => setMaxTokens(e.target.value)}
              />
            </label>
            <label className="field">
              Seed
              <Input
                aria-label="Default seed"
                type="number"
                inputMode="numeric"
                step={1}
                placeholder="Random"
                value={seed}
                onChange={(e) => setSeed(e.target.value)}
              />
            </label>
          </div>
          <div className="dialog-actions">
            <Button disabled={busy || locked} onClick={() => void save()}>
              {busy ? 'Saving…' : 'Save model defaults'}
            </Button>
          </div>
        </section>
        <section
          className="settings-section"
          aria-labelledby={sectionId + 'runtime'}
        >
          <h3 id={sectionId + 'runtime'}>Runtime settings</h3>
          <div className="field-group">
            <label className="field">
              Context window in tokens
              <Input
                aria-label="Model context window"
                type="number"
                inputMode="numeric"
                min={512}
                max={model.capabilities?.contextMax || model.context}
                step={512}
                value={context}
                disabled={!model.capabilities?.contextEditable || busy}
                onChange={(e) => setContext(e.target.value)}
              />
            </label>
            <p className="helper">
              {model.capabilities?.contextNote ||
                'This qualified profile uses a fixed context window.'}{' '}
              Maximum: {tokens(model.capabilities?.contextMax || model.context)}{' '}
              tokens. Prompt and output share this window.
            </p>
          </div>
          <div className="field-group">
            <label className="field">
              Parallel requests
              <Input
                aria-label="Parallel requests"
                type="number"
                inputMode="numeric"
                min={1}
                max={model.capabilities?.parallelMax || 16}
                step={1}
                value={parallel}
                disabled={!parallelEditable || busy}
                onChange={(e) => setParallel(e.target.value)}
              />
            </label>
            <p className="helper">
              {parallelEditable
                ? model.engine === 'ninfer'
                  ? 'Up to eight active requests share the GPU KV pool. Further requests wait in NInfer’s bounded queue; requests that exceed its capacity return an error.'
                  : 'Requests beyond this number are still accepted and wait inside the runtime for a free sequence. llama.cpp shares the context window across sequences with a unified cache; vLLM and MLX batch them.'
                : 'This qualified profile runs one request at a time. Create a personal profile to run requests side by side.'}
            </p>
          </div>
          {ninfer && (
            <NInferControls
              value={ninfer}
              onChange={setNinfer}
              machine={
                known?.machines.find((m) => m.id === model.machine)?.telemetry
              }
              modes={model.capabilities?.speculationModes || ['none', 'mtp']}
              disabled={busy || locked}
            />
          )}
          {imagesEditable && (
            <div className="field-group">
              <label className="field">
                Images in one prompt
                <Input
                  aria-label="Images in one prompt"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  max={64}
                  step={1}
                  value={images}
                  disabled={busy}
                  onChange={(e) => setImages(e.target.value)}
                />
              </label>
              <p className="helper">
                The most images one prompt may carry. vLLM takes it at launch,
                so changing it reloads the model; it costs nothing until a
                request uses it.
              </p>
            </div>
          )}
          {locked && (
            <p className="helper settings-locked">
              Settings wait while this machine loads or unloads a model, or
              while a customer session is active.
            </p>
          )}
          {cost && runtimeChanged && <p className="helper">{cost.text}</p>}
          {model.capabilities?.contextEditable && (
            <div className="dialog-actions">
              <Button
                variant="outline"
                disabled={busy || locked || !runtimeChanged}
                onClick={() => void applyContext()}
              >
                {model.capabilities?.contextMode === 'clone'
                  ? cost
                    ? `Unload ${cost.count} and create personal profile`
                    : 'Create personal profile'
                  : cost
                    ? `Unload ${cost.count}, apply and reload`
                    : 'Apply runtime settings and reload'}
              </Button>
            </div>
          )}
        </section>
      </DialogContent>
    </Dialog>
  );
}
