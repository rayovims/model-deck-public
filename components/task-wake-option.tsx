'use client';

import { Checkbox } from './ui/checkbox';
import { fleet, modelMachineIds } from '@/lib/machines';
import type { DeckState } from '@/lib/deck-types';
import { useProductName } from './product-name';

export function TaskWakeOption({
  state,
  models,
  checked,
  disabled,
  onChange,
}: {
  state: DeckState;
  models: string[];
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  const appName = useProductName();
  const known = fleet(state);
  const ids = new Set(
    state.models
      .filter((m) => models.includes(m.id))
      .flatMap((m) => modelMachineIds(m, known)),
  );
  const sleeping = known.machines.filter(
    (m) =>
      ids.has(m.id) &&
      ['asleep', 'waking'].includes(m.telemetry?.power?.state || ''),
  );
  return (
    <div>
      <label className="task-worker-choice">
        <Checkbox
          checked={checked}
          disabled={disabled}
          onCheckedChange={onChange}
        />
        <span>Wake sleeping computers if needed</span>
      </label>
      <p className="helper">
        {sleeping.length > 0 &&
          `${sleeping.map((m) => m.label).join(' and ')} ${sleeping.length === 1 ? 'is' : 'are'} asleep or waking. `}
        Only computers used by the selected models will wake. {appName} waits
        for them and reloads those models if needed. Other loaded models stay in
        memory.
      </p>
    </div>
  );
}
