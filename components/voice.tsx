'use client';
/* oxlint-disable jsx-a11y/media-has-caption -- Each take plays beside the words it speaks. */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, Square } from 'lucide-react';
import { Button } from './ui/button';
import { Checkbox } from './ui/checkbox';
import { Input } from './ui/input';
import { Textarea } from './ui/textarea';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from './ui/dialog';
import { Busy, Choice, ErrorBox } from './deck-controls';
import { StateMark, type StateForm } from './instruments';
import { MemoryCancelled, useModelMemory } from './model-memory';
import type { ConfirmAction } from './library';
import { DeckError, deckApi } from '@/lib/deck-api';
import { fleet, machineLabel, modelTitle } from '@/lib/machines';
import type { DeckState, Model } from '@/lib/deck-types';
import {
  base64,
  chosenTake,
  sampleWav,
  scriptText,
  voiceUrl,
  wrapWords,
  type SavedVoice,
  type Script,
  type ScriptLine,
  type Take,
  type VoiceIndex,
} from '@/lib/voice';

const OWN_VOICE = 'model';
const TAG_LABELS: Record<string, string> = {
  whisper: 'Whisper',
  emphasis: 'Emphasis',
  soft: 'Soft',
  fast: 'Fast',
  slow: 'Slow',
  stress: 'Stress',
  forceful: 'Forceful',
};
const TAKE_FORMS: Record<Take['state'], StateForm> = {
  rendering: 'changing',
  ready: 'live',
  failed: 'unavailable',
};
type Memory = ReturnType<typeof useModelMemory>;

export function VoiceStudio({
  state,
  confirm,
}: {
  state: DeckState;
  confirm: (action: ConfirmAction) => void;
}) {
  const known = fleet(state);
  const memory = useModelMemory(known);
  const [index, setIndex] = useState<VoiceIndex>();
  const [script, setScript] = useState<Script>();
  const [error, setError] = useState('');
  const [adding, setAdding] = useState(false);
  const [creating, setCreating] = useState(false);
  const [loading, setLoading] = useState(false);
  const [modelId, setModelId] = useState('');
  const speechModels = state.models.filter((m) => m.capabilities?.speech);
  const model =
    speechModels.find((m) => m.id === modelId) ??
    speechModels.find((m) => state.running.includes(m.id)) ??
    speechModels[0];
  const loaded = !!model && state.running.includes(model.id);

  const refresh = useCallback(async () => {
    try {
      setIndex(await deckApi<VoiceIndex>('voice'));
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => {
    void refresh();
  }, [refresh]);

  const rendering = !!script?.lines.some((l) =>
    l.takes.some((t) => t.state === 'rendering'),
  );
  const scriptId = script?.id;
  useEffect(() => {
    if (!rendering || !scriptId) return;
    let current = true;
    const timer = setInterval(async () => {
      try {
        const latest = await deckApi<Script>('voice/scripts/' + scriptId);
        if (current) setScript(latest);
      } catch (e) {
        if (current) setError((e as Error).message);
      }
    }, 2000);
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [rendering, scriptId]);

  async function open(id: string) {
    try {
      setScript(await deckApi<Script>('voice/scripts/' + id));
      setCreating(false);
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function load() {
    if (!model) return;
    setLoading(true);
    try {
      await memory.run('models/load', { model: model.id });
    } catch (e) {
      if (!(e instanceof MemoryCancelled)) setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }
  function deleteVoice(voice: SavedVoice) {
    confirm({
      title: `Delete the voice ${voice.name}?`,
      description:
        'Its recorded sample is deleted. Scripts that use it keep their takes but need another voice for new ones.',
      label: 'Delete voice',
      cancel: 'Keep it',
      action: async () => {
        await deckApi('voice/voices/' + voice.id, 'DELETE');
        await refresh();
      },
    });
  }

  return (
    <div className="voice-page">
      <header className="voice-heading">
        <h1>Voice</h1>
        <p>
          Write a script, render each line in a saved voice, and keep the takes
          you like.
        </p>
      </header>
      {error && <ErrorBox message={error} retry={() => void refresh()} />}
      <div className="voice-model">
        {model ? (
          <>
            <StateMark
              form={loaded ? 'live' : 'idle'}
              label={loaded ? 'Loaded' : 'Not loaded'}
            />
            <div>
              {speechModels.length > 1 ? (
                <Choice
                  label="Voice model"
                  value={model.id}
                  onChange={setModelId}
                  options={speechModels.map((m) => ({
                    value: m.id,
                    label: modelTitle(m, known),
                  }))}
                />
              ) : (
                <strong>{modelTitle(model, known)}</strong>
              )}
              <p>
                {loaded
                  ? 'Loaded and ready for takes.'
                  : 'Not loaded. Loading it may unload other models; you choose which.'}
              </p>
            </div>
            {!loaded && (
              <Button
                size="sm"
                disabled={loading || state.locked}
                onClick={() => void load()}
              >
                {loading ? 'Loading' : 'Load voice model'}
              </Button>
            )}
          </>
        ) : (
          <>
            <StateMark form="unavailable" label="No voice model" />
            <p>
              No voice model is installed, so takes cannot be rendered. Add Fish
              Audio Drama 3 to the catalog on {machineLabel('head', known)},
              then refresh.
            </p>
          </>
        )}
      </div>
      {!index ? (
        !error && <Busy label="Reading voices and scripts" />
      ) : (
        <div className="voice-layout">
          <aside className="voice-side">
            <section aria-labelledby="voice-voices">
              <div className="voice-section-head">
                <h2 id="voice-voices">Voices</h2>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setAdding(true)}
                >
                  Add a voice
                </Button>
              </div>
              {!index.voices.length ? (
                <p>
                  No saved voices yet. Read a short passage aloud, and takes
                  will sound like you.
                </p>
              ) : (
                <ul className="voice-list">
                  {index.voices.map((v) => (
                    <li key={v.id}>
                      <div className="voice-row-head">
                        <strong>{v.name}</strong>
                        <span>{v.seconds.toFixed(1)} s sample</span>
                      </div>
                      <audio
                        controls
                        preload="none"
                        src={voiceUrl(`voice/voices/${v.id}/sample`)}
                        aria-label={`Sample of ${v.name}`}
                      />
                      <Button
                        size="xs"
                        variant="ghost"
                        onClick={() => deleteVoice(v)}
                      >
                        Delete voice
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <section aria-labelledby="voice-scripts">
              <div className="voice-section-head">
                <h2 id="voice-scripts">Scripts</h2>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setScript(undefined);
                    setCreating(true);
                  }}
                >
                  New script
                </Button>
              </div>
              {!index.scripts.length ? (
                <p>No scripts yet. Start one and paste what you want read.</p>
              ) : (
                <ul className="voice-list">
                  {index.scripts.map((s) => (
                    <li key={s.id}>
                      <button
                        type="button"
                        className="voice-script-link"
                        aria-current={script?.id === s.id ? 'true' : undefined}
                        onClick={() => void open(s.id)}
                      >
                        <strong>{s.title}</strong>
                        <span>
                          {s.lines} {s.lines === 1 ? 'line' : 'lines'}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </aside>
          <div className="voice-main">
            {script ? (
              <ScriptEditor
                key={script.id}
                script={script}
                index={index}
                model={model}
                locked={state.locked}
                memory={memory}
                confirm={confirm}
                onScript={setScript}
                onDeleted={() => {
                  setScript(undefined);
                  void refresh();
                }}
              />
            ) : creating || !index.scripts.length ? (
              <NewScript
                voices={index.voices}
                onCreated={(created) => {
                  setScript(created);
                  setCreating(false);
                  void refresh();
                }}
              />
            ) : (
              <p className="voice-pick">
                Choose a script on the left, or start a new one.
              </p>
            )}
          </div>
        </div>
      )}
      {index && (
        <AddVoice
          open={adding}
          index={index}
          onClose={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            void refresh();
          }}
        />
      )}
      {memory.dialog}
    </div>
  );
}

function voiceOptions(voices: SavedVoice[]) {
  return [
    ...voices.map((v) => ({ value: v.id, label: v.name })),
    { value: OWN_VOICE, label: 'Model’s own voice (changes every take)' },
  ];
}

function NewScript({
  voices,
  onCreated,
}: {
  voices: SavedVoice[];
  onCreated: (script: Script) => void;
}) {
  const [title, setTitle] = useState('');
  const [voice, setVoice] = useState(voices[0]?.id ?? OWN_VOICE);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function create() {
    setBusy(true);
    setError('');
    try {
      onCreated(
        await deckApi<Script>('voice/scripts', 'POST', {
          title,
          voice: voice === OWN_VOICE ? null : voice,
          text,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="voice-form"
      onSubmit={(e) => {
        e.preventDefault();
        void create();
      }}
    >
      <h2>New script</h2>
      <label htmlFor="voice-new-title">Title</label>
      <Input
        id="voice-new-title"
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        maxLength={120}
        placeholder="Mini ITX build intro"
        required
      />
      <label>
        Voice
        <Choice
          label="Voice"
          value={voice}
          onChange={setVoice}
          options={voiceOptions(voices)}
        />
      </label>
      <label htmlFor="voice-new-text">Script</label>
      <Textarea
        id="voice-new-text"
        value={text}
        onChange={(e) => setText(e.target.value)}
        rows={10}
        placeholder={
          'One line per take.\n[calm, close to the mic] Every line can start with a direction.'
        }
        required
      />
      <p>
        Each line becomes its own take. Put a direction in square brackets
        before the words it applies to, written like a note to a voice actor.
      </p>
      {error && <ErrorBox message={error} />}
      <Button type="submit" disabled={busy || !title.trim() || !text.trim()}>
        {busy ? 'Creating' : 'Create script'}
      </Button>
    </form>
  );
}

function ScriptEditor({
  script,
  index,
  model,
  locked,
  memory,
  confirm,
  onScript,
  onDeleted,
}: {
  script: Script;
  index: VoiceIndex;
  model?: Model;
  locked: boolean;
  memory: Memory;
  confirm: (action: ConfirmAction) => void;
  onScript: (script: Script) => void;
  onDeleted: () => void;
}) {
  const [title, setTitle] = useState(script.title);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState('');
  const [exporting, setExporting] = useState(false);
  const [updateError, setUpdateError] = useState('');
  const [exportError, setExportError] = useState('');
  async function update(body: Record<string, unknown>) {
    setUpdateError('');
    try {
      onScript(
        await deckApi<Script>('voice/scripts/' + script.id, 'PUT', body),
      );
      return true;
    } catch (e) {
      setUpdateError((e as Error).message);
      return false;
    }
  }
  async function exportAudio() {
    setExporting(true);
    setExportError('');
    try {
      const response = await fetch(
        `/api/deck/voice/scripts/${script.id}/export`,
        { cache: 'no-store' },
      );
      if (!response.ok) {
        const data = (await response.json().catch(() => null)) as {
          error?: { message?: string };
        } | null;
        throw new DeckError(
          data?.error?.message || 'The export did not finish. Try again.',
          response.status,
        );
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download =
        (script.title.replace(/[^\w -]+/g, '').trim() || 'script') + '.wav';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setExportError((e as Error).message);
    } finally {
      setExporting(false);
    }
  }
  function remove() {
    confirm({
      title: `Delete the script ${script.title}?`,
      description: 'Its lines and every take are deleted.',
      label: 'Delete script',
      cancel: 'Keep it',
      action: async () => {
        await deckApi('voice/scripts/' + script.id, 'DELETE');
        onDeleted();
      },
    });
  }
  const voice = script.voice ?? OWN_VOICE;
  return (
    <article className="voice-script">
      <div className="voice-script-head">
        <label htmlFor="voice-title">Title</label>
        <Input
          id="voice-title"
          value={title}
          maxLength={120}
          onChange={(e) => setTitle(e.target.value)}
          onBlur={() => {
            if (title.trim() && title !== script.title) void update({ title });
          }}
        />
        <label>
          Voice
          <Choice
            label="Voice"
            value={voice}
            onChange={(v) => void update({ voice: v === OWN_VOICE ? null : v })}
            options={voiceOptions(index.voices)}
          />
        </label>
        {script.voice && !index.voices.some((v) => v.id === script.voice) && (
          <p>This script’s voice was deleted. Choose another voice.</p>
        )}
        {updateError && <ErrorBox message={updateError} />}
      </div>
      {editing ? (
        <div className="voice-form">
          <label htmlFor="voice-edit-text">Script</label>
          <Textarea
            id="voice-edit-text"
            value={text}
            rows={12}
            onChange={(e) => setText(e.target.value)}
          />
          <p>Lines you leave unchanged keep their takes.</p>
          <div className="voice-actions">
            <Button
              onClick={async () => {
                if (await update({ text })) setEditing(false);
              }}
              disabled={!text.trim()}
            >
              Save script
            </Button>
            <Button variant="outline" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <>
          <p className="voice-hint">
            Select words in a line to tag them. To change a line’s next take,
            rewrite its direction like a note to an actor, or keep the delivery
            of a take you like.
          </p>
          <ol className="voice-lines">
            {script.lines.map((line, n) => (
              <LineEditor
                key={line.id}
                number={n + 1}
                script={script}
                line={line}
                tags={index.wordTags}
                model={model}
                locked={locked}
                memory={memory}
                onScript={onScript}
              />
            ))}
          </ol>
          {exportError && <ErrorBox message={exportError} />}
          <div className="voice-actions">
            <Button disabled={exporting} onClick={() => void exportAudio()}>
              {exporting ? 'Joining takes' : 'Export script audio'}
            </Button>
            <Button
              variant="outline"
              onClick={() => {
                setText(scriptText(script));
                setEditing(true);
              }}
            >
              Edit script text
            </Button>
            <Button variant="ghost" onClick={remove}>
              Delete script
            </Button>
          </div>
          <p>
            Export joins each line’s chosen take, or its newest finished one,
            into one WAV file.
          </p>
        </>
      )}
    </article>
  );
}

function LineEditor({
  number,
  script,
  line,
  tags,
  model,
  locked,
  memory,
  onScript,
}: {
  number: number;
  script: Script;
  line: ScriptLine;
  tags: string[];
  model?: Model;
  locked: boolean;
  memory: Memory;
  onScript: (script: Script) => void;
}) {
  const [error, setError] = useState('');
  const [text, setText] = useState(line.text);
  const [direction, setDirection] = useState(line.direction);
  const [keep, setKeep] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const words = useRef<HTMLTextAreaElement>(null);
  useEffect(() => setText(line.text), [line.text]);
  useEffect(() => setDirection(line.direction), [line.direction]);
  const path = `voice/scripts/${script.id}/lines/${line.id}`;
  async function save(body: Record<string, unknown>) {
    onScript(await deckApi<Script>(path, 'PUT', body));
  }
  async function saveDrafts() {
    const changed = {
      ...(text !== line.text ? { text } : {}),
      ...(direction !== line.direction ? { direction } : {}),
    };
    if (Object.keys(changed).length) await save(changed);
  }
  function wrap(tag: string) {
    const field = words.current;
    if (!field) return;
    const wrapped = wrapWords(
      text,
      field.selectionStart,
      field.selectionEnd,
      tag,
    );
    if (!wrapped) {
      setError('Select the words to tag first, then choose the tag.');
      return;
    }
    setText(wrapped.text);
    requestAnimationFrame(() =>
      field.setSelectionRange(wrapped.start, wrapped.end),
    );
  }
  async function render() {
    if (!model) return;
    setBusy(true);
    setError('');
    try {
      await saveDrafts();
      onScript(
        await memory.run<Script>(path + '/takes', {
          model: model.id,
          ...(keep ? { keep } : {}),
        }),
      );
    } catch (e) {
      if (!(e instanceof MemoryCancelled)) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function act(action: () => Promise<void>) {
    setError('');
    try {
      await action();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const numbered = line.takes.map((take, i) => ({ take, n: i + 1 }));
  const chosen = chosenTake(line);
  const kept = numbered.find((t) => t.take.id === keep);
  return (
    <li className="voice-line">
      <div className="voice-line-number">{number}</div>
      <div className="voice-line-body">
        <label className="sr-only" htmlFor={'line-' + line.id}>
          Line {number}
        </label>
        <div className="voice-words">
          <Textarea
            id={'line-' + line.id}
            ref={words}
            value={text}
            rows={2}
            onChange={(e) => setText(e.target.value)}
            onBlur={() => {
              if (text.trim() && text !== line.text)
                void act(() => save({ text }));
            }}
          />
          <div className="voice-tags" aria-label="Tag selected words">
            {tags.map((tag) => (
              <Button
                key={tag}
                size="xs"
                variant="outline"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => wrap(tag)}
              >
                {TAG_LABELS[tag] ?? tag}
              </Button>
            ))}
          </div>
        </div>
        <label htmlFor={'direction-' + line.id}>Direction</label>
        <Input
          id={'direction-' + line.id}
          value={direction}
          maxLength={400}
          placeholder="calm, a little tired, close to the mic"
          onChange={(e) => setDirection(e.target.value)}
          onBlur={() => {
            if (direction !== line.direction)
              void act(() => save({ direction }));
          }}
        />
        {kept && (
          <p className="voice-kept">
            The next take keeps the delivery of take {kept.n}.{' '}
            <Button size="xs" variant="ghost" onClick={() => setKeep(null)}>
              Stop keeping it
            </Button>
          </p>
        )}
        <div className="voice-actions">
          <Button
            size="sm"
            disabled={busy || locked || !model || !text.trim()}
            onClick={() => void render()}
          >
            {busy
              ? 'Starting'
              : line.takes.length
                ? 'Render another take'
                : 'Render take'}
          </Button>
        </div>
        {error && <ErrorBox message={error} />}
        {numbered.length > 0 && (
          <ol className="voice-takes" aria-label={`Takes of line ${number}`}>
            {[...numbered].reverse().map(({ take, n }) => (
              <TakeRow
                key={take.id}
                take={take}
                n={n}
                chosen={chosen?.id === take.id}
                picked={line.picked === take.id}
                keptFrom={numbered.find((t) => t.take.id === take.keep)?.n}
                onPick={() =>
                  void act(() =>
                    save({ picked: line.picked === take.id ? null : take.id }),
                  )
                }
                onKeep={() => setKeep(take.id)}
                onDelete={() =>
                  void act(async () => {
                    if (keep === take.id) setKeep(null);
                    onScript(
                      await deckApi<Script>(
                        `${path}/takes/${take.id}`,
                        'DELETE',
                      ),
                    );
                  })
                }
              />
            ))}
          </ol>
        )}
      </div>
    </li>
  );
}

function TakeRow({
  take,
  n,
  chosen,
  picked,
  keptFrom,
  onPick,
  onKeep,
  onDelete,
}: {
  take: Take;
  n: number;
  chosen: boolean;
  picked: boolean;
  keptFrom?: number;
  onPick: () => void;
  onKeep: () => void;
  onDelete: () => void;
}) {
  return (
    <li className="voice-take" data-state={take.state}>
      <div className="voice-take-head">
        <StateMark form={TAKE_FORMS[take.state]} />
        <strong>Take {n}</strong>
        {take.seconds != null && <span>{take.seconds.toFixed(1)} s</span>}
        {chosen && (
          <span>
            {picked
              ? 'Chosen for export'
              : 'Exported unless you choose another'}
          </span>
        )}
      </div>
      {(take.direction || keptFrom) && (
        <p className="voice-take-note">
          {take.direction && <>Direction: {take.direction}. </>}
          {keptFrom && <>Kept the delivery of take {keptFrom}.</>}
        </p>
      )}
      {take.state === 'rendering' && (
        <p className="voice-take-note">
          Rendering. If the model has to load first, this takes a few minutes.
        </p>
      )}
      {take.state === 'failed' && (
        <p className="voice-take-error">{take.error}</p>
      )}
      {take.state === 'ready' && (
        <audio
          controls
          preload="none"
          src={voiceUrl('voice/takes/' + take.id)}
          aria-label={`Take ${n}`}
        />
      )}
      {take.state !== 'rendering' && (
        <div className="voice-actions">
          {take.state === 'ready' && (
            <>
              <Button
                size="xs"
                variant={picked ? 'default' : 'outline'}
                aria-pressed={picked}
                onClick={onPick}
              >
                {picked ? 'Chosen' : 'Use this take'}
              </Button>
              <Button size="xs" variant="outline" onClick={onKeep}>
                Keep this delivery
              </Button>
            </>
          )}
          <Button size="xs" variant="ghost" onClick={onDelete}>
            Delete take
          </Button>
        </div>
      )}
    </li>
  );
}

function AddVoice({
  open,
  index,
  onClose,
  onSaved,
}: {
  open: boolean;
  index: VoiceIndex;
  onClose: () => void;
  onSaved: (voice: SavedVoice) => void;
}) {
  const [low, high] = index.sampleSeconds;
  const [name, setName] = useState('');
  const [transcript, setTranscript] = useState('');
  const [consent, setConsent] = useState(false);
  const [sample, setSample] = useState<{
    wav: ArrayBuffer;
    seconds: number;
    url: string;
  }>();
  const [recording, setRecording] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const recorder = useRef<MediaRecorder | null>(null);
  const stopTimer = useRef<ReturnType<typeof setInterval> | null>(null);

  const reset = useCallback(() => {
    recorder.current?.stream.getTracks().forEach((t) => t.stop());
    recorder.current = null;
    if (stopTimer.current) clearInterval(stopTimer.current);
    setRecording(false);
    setElapsed(0);
  }, []);
  useEffect(() => reset, [reset]);
  useEffect(
    () => () => {
      if (sample) URL.revokeObjectURL(sample.url);
    },
    [sample],
  );

  async function prepare(source: Blob, fromPassage: boolean) {
    setError('');
    try {
      const prepared = await sampleWav(source);
      if (prepared.seconds < low || prepared.seconds > high)
        throw new Error(
          `This sample is ${prepared.seconds.toFixed(1)} s long. Use one between ${low} and ${high} seconds; 10 to 30 seconds works best.`,
        );
      setSample({
        ...prepared,
        url: URL.createObjectURL(
          new Blob([prepared.wav], { type: 'audio/wav' }),
        ),
      });
      if (fromPassage) setTranscript(index.passage);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function record() {
    setError('');
    let stream: MediaStream;
    try {
      // Raw input clones best: no echo cancelling, noise gate or gain riding.
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false,
        },
      });
    } catch {
      setError(
        'The microphone is not available. Allow microphone access for this site in the browser, then record again.',
      );
      return;
    }
    const chunks: Blob[] = [];
    const media = new MediaRecorder(stream);
    media.ondataavailable = (e) => chunks.push(e.data);
    media.onstop = () => {
      reset();
      void prepare(new Blob(chunks, { type: media.mimeType }), true);
    };
    recorder.current = media;
    media.start();
    setRecording(true);
    const started = Date.now();
    stopTimer.current = setInterval(() => {
      const seconds = (Date.now() - started) / 1000;
      setElapsed(seconds);
      if (seconds >= high) media.stop();
    }, 200);
  }
  async function save() {
    if (!sample) return;
    setBusy(true);
    setError('');
    try {
      onSaved(
        await deckApi<SavedVoice>('voice/voices', 'POST', {
          name,
          transcript,
          consent,
          audio: base64(sample.wav),
        }),
      );
      setName('');
      setTranscript('');
      setConsent(false);
      setSample(undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (!value) {
          // Closing mid-recording throws the recording away.
          if (recorder.current) recorder.current.onstop = null;
          recorder.current?.stop();
          reset();
          onClose();
        }
      }}
    >
      <DialogContent className="voice-dialog">
        <DialogHeader>
          <DialogTitle>Add a voice</DialogTitle>
          <DialogDescription>
            Record yourself reading the passage below, or choose a clean
            recording of {low} to {high} seconds. One speaker, no music.
          </DialogDescription>
        </DialogHeader>
        <div className="voice-form">
          <label htmlFor="voice-name">Name</label>
          <Input
            id="voice-name"
            value={name}
            maxLength={60}
            placeholder="My voice, studio mic"
            onChange={(e) => setName(e.target.value)}
          />
          <blockquote className="voice-passage">{index.passage}</blockquote>
          <div className="voice-actions">
            {recording ? (
              <Button onClick={() => recorder.current?.stop()}>
                <Square aria-hidden="true" />
                Stop recording, {elapsed.toFixed(0)} s
              </Button>
            ) : (
              <Button variant="outline" onClick={() => void record()}>
                <Mic aria-hidden="true" />
                {sample ? 'Record again' : 'Record the passage'}
              </Button>
            )}
            <label className="voice-file">
              Or choose a file
              <Input
                type="file"
                accept="audio/*"
                disabled={recording}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void prepare(file, false);
                }}
              />
            </label>
          </div>
          {sample && (
            <>
              <audio controls src={sample.url} aria-label="Recorded sample" />
              <p>{sample.seconds.toFixed(1)} s, mono, 44.1 kHz.</p>
            </>
          )}
          <label htmlFor="voice-transcript">What the sample says</label>
          <Textarea
            id="voice-transcript"
            value={transcript}
            rows={4}
            onChange={(e) => setTranscript(e.target.value)}
            placeholder="Type the sample’s words exactly, including any you changed while reading."
          />
          <label className="voice-consent">
            <Checkbox
              checked={consent}
              onCheckedChange={(value) => setConsent(value === true)}
            />
            This is my voice, or its speaker agreed to have it cloned.
          </label>
          {error && <ErrorBox message={error} />}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={
              busy ||
              recording ||
              !sample ||
              !name.trim() ||
              !transcript.trim() ||
              !consent
            }
            onClick={() => void save()}
          >
            {busy ? 'Saving' : 'Save voice'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
