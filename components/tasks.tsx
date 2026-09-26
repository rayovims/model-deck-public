'use client';
import { useEffect, useRef, useState } from 'react';
import { Plus, Square, RotateCcw, Send } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Checkbox } from '@/components/ui/checkbox';
import { Busy, Choice, EmptyView, ErrorBox, useRemote } from './deck-controls';
import { StateMark } from './instruments';
import { Markdown } from './markdown';
import { AssistantConversation } from './assistant-conversation';
import { TaskWakeOption } from './task-wake-option';
import { deckApi } from '@/lib/deck-api';
import { fleet, modelTitle, modelMachine, machineLabel } from '@/lib/machines';
import type { DeckState } from '@/lib/deck-types';
import { taskActive, type TaskIndex, type TaskDetail } from '@/lib/task-types';
import { useProductName } from './product-name';
import { productSlug } from '@/lib/product-name';

const words: Record<string, string> = {
  queued: 'Queued',
  running: 'Working',
  stopping: 'Stopping',
  cancelled: 'Stopped',
  interrupted: 'Interrupted',
  failed: 'Failed',
  blocked: 'Needs attention',
  completed: 'Ready for review',
  planning: 'Planning',
  implementing: 'Implementing',
  testing: 'Running tests',
  reviewing: 'Reviewing changes',
  preparing: 'Preparing workspace',
  previewing: 'Starting preview',
  responding: 'Responding',
  waking: 'Waking machines',
  'loading-model': 'Loading model',
  pending: 'Waiting',
  importing: 'Connecting',
  ready: 'Ready to chat',
};
function TaskStatus({
  status,
  step = false,
}: {
  status: string;
  step?: boolean;
}) {
  return (
    <span className="task-status">
      <StateMark
        form={
          status === 'running'
            ? 'live'
            : status === 'stopping'
              ? 'changing'
              : ['failed', 'blocked', 'interrupted'].includes(status)
                ? 'unavailable'
                : 'idle'
        }
      />
      {step && status === 'completed' ? 'Completed' : words[status] || status}
    </span>
  );
}
export function Tasks({ state }: { state: DeckState }) {
  const appName = useProductName();
  const index = useRemote<TaskIndex>('orchestration', 2500);
  const [selected, setSelected] = useState('');
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [detailError, setDetailError] = useState('');
  const [project, setProject] = useState('');
  const [coordinator, setCoordinator] = useState('');
  const [workers, setWorkers] = useState<string[]>([]);
  const [prompt, setPrompt] = useState('');
  const [guidance, setGuidance] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [source, setSource] = useState('');
  const [testCommand, setTestCommand] = useState('');
  const [projectKind, setProjectKind] = useState('assistant');
  const [wakeSleeping, setWakeSleeping] = useState(false);
  const seeded = useRef(false);
  const requestId = useRef('');
  const known = fleet(state);
  const taskState = {
    ...state,
    models: [
      ...state.models,
      ...(index.data?.sleepingModels || []).filter(
        (model) => !state.models.some((live) => live.id === model.id),
      ),
    ],
  };
  const selectedProject = index.data?.projects.find(
    (row) => row.id === project,
  );
  const assistantProject = selectedProject?.kind === 'assistant';
  const commandComputer = index.data?.runtime.computer;
  const computerName = commandComputer
    ? machineLabel(commandComputer.machine, known)
    : 'the assistant computer';
  const models = taskState.models.filter(
    (model) => model.capabilities?.tools && model.context >= 65536,
  );
  const title = (id: string) => {
    const model = taskState.models.find((row) => row.id === id);
    if (!model) return 'Model unavailable';
    const device = model.runtimeSettings?.ninfer?.device;
    const gpu =
      device != null && !model.name.includes(`GPU ${device}`)
        ? ` GPU ${device}`
        : '';
    return `${modelTitle(model, known)} on ${modelMachine(model, known)}${gpu}`;
  };
  useEffect(() => {
    if (!index.data || seeded.current) return;
    seeded.current = true;
    setProject(
      index.data.defaults.project ||
        index.data.projects.find((row) => row.status === 'ready')?.id ||
        '',
    );
    setCoordinator(index.data.defaults.coordinator);
    setWorkers(index.data.defaults.workers);
  }, [index.data]);
  useEffect(() => {
    if (!project && index.data)
      setProject(
        index.data.defaults.project ||
          index.data.projects.find((row) => row.status === 'ready')?.id ||
          '',
      );
  }, [index.data, project]);
  useEffect(() => {
    requestId.current = '';
  }, [project, coordinator, workers, wakeSleeping]);
  useEffect(() => {
    if (!selected) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    setDetail(null);
    setDetailError('');
    async function poll() {
      try {
        const next = await deckApi<TaskDetail>(
          `orchestration/tasks/${selected}`,
          'GET',
          undefined,
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setDetail(next);
          setDetailError('');
        }
      } catch (failure) {
        if (!controller.signal.aborted)
          setDetailError((failure as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 1500);
      }
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [selected]);
  async function act(path: string, data: unknown) {
    setBusy(true);
    setError('');
    try {
      const result = await deckApi<{ id: string }>(
        `orchestration/${path}`,
        'POST',
        data,
      );
      index.refresh();
      return result;
    } catch (failure) {
      setError((failure as Error).message);
      return null;
    } finally {
      setBusy(false);
    }
  }
  async function start() {
    requestId.current ||= crypto.randomUUID().replaceAll('-', '').slice(0, 24);
    const result = await act('tasks', {
      id: requestId.current,
      projectId: project,
      coordinator,
      workers: assistantProject ? [] : workers,
      wakeSleeping,
      prompt,
    });
    if (result) {
      requestId.current = '';
      setSelected(result.id);
      setPrompt('');
    }
  }
  const task = detail?.task;
  const active = !!task && taskActive(task.status);
  const disabled = busy || !!index.error || state.locked;
  return (
    <div className="page-body tasks-view">
      <div className="page-heading">
        <h1>Tasks</h1>
        <Button
          variant="outline"
          onClick={() => setAdding(true)}
          disabled={disabled}
        >
          <Plus aria-hidden="true" /> Add project
        </Button>
      </div>
      {index.error && <ErrorBox message={index.error.message} />}
      {error && <ErrorBox message={error} />}
      {!index.data && !index.error && (
        <Busy label="Connecting to task service" />
      )}
      {index.data && (
        <>
          {!index.data.runtime.ready && (
            <ErrorBox message={index.data.runtime.detail} />
          )}
          <div className="task-workspace">
            <aside className="task-list" aria-label="Conversations and tasks">
              <Button variant="outline" onClick={() => setSelected('')}>
                <Plus aria-hidden="true" />{' '}
                {assistantProject ? 'New conversation' : 'New task'}
              </Button>
              {index.data.tasks.map((row) => (
                <button
                  type="button"
                  className="task-list-row"
                  aria-current={selected === row.id ? 'true' : undefined}
                  key={row.id}
                  onClick={() => setSelected(row.id)}
                >
                  <span>{row.title}</span>
                  <TaskStatus
                    status={
                      row.kind === 'assistant' && row.status === 'completed'
                        ? 'ready'
                        : row.status
                    }
                  />
                </button>
              ))}
              {!index.data.tasks.length && (
                <p className="helper">
                  Your conversations and tasks will appear here.
                </p>
              )}
            </aside>
            <div className="task-main">
              {!selected && (
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void start();
                  }}
                  className="task-form task-compose"
                >
                  <h2>
                    {assistantProject
                      ? 'New assistant conversation'
                      : 'New coding task'}
                  </h2>
                  <div className="task-brief">
                    {index.data.projects
                      .filter((row) => row.status !== 'ready')
                      .map((row) => (
                        <div key={row.id}>
                          <p>{row.name}</p>
                          <TaskStatus status={row.status} />
                          {row.error && <ErrorBox message={row.error} />}
                        </div>
                      ))}
                    {index.data.projects.some(
                      (row) => row.status === 'ready',
                    ) ? (
                      <label className="field">
                        Project
                        <Choice
                          label="Task project"
                          value={project}
                          onChange={setProject}
                          options={index.data.projects
                            .filter((row) => row.status === 'ready')
                            .map((row) => ({ value: row.id, label: row.name }))}
                        />
                      </label>
                    ) : (
                      <EmptyView
                        icon={null}
                        title="No projects connected"
                        description="Create a general assistant project to chat and use your computer, or connect a repository for coding."
                      >
                        <Button onClick={() => setAdding(true)}>
                          Add project
                        </Button>
                      </EmptyView>
                    )}
                    <label className="field">
                      {assistantProject
                        ? 'What would you like help with?'
                        : 'What should the team build or fix?'}
                      <Textarea
                        required
                        minLength={assistantProject ? 1 : 10}
                        maxLength={12000}
                        value={prompt}
                        onChange={(event) => {
                          setPrompt(event.target.value);
                          requestId.current = '';
                        }}
                        placeholder={
                          assistantProject
                            ? 'What computer are you on? Check it with a command.'
                            : 'Describe the change and how you will know it works.'
                        }
                        rows={5}
                      />
                    </label>
                  </div>
                  <div className="task-setup">
                    <label className="field">
                      {assistantProject
                        ? 'Assistant model'
                        : 'Coordinator and reviewer'}
                      <Choice
                        label="Task coordinator"
                        value={coordinator}
                        onChange={(id) => {
                          setCoordinator(id);
                          setWorkers((rows) =>
                            rows.filter((row) => row !== id),
                          );
                        }}
                        options={models.map((model) => ({
                          value: model.id,
                          label: title(model.id),
                        }))}
                      />
                    </label>
                    {!assistantProject && (
                      <fieldset className="task-workers">
                        <legend>Coding workers</legend>
                        {models
                          .filter((model) => model.id !== coordinator)
                          .map((model) => (
                            <label
                              className="task-worker-choice"
                              key={model.id}
                            >
                              <Checkbox
                                checked={workers.includes(model.id)}
                                onCheckedChange={(checked) =>
                                  setWorkers((rows) =>
                                    checked
                                      ? [...rows, model.id]
                                      : rows.filter((id) => id !== model.id),
                                  )
                                }
                              />
                              <span>{title(model.id)}</span>
                            </label>
                          ))}
                      </fieldset>
                    )}
                    <TaskWakeOption
                      state={taskState}
                      models={
                        assistantProject
                          ? [coordinator]
                          : [coordinator, ...workers]
                      }
                      checked={wakeSleeping}
                      disabled={busy}
                      onChange={setWakeSleeping}
                    />
                    <p className="helper">
                      {assistantProject
                        ? `Hermes can chat and run commands directly on ${computerName} under your account. `
                        : 'The team works in separate copies and returns changes for review. '}
                      Load models on awake computers in Library before starting.
                      Models need tool support and at least 65,536 tokens of
                      context.
                    </p>
                  </div>
                  <Button
                    type="submit"
                    disabled={
                      disabled ||
                      !index.data.runtime.ready ||
                      !project ||
                      !coordinator ||
                      (!assistantProject &&
                        (!workers.length ||
                          workers.length > 4 ||
                          workers.includes(coordinator))) ||
                      prompt.trim().length < (assistantProject ? 1 : 10)
                    }
                  >
                    {busy
                      ? 'Starting…'
                      : assistantProject
                        ? 'Start conversation'
                        : 'Start coding task'}
                  </Button>
                </form>
              )}
              {selected && detailError && <ErrorBox message={detailError} />}
              {selected && !detail && !detailError && (
                <Busy label="Loading task" />
              )}
              {task?.kind === 'assistant' && detail && (
                <AssistantConversation
                  key={task.id}
                  detail={detail}
                  state={taskState}
                  model={title(task.coordinator)}
                  busy={busy}
                  unavailable={!!index.error || state.locked}
                  onSend={async (message, id, wake) =>
                    !!(await act('tasks', {
                      id,
                      conversationId: task.id,
                      prompt: message,
                      wakeSleeping: wake,
                    }))
                  }
                  onStop={() => void act(`tasks/${task.id}/stop`, {})}
                />
              )}
              {task && task.kind !== 'assistant' && detail && (
                <div className="task-detail">
                  <div className="task-detail-heading">
                    <div>
                      <h2>{task.title}</h2>
                      <TaskStatus status={task.status} />
                    </div>
                    {active ? (
                      <Button
                        variant="outline"
                        disabled={busy || task.status === 'stopping'}
                        onClick={() => void act(`tasks/${task.id}/stop`, {})}
                      >
                        <Square aria-hidden="true" /> Stop task
                      </Button>
                    ) : (
                      task.status !== 'completed' && (
                        <Button
                          variant="outline"
                          disabled={disabled}
                          onClick={async () => {
                            const result = await act(
                              `tasks/${task.id}/retry`,
                              {},
                            );
                            if (result) setSelected(result.id);
                          }}
                        >
                          <RotateCcw aria-hidden="true" /> Retry task
                        </Button>
                      )
                    )}
                  </div>
                  <p className="task-prompt">{task.prompt}</p>
                  {task.error && <ErrorBox message={task.error} />}
                  {active && (
                    <p className="task-phase">
                      {task.preparation || words[task.phase] || task.phase}
                    </p>
                  )}
                  <ol className="task-steps">
                    {task.steps.map((step) => (
                      <li key={step.id}>
                        <div>
                          <strong>{step.title}</strong>
                          <TaskStatus status={step.status} step />
                        </div>
                        {step.model && (
                          <p className="helper">{title(step.model)}</p>
                        )}
                        {step.summary && (
                          <details className="task-worker-report">
                            <summary>Worker report</summary>
                            <Markdown content={step.summary} />
                          </details>
                        )}
                        {step.error && <ErrorBox message={step.error} />}
                      </li>
                    ))}
                  </ol>
                  {active && (
                    <form
                      className="task-guidance"
                      onSubmit={async (event) => {
                        event.preventDefault();
                        if (
                          await act(`tasks/${task.id}/guidance`, {
                            message: guidance,
                          })
                        )
                          setGuidance('');
                      }}
                    >
                      <Input
                        aria-label="Guidance for the team"
                        value={guidance}
                        onChange={(event) => setGuidance(event.target.value)}
                        maxLength={4000}
                        placeholder="Add guidance for the next stage"
                      />
                      <Button
                        type="submit"
                        variant="outline"
                        disabled={busy || !guidance.trim()}
                      >
                        <Send aria-hidden="true" />
                        <span>Send guidance</span>
                      </Button>
                    </form>
                  )}
                  {task.summary && (
                    <section className="task-result">
                      <h3>Result</h3>
                      <Markdown content={task.summary} />
                    </section>
                  )}
                  {task.review && (
                    <section className="task-result">
                      <h3>Review</h3>
                      <Markdown content={task.review.summary} />
                    </section>
                  )}
                  {task.test && (
                    <details
                      className="task-evidence"
                      open={task.test.exitCode !== 0}
                    >
                      <summary>
                        Tests {task.test.exitCode === 0 ? 'passed' : 'failed'}
                      </summary>
                      <code>{task.test.command}</code>
                      <pre>{task.test.output || 'No output.'}</pre>
                    </details>
                  )}
                  {detail.diff && (
                    <details className="task-evidence">
                      <summary>Review changes</summary>
                      <p className="helper">{task.branch}</p>
                      <pre>{detail.diff}</pre>
                      <Button
                        variant="outline"
                        onClick={() => {
                          const url = URL.createObjectURL(
                            new Blob([detail.diff], { type: 'text/plain' }),
                          );
                          const link = document.createElement('a');
                          link.href = url;
                          link.download = `${productSlug(appName)}-${task.id}.patch`;
                          link.click();
                          setTimeout(() => URL.revokeObjectURL(url), 1000);
                        }}
                      >
                        Download patch
                      </Button>
                    </details>
                  )}
                  <details className="task-evidence">
                    <summary>Activity</summary>
                    <ol className="task-events">
                      {detail.events.map((event) => (
                        <li key={event.id}>
                          <time>
                            {new Date(event.at * 1000).toLocaleTimeString()}
                          </time>
                          <span>{event.message}</span>
                        </li>
                      ))}
                    </ol>
                  </details>
                </div>
              )}
            </div>
          </div>
        </>
      )}
      <Dialog open={adding} onOpenChange={setAdding}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add a project</DialogTitle>
            <DialogDescription>
              {projectKind === 'assistant'
                ? `Chat with Hermes and run commands on ${computerName}. No repository is required.`
                : 'Connect a public GitHub repository. Your team will work in isolated copies.'}
            </DialogDescription>
          </DialogHeader>
          <form
            className="task-form"
            onSubmit={async (event) => {
              event.preventDefault();
              const result = await act('projects', {
                kind: projectKind,
                name,
                source,
                testCommand,
              });
              if (result) {
                setAdding(false);
                if (projectKind === 'assistant') {
                  setProject(result.id);
                  setSelected('');
                }
                setName('');
                setSource('');
                setTestCommand('');
              }
            }}
          >
            {error && <ErrorBox message={error} />}
            <label className="field">
              Project type
              <Choice
                label="Project type"
                value={projectKind}
                onChange={setProjectKind}
                options={[
                  { value: 'assistant', label: 'General assistant' },
                  { value: 'coding', label: 'Coding repository' },
                ]}
              />
            </label>
            <label className="field">
              Project name
              <Input
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={100}
              />
            </label>
            {projectKind === 'coding' && (
              <>
                <label className="field">
                  Repository URL
                  <Input
                    required
                    type="url"
                    value={source}
                    onChange={(event) => setSource(event.target.value)}
                    placeholder="https://github.com/owner/repository"
                  />
                </label>
                <label className="field">
                  Test command
                  <Input
                    required
                    value={testCommand}
                    onChange={(event) => setTestCommand(event.target.value)}
                    placeholder="python3 -m unittest discover -s tests"
                    maxLength={1000}
                  />
                </label>
                <p className="helper">
                  Tools run in a container with Node, Python and Git. The
                  container has no network access; dependencies must be
                  available in the project.
                </p>
              </>
            )}
            {projectKind === 'assistant' && (
              <p className="helper">
                Commands have access to the owner account’s files, installed
                programs and network on {computerName}. Your existing Hermes
                agent keeps its separate settings and conversations.
              </p>
            )}
            <Button type="submit" disabled={busy}>
              {busy
                ? 'Creating…'
                : projectKind === 'assistant'
                  ? 'Create assistant project'
                  : 'Connect project'}
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
