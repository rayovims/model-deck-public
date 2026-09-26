'use client';
import { useRef, useState } from 'react';
import { Send, Square } from 'lucide-react';
import { Button } from './ui/button';
import { Textarea } from './ui/textarea';
import { Markdown } from './markdown';
import { StateMark } from './instruments';
import { TaskWakeOption } from './task-wake-option';
import { ErrorBox } from './deck-controls';
import { fleet, machineLabel } from '@/lib/machines';
import type { DeckState } from '@/lib/deck-types';
import { taskActive, type TaskDetail } from '@/lib/task-types';

export function AssistantConversation({
  detail,
  state,
  model,
  busy,
  unavailable,
  onSend,
  onStop,
}: {
  detail: TaskDetail;
  state: DeckState;
  model: string;
  busy: boolean;
  unavailable: boolean;
  onSend: (
    prompt: string,
    id: string,
    wakeSleeping: boolean,
  ) => Promise<boolean>;
  onStop: () => void;
}) {
  const [draft, setDraft] = useState('');
  const [submitted, setSubmitted] = useState('');
  const requestId = useRef('');
  const task = detail.task;
  const [wakeSleeping, setWakeSleeping] = useState(task.wakeSleeping || false);
  const active = taskActive(task.status);
  const waiting =
    !!submitted && !task.messages?.some((row) => row.id === submitted);
  const computer = task.computer;
  const host = computer
    ? machineLabel(computer.machine, fleet(state))
    : 'Assistant computer';
  const commands = detail.events.filter(
    (event) => event.kind === 'command' || event.kind === 'command-result',
  );
  async function send() {
    if (!draft.trim() || active || busy || unavailable || waiting) return;
    requestId.current ||= crypto.randomUUID().replaceAll('-', '').slice(0, 24);
    if (await onSend(draft, requestId.current, wakeSleeping)) {
      setSubmitted(requestId.current);
      requestId.current = '';
      setDraft('');
    }
  }
  return (
    <div className="assistant-conversation">
      <div className="task-detail-heading">
        <div>
          <h2>{task.title}</h2>
          <p className="task-status">
            <StateMark form={active ? 'live' : 'idle'} />
            {active ? 'Working' : 'Ready to chat'}
          </p>
        </div>
        {active && (
          <Button
            variant="outline"
            disabled={busy || task.status === 'stopping'}
            onClick={onStop}
          >
            <Square aria-hidden="true" /> Stop reply
          </Button>
        )}
      </div>
      <div className="assistant-computer">
        <p>
          Commands run on <strong>{host}</strong> as{' '}
          {computer?.user || 'the owner'}.
        </p>
        <p className="helper">Model: {model}</p>
        {computer && (
          <p className="helper">
            {computer.hostname} / {computer.platform} {computer.architecture}
          </p>
        )}
      </div>
      {task.error && <ErrorBox message={task.error} />}
      {active && task.preparation && (
        <output className="task-phase">{task.preparation}</output>
      )}
      <div className="assistant-messages" aria-label="Assistant conversation">
        {task.messages?.map((message) => (
          <article
            key={message.id}
            className="assistant-message"
            data-role={message.role}
          >
            <strong>{message.role === 'user' ? 'You' : 'Hermes'}</strong>
            {message.content ? (
              message.role === 'user' ? (
                <p className="task-prompt">{message.content}</p>
              ) : (
                <Markdown
                  content={message.content}
                  running={message.status === 'running'}
                />
              )
            ) : (
              <p className="helper">
                {message.status === 'running'
                  ? 'Thinking and working…'
                  : 'No reply was completed.'}
              </p>
            )}
            {['failed', 'cancelled', 'interrupted'].includes(
              message.status,
            ) && <p className="helper">This reply did not finish.</p>}
          </article>
        ))}
      </div>
      {!!commands.length && (
        <details className="task-evidence assistant-commands">
          <summary>
            Commands and results (
            {commands.filter((row) => row.kind === 'command').length})
          </summary>
          {commands.map((event) => (
            <div key={event.id}>
              <p className="helper">
                {event.kind === 'command'
                  ? `Command on ${host}`
                  : 'Command result'}
              </p>
              <pre>{event.message}</pre>
            </div>
          ))}
        </details>
      )}
      {task.historyLimited && (
        <p className="helper">
          The assistant is using the most recent part of this conversation.
          Earlier messages remain visible here.
        </p>
      )}
      <form
        className="assistant-composer"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <TaskWakeOption
          state={state}
          models={[task.coordinator]}
          checked={wakeSleeping}
          disabled={busy || active || waiting}
          onChange={(value) => {
            setWakeSleeping(value);
            requestId.current = '';
          }}
        />
        <Textarea
          aria-label="Message your assistant"
          placeholder="Ask a question or describe what you want done on this computer."
          rows={3}
          maxLength={12000}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            requestId.current = '';
          }}
          onKeyDown={(event) => {
            if (
              event.key === 'Enter' &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              void send();
            }
          }}
        />
        <Button
          type="submit"
          disabled={busy || unavailable || active || waiting || !draft.trim()}
        >
          <Send aria-hidden="true" />{' '}
          {busy || waiting ? 'Sending…' : 'Send message'}
        </Button>
      </form>
      <p className="helper">
        Direct access to {host}. Requested file and command changes apply to
        this computer.
      </p>
    </div>
  );
}
