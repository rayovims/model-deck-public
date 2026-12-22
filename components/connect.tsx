'use client';
import { useState, useSyncExternalStore, type ReactNode } from 'react';
import { Radio } from '@base-ui/react/radio';
import { RadioGroup } from '@base-ui/react/radio-group';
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
import {
  LAUNCH_APPS,
  LAUNCH_SYSTEMS,
  browserSystem,
  launchCommand,
  modelDeckLaunch,
  type LaunchApp,
  type LaunchSystem,
} from '@/lib/launch';
import { useProductName } from './product-name';
import type { DeckState } from '@/lib/deck-types';

const LAUNCH_NOTES: Record<LaunchApp, ReactNode> = {
  chatgpt: (
    <>
      Adds this model to the ChatGPT app’s Codex model list on that Mac. GPT
      models keep working, and your ChatGPT login stays on the Mac. Quit and
      reopen ChatGPT when the command asks. To take it out, run{' '}
      <code>model-deck launch chatgpt --restore</code>.
    </>
  ),
  claude: (
    <>
      Starts Claude Code on this model for one session. Your Claude Code
      settings stay as they are.
    </>
  ),
  codex: (
    <>
      Starts the Codex CLI on this model for one session.{' '}
      <code>~/.codex/config.toml</code> stays as it is.
    </>
  ),
  opencode: (
    <>
      Starts OpenCode with this model for one session. Your{' '}
      <code>opencode.json</code> stays as it is; the OpenCode tab has the entry
      to keep it.
    </>
  ),
};

// The browser's system never changes while the page is open.
function unchanging() {
  return () => {};
}

function useBrowserSystem() {
  return useSyncExternalStore<LaunchSystem>(
    unchanging,
    () => browserSystem(navigator.userAgent, navigator.platform),
    () => 'unix',
  );
}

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
  const [app, setApp] = useState<LaunchApp>('claude');
  const detectedSystem = useBrowserSystem();
  const [chosenSystem, setSystem] = useState<LaunchSystem>();
  const system = chosenSystem ?? detectedSystem;
  const model = state.models.find((m) => m.id === selected) || state.models[0];
  const known = fleet(state);
  const routeIds = model ? modelMachineIds(model, known) : [];
  const routeLabels = routeIds.map((id) => machineLabel(id, known));
  const routeText =
    routeLabels.length > 1
      ? routeLabels.slice(0, -1).join(', ') + ' and ' + routeLabels.at(-1)
      : routeLabels[0];
  const server = machineLabel('head', known);
  const fullConfig = model
    ? openCodeConfig(state.apiBase, model, appName)
    : null;
  const config = fullConfig ? JSON.stringify(fullConfig, null, 2) : '';
  const modelEntry = fullConfig
    ? JSON.stringify(fullConfig.provider['model-deck'].models, null, 2)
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
  const launch = model
    ? launchCommand(state.apiBase, app, model.id, system)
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
                  This address serves every model: {server} admits each request,
                  queues it, records it in Developer and forwards it to{' '}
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
        <Tabs defaultValue="launch" className="connect-tabs">
          <TabsList>
            <TabsTrigger value="launch">Launch</TabsTrigger>
            <TabsTrigger value="opencode">OpenCode</TabsTrigger>
            <TabsTrigger value="api">API request</TabsTrigger>
          </TabsList>
          <TabsContent value="launch">
            <div className="launch-choices">
              <RadioGroup
                aria-label="App to launch"
                className="segmented launch-apps"
                value={app}
                onValueChange={setApp}
              >
                {LAUNCH_APPS.map((a) => (
                  <Radio.Root
                    key={a.value}
                    value={a.value}
                    className="segmented-option"
                  >
                    {a.label}
                  </Radio.Root>
                ))}
              </RadioGroup>
              <RadioGroup
                aria-label="Operating system"
                className="segmented launch-systems"
                value={system}
                onValueChange={setSystem}
              >
                {LAUNCH_SYSTEMS.map((s) => (
                  <Radio.Root
                    key={s.value}
                    value={s.value}
                    className="segmented-option"
                  >
                    {s.label}
                  </Radio.Root>
                ))}
              </RadioGroup>
            </div>
            <div className="code-block launch-command">
              <div>
                <span>
                  {system === 'windows'
                    ? 'PowerShell'
                    : app === 'chatgpt'
                      ? 'Mac'
                      : 'Mac or Linux'}
                </span>
                <CopyButton
                  key={app + ' ' + system + ' ' + model?.id}
                  value={launch ?? ''}
                  label="Copy launch command"
                  disabled={launch === null}
                />
              </div>
              <pre
                aria-label="Launch command"
                data-unavailable={launch === null || undefined}
              >
                {launch === null
                  ? 'The ChatGPT app setup needs a Mac for now.'
                  : launch || 'No runtime profiles available.'}
              </pre>
            </div>
            <p className="helper">
              {launch === null ? (
                <>
                  To use this model in the ChatGPT app’s Codex, choose Mac or
                  Linux and run the command on the Mac with ChatGPT.
                </>
              ) : (
                LAUNCH_NOTES[app]
              )}
            </p>
            {model && launch && (
              <p className="helper">
                After the first run,{' '}
                <code>{modelDeckLaunch(app, model.id, system)}</code>{' '}
                {system === 'windows' ? (
                  'starts it again without downloading.'
                ) : (
                  <>
                    works on its own if <code>~/.local/bin</code> is on your
                    PATH.
                  </>
                )}
              </p>
            )}
            {model?.capabilities?.tools === false && (
              <p className="helper">
                This model has no tool calling, so the app can chat with it but
                not run commands or edit files.
              </p>
            )}
          </TabsContent>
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
              Requests appear in Developer and wait in the same queue as chats.
            </p>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
