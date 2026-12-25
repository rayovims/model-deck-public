'use client';

import { useEffect, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { InstrumentRow } from './instruments';
import { words } from './machines';
import { DeckError, deckApi } from '@/lib/deck-api';
import { modelMachine, type Fleet } from '@/lib/machines';
import type { MemoryChoice } from '@/lib/memory-choice';

export class MemoryCancelled extends Error {}
type Selection = { token: string; models: string[] };

export function useModelMemory(known?: Fleet) {
  const [plan, setPlan] = useState<MemoryChoice | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const pending = useRef<((value: Selection | null) => void) | null>(null);
  useEffect(() => () => pending.current?.(null), []);
  function answer(value: Selection | null) {
    pending.current?.(value);
    pending.current = null;
    setPlan(null);
  }
  async function run<T>(
    path: string,
    body: Record<string, unknown>,
  ): Promise<T> {
    let unloadChoice: Selection | undefined;
    for (;;) {
      try {
        return await deckApi<T>(path, 'POST', {
          ...body,
          ...(unloadChoice ? { unloadChoice } : {}),
        });
      } catch (error) {
        if (!(error instanceof DeckError) || !error.memoryChoice) throw error;
        if (pending.current)
          throw new Error('Finish the open model selection first.');
        setSelected([]);
        setPlan(error.memoryChoice);
        const choice = await new Promise<Selection | null>((resolve) => {
          pending.current = resolve;
        });
        if (!choice) throw new MemoryCancelled();
        unloadChoice = choice;
      }
    }
  }
  // The guard names machines by their fleet names; show the short labels.
  function machineNamed(name: string) {
    return known?.machines.find((m) => m.name === name || m.label === name);
  }
  function machineName(name: string) {
    return machineNamed(name)?.label ?? name;
  }
  function place(model: MemoryChoice['models'][number]) {
    const machines = model.machines?.map(
      (name) => machineNamed(name)?.id ?? name,
    );
    return modelMachine({ ...model, machines }, known);
  }
  const enough = plan?.models
    .filter((m) => plan.suggested?.includes(m.id))
    .map((m) => m.name.replace(/ · /g, ', '));
  const dialog = (
    <Dialog
      open={!!plan}
      onOpenChange={(open) => {
        if (!open) answer(null);
      }}
    >
      <DialogContent className="memory-dialog">
        <DialogHeader>
          <DialogTitle>Choose models to unload</DialogTitle>
          <DialogDescription>
            {plan?.name} needs more memory.{' '}
            {plan?.suggested && !enough?.length
              ? 'These models hold less than it needs, so unloading all of them may not be enough.'
              : (enough?.length
                  ? `Unloading ${words(enough)} would make enough room. `
                  : '') +
                'Choose which loaded models can be unloaded to make room.'}
          </DialogDescription>
        </DialogHeader>
        {plan && (
          <>
            <div className="memory-need">
              <InstrumentRow
                title="Estimated load requirement"
                value={plan.requiredGiB.toFixed(1) + ' GiB per machine'}
              />
              {plan.machines.map((m) => (
                <InstrumentRow
                  key={m.name}
                  title={machineName(m.name)}
                  value={
                    m.availableGiB.toFixed(1) +
                    ' GiB free, ' +
                    m.neededGiB.toFixed(1) +
                    ' GiB more needed'
                  }
                />
              ))}
            </div>
            <div className="memory-models">
              {plan.models.map((m) => (
                <label key={m.id} className="memory-model">
                  <Checkbox
                    aria-label={'Unload ' + m.name}
                    checked={selected.includes(m.id)}
                    onCheckedChange={(checked) =>
                      setSelected((values) =>
                        checked
                          ? [...values, m.id]
                          : values.filter((id) => id !== m.id),
                      )
                    }
                  />
                  <span>
                    <strong>{m.name.replace(/ · /g, ', ')}</strong>
                    <span>
                      {place(m)}, about {m.estimatedGiB.toFixed(1)} GiB
                      {m.nodes > 1 ? ' per machine' : ''}
                      {m.active
                        ? `, answering ${m.active === 1 ? 'a request' : m.active + ' requests'}`
                        : ''}
                    </span>
                  </span>
                </label>
              ))}
            </div>
            <p className="helper">
              Only selected models will be unloaded, as needed. Memory is
              checked again before loading. If it is still insufficient, you can
              choose additional models. Downloaded files are kept.
              {plan.models.some((m) => m.active) &&
                ' A model that is answering can be unloaded once it has finished.'}
            </p>
            <DialogFooter>
              <Button variant="outline" onClick={() => answer(null)}>
                Cancel
              </Button>
              <Button
                disabled={!selected.length}
                onClick={() => answer({ token: plan.token, models: selected })}
              >
                Unload selected and continue
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
  return { run, dialog };
}
