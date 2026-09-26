'use client';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import type { Machine, NInferSettings } from '@/lib/deck-types';
import { Choice } from './deck-controls';

export function ninferDefaults(name: string, device = 0): NInferSettings {
  const draft = name.toLowerCase().includes('3_8_27b_nvfp4')
    ? 'dflash2'
    : name.toLowerCase().includes('35b_a3b')
      ? 'dflash'
      : 'mtp';
  return {
    device,
    speculation: draft,
    draftTokens: draft === 'mtp' ? 3 : 7,
    kvDtype: 'fp8',
    kvCapacity: 'auto',
    prefillChunk: 1024,
    hostKvMiB: 8192,
    deviceStateSlots: 1,
    hostStateSlots: 8,
    vision: true,
    preserveThinking: true,
    cudaGraphs: true,
    prefixReuse: true,
    draftHead: true,
  };
}

const NUMBER_LABELS = {
  kvCapacity: 'KV capacity in tokens',
  draftTokens: 'Draft tokens',
  prefillChunk: 'Prefill chunk in tokens',
  hostKvMiB: 'Host KV cache in MiB',
  deviceStateSlots: 'GPU checkpoint slots',
  hostStateSlots: 'Host checkpoint slots',
} as const;

// A cleared number field holds NaN until the owner types a value, so the field
// can stay empty while editing; applying the settings asks for it.
export function ninferMissing(value: NInferSettings) {
  const key = (
    Object.keys(NUMBER_LABELS) as (keyof typeof NUMBER_LABELS)[]
  ).find((name) => Number.isNaN(value[name]));
  if (!key) return '';
  const label = NUMBER_LABELS[key].replace(/^[A-Z](?=[a-z])/, (letter) =>
    letter.toLowerCase(),
  );
  return 'Enter a value for ' + label + '.';
}
function typed(text: string) {
  return text.trim() ? Number(text) : NaN;
}
function shown(value: number | 'auto') {
  return Number.isNaN(value) ? '' : value;
}

export function NInferControls({
  value,
  onChange,
  machine,
  modes,
  disabled = false,
}: {
  value: NInferSettings;
  onChange: (value: NInferSettings) => void;
  machine?: Machine | null;
  modes: string[];
  disabled?: boolean;
}) {
  const cards = machine?.gpus?.filter((gpu) => gpu.name.includes('5090')) || [];
  function update<K extends keyof NInferSettings>(
    key: K,
    next: NInferSettings[K],
  ) {
    onChange({ ...value, [key]: next });
  }
  const numbers = [
    ['draftTokens', 1, value.speculation === 'mtp' ? 5 : 15],
    ['prefillChunk', 128, 8192],
    ['hostKvMiB', 0, 32768],
    ['deviceStateSlots', 0, 8],
    ['hostStateSlots', 0, 32],
  ] as const;
  const switches = [
    ['vision', 'Image input'],
    ['preserveThinking', 'Preserve reasoning in history'],
    ['draftHead', 'Optimized draft head'],
    ['cudaGraphs', 'CUDA graphs'],
    ['prefixReuse', 'Reuse cached prefixes'],
  ] as const;
  return (
    <fieldset className="settings-section" disabled={disabled}>
      <legend>NInfer</legend>
      <p className="helper">
        One RTX 5090 per profile. Context and cached prefixes share one GPU KV
        pool. Automatic capacity leaves memory for the selected features; a
        larger context may need a smaller cache format or fewer parallel
        requests.
      </p>
      <label className="field">
        GPU
        <Choice
          label="NInfer GPU"
          value={String(value.device)}
          disabled={disabled || !cards.length}
          options={
            cards.length
              ? cards.map((card) => ({
                  value: String(card.index),
                  label: `GPU ${card.index}: ${card.name}, ${card.memoryTotalGiB} GiB`,
                }))
              : [
                  {
                    value: String(value.device),
                    label: `GPU ${value.device} (machine offline)`,
                  },
                ]
          }
          onChange={(next) => update('device', Number(next))}
        />
      </label>
      <div className="two-fields">
        <label className="field">
          Speculative decoding
          <Choice
            label="Speculative decoding"
            value={value.speculation}
            disabled={disabled}
            options={modes.map((mode) => ({
              value: mode,
              label:
                mode === 'none'
                  ? 'Off'
                  : mode === 'mtp'
                    ? 'MTP'
                    : mode === 'dflash2'
                      ? 'DFlash2'
                      : 'DFlash',
            }))}
            onChange={(next) =>
              onChange({
                ...value,
                speculation: next as NInferSettings['speculation'],
                draftTokens:
                  next === 'mtp'
                    ? Math.min(5, value.draftTokens)
                    : value.draftTokens,
              })
            }
          />
        </label>
        <label className="field">
          KV cache format
          <Choice
            label="KV cache format"
            value={value.kvDtype}
            disabled={disabled}
            options={['bf16', 'int8', 'fp8', 'nvfp4', 'k8v4'].map((format) => ({
              value: format,
              label: format.toUpperCase(),
            }))}
            onChange={(next) =>
              update('kvDtype', next as NInferSettings['kvDtype'])
            }
          />
        </label>
      </div>
      <label className="field">
        Shared KV capacity in tokens
        <Choice
          label="Shared KV capacity"
          value={value.kvCapacity === 'auto' ? 'auto' : 'fixed'}
          disabled={disabled}
          options={[
            { value: 'auto', label: 'Automatic at load' },
            { value: 'fixed', label: 'Fixed token capacity' },
          ]}
          onChange={(next) =>
            update('kvCapacity', next === 'auto' ? 'auto' : 131072)
          }
        />
      </label>
      {value.kvCapacity !== 'auto' && (
        <label className="field">
          KV capacity in tokens
          <Input
            aria-label="KV capacity in tokens"
            type="number"
            inputMode="numeric"
            min={512}
            max={262144}
            value={shown(value.kvCapacity)}
            onChange={(event) =>
              update('kvCapacity', typed(event.target.value))
            }
          />
        </label>
      )}
      <div className="two-fields">
        {numbers.map(([key, min, max]) => (
          <label className="field" key={key}>
            {NUMBER_LABELS[key]}
            <Input
              aria-label={NUMBER_LABELS[key]}
              type="number"
              inputMode="numeric"
              min={min}
              max={max}
              value={shown(value[key])}
              disabled={key === 'draftTokens' && value.speculation === 'none'}
              onChange={(event) => update(key, typed(event.target.value))}
            />
          </label>
        ))}
      </div>
      {switches.map(([key, label]) => (
        <label className="check-field" key={key}>
          <Checkbox
            checked={value[key]}
            disabled={
              disabled || (key === 'draftHead' && value.speculation === 'none')
            }
            onCheckedChange={(next) => update(key, next === true)}
          />
          {label}
        </label>
      ))}
      <p className="helper">
        Tools use automatic selection. NInfer does not support forced tools,
        embeddings, or constrained JSON output. Video input is available through
        its API; chat attachments are still images.
      </p>
    </fieldset>
  );
}
