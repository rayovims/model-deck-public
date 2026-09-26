'use client';
import { useState } from 'react';
import { ArrowUpRight } from 'lucide-react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Choice, CopyButton } from './deck-controls';
import {
  fleet,
  machineLabel,
  modelMachine,
  modelMachineIds,
  modelTitle,
} from '@/lib/machines';
import { openCodeConfig } from '@/lib/model-settings';
import { useProductName } from './product-name';
import type { DeckState } from '@/lib/deck-types';

export function ConnectDialog({
  state,
  open,
  setOpen,
}: {
  state: DeckState;
  open: boolean;
  setOpen: (open: boolean) => void;
}) {
  const appName = useProductName();
  const [selected, setSelected] = useState('');
  const model = state.models.find((m) => m.id === selected) || state.models[0];
  const known = fleet(state);
  const routeIds = model ? modelMachineIds(model, known) : [];
  const routeLabels = routeIds.map((id) => machineLabel(id, known));
  const routeText =
    routeLabels.length > 1
      ? routeLabels.slice(0, -1).join(', ') + ' and ' + routeLabels.at(-1)
      : routeLabels[0];
  const guard = machineLabel('head', known);
  const fullConfig = model
    ? openCodeConfig(state.apiBase, model, appName)
    : null;
  const config = fullConfig ? JSON.stringify(fullConfig, null, 2) : '';
  const modelEntry = fullConfig
    ? JSON.stringify(fullConfig.provider['ownlight'].models, null, 2)
        .split('\n')
        .slice(1, -1)
        .map((line) => line.slice(2))
        .join('\n')
    : '';
  const curl = model
    ? [
        'curl ' + state.apiBase + '/chat/completions \\',
        "  -H 'Content-Type: application/json' \\",
        "  -d '" +
          JSON.stringify({
            model: model.id,
            messages: [{ role: 'user', content: 'Hello' }],
            stream: true,
          }) +
          "'",
      ].join('\n')
    : '';
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="api-dialog connect-dialog">
        <DialogHeader>
          <DialogTitle>Connect an app</DialogTitle>
          <DialogDescription>
            Use your models from another computer on the same LAN.
          </DialogDescription>
        </DialogHeader>
        <label className="field">
          Model
          <Choice
            label="Connection model"
            value={model?.id || ''}
            onChange={setSelected}
            options={state.models.map((m) => ({
              value: m.id,
              label: modelTitle(m, known),
              group: modelMachine(m, known),
            }))}
          />
        </label>
        <div className="field">
          API base URL
          <div className="copy-field">
            <code>{state.apiBase}</code>
            <CopyButton value={state.apiBase} label="Copy API base URL" />
          </div>
          {model && (
            <div className="connect-route">
              <p>
                {routeIds.length > 1 ? 'Runs across ' : 'Runs on '}
                <strong>{routeText}</strong>
              </p>
              {(routeIds.length > 1 || routeIds[0] !== 'head') && (
                <p className="helper">
                  This address serves every model: {guard}’s guard admits each
                  request, queues it, records it in Developer and forwards it to{' '}
                  {routeIds.length > 1
                    ? routeIds.length === 2
                      ? 'the runtime on both machines'
                      : `the runtime on all ${routeIds.length} machines`
                    : routeText}
                  .
                </p>
              )}
            </div>
          )}
        </div>
        <Tabs defaultValue="opencode" className="connect-tabs">
          <TabsList>
            <TabsTrigger value="opencode">OpenCode</TabsTrigger>
            <TabsTrigger value="api">API request</TabsTrigger>
          </TabsList>
          <TabsContent value="opencode">
            <Tabs defaultValue="model" className="opencode-export">
              <TabsList aria-label="OpenCode export">
                <TabsTrigger value="model">OpenCode model</TabsTrigger>
                <TabsTrigger value="config">Whole configuration</TabsTrigger>
              </TabsList>
              <TabsContent value="model">
                <p className="helper">
                  Paste this entry inside your existing LAN provider’s{' '}
                  <code>models</code> object in <code>opencode.json</code>.
                  Separate it from adjacent entries with a comma. The provider’s
                  base URL should match the address above.
                </p>
                <div className="code-block">
                  <div>
                    <span>Model entry</span>
                    <CopyButton
                      key={model?.id}
                      value={modelEntry}
                      label="Copy OpenCode model"
                    />
                  </div>
                  <pre aria-label="OpenCode model entry">
                    {modelEntry || 'No runtime profiles available.'}
                  </pre>
                </div>
              </TabsContent>
              <TabsContent value="config">
                <p className="helper">
                  Merge this configuration into{' '}
                  <code>~/.config/opencode/opencode.json</code> for all
                  projects, or <code>opencode.json</code> in one project. Keep
                  your existing providers and models when merging.
                </p>
                <div className="code-block">
                  <div>
                    <span>opencode.json</span>
                    <CopyButton
                      key={model?.id}
                      value={config}
                      label="Copy OpenCode config"
                    />
                  </div>
                  <pre aria-label="OpenCode configuration">
                    {config || 'No runtime profiles available.'}
                  </pre>
                </div>
              </TabsContent>
            </Tabs>
            <p className="helper">
              Restart OpenCode, then choose this model in <code>/models</code>.
              Available reasoning modes appear as variants.
            </p>
            <p className="helper">
              No API key is required on this LAN endpoint. The copied context
              and output limits match this profile’s current settings; copy
              again after changing them. OpenCode may compact long conversations
              to fit these limits.
            </p>
            <p className="helper">
              Coding tools depend on the model and its runtime’s tool parser.{' '}
              {model && (model.concurrency || 1) > 1
                ? `This profile runs up to ${model.concurrency} requests at once and holds further ones until a sequence frees.`
                : 'This profile runs one request at a time and holds further ones until it frees.'}
              {model?.capabilities?.parallelEditable && (
                <>
                  {' '}
                  Set Parallel requests in Library, Model settings, to run
                  OpenCode agents side by side.
                </>
              )}
            </p>
            <a
              className="external-link"
              href="https://opencode.ai/docs/providers/#llamacpp"
              target="_blank"
              rel="noreferrer"
            >
              OpenCode setup documentation <ArrowUpRight size={14} />
            </a>
          </TabsContent>
          <TabsContent value="api">
            <div className="code-block">
              <div>
                <span>Streaming request</span>
                <CopyButton value={curl} label="Copy streaming request" />
              </div>
              <pre aria-label="Streaming request">
                {curl || 'No runtime profiles available.'}
              </pre>
            </div>
            <p className="helper">
              Saved model defaults apply when a request omits those settings.
              Requests appear in Developer and share the same machine guard.
            </p>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
