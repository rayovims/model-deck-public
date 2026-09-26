'use client';
/* oxlint-disable next/no-img-element -- Studio images stream from the owner's own machines through the authenticated proxy, never an image service. */
/* oxlint-disable jsx-a11y/media-has-caption -- Duet Studio renders carry no caption tracks to offer. */
import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowUpRight, Clapperboard, Square } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { Busy, Choice, EmptyView, ErrorBox, useRemote } from './deck-controls';
import { InstrumentRow, StateMark } from './instruments';
import { memoryReading } from './machines';
import type { ConfirmAction } from './library';
import { deckApi, DeckError } from '@/lib/deck-api';
import { fleet, type Fleet } from '@/lib/machines';
import type { DeckState } from '@/lib/deck-types';
import {
  groupLoad,
  JOB_WORDS,
  jobForm,
  rowMemory,
  rowReading,
  runLabel,
  running,
  span,
  STUDIO_STEPS,
  stepForm,
  stepWords,
  studioMachineGroups,
  studioUrl,
  thumbOf,
  thumbUrl,
  timecode,
  type StudioCharacter,
  type StudioDeepSeek,
  type StudioJob,
  type StudioJobLog,
  type StudioMachines,
  type StudioProject,
  type StudioProjectRow,
  type StudioProjects,
  type StudioStep,
} from '@/lib/studio';

type Props = {
  state: DeckState;
  refresh: () => void;
  confirm: (action: ConfirmAction) => void;
  onMachine: (id: string) => void;
};

function edited(seconds: number | null | undefined) {
  if (!seconds) return '—';
  const time = new Date(seconds * 1000);
  return time.toDateString() === new Date().toDateString()
    ? 'Today ' +
        time.toLocaleTimeString(undefined, {
          hour: 'numeric',
          minute: '2-digit',
        })
    : time.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
      });
}
function projectFromUrl() {
  const name = new URL(window.location.href).searchParams.get('project');
  return name && /^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/.test(name) ? name : null;
}

export function Studio({ state, refresh, confirm, onMachine }: Props) {
  const [project, setProject] = useState<string | null>(null);
  // Shots chosen in the shot list are the shots the run panel runs.
  const [picked, setPicked] = useState<number[]>([]);
  useEffect(() => setProject(projectFromUrl()), []);
  const known = fleet(state);
  const studio = state.studio;
  function open(name: string | null) {
    setProject(name);
    setPicked([]);
    const url = new URL(window.location.href);
    if (name) url.searchParams.set('project', name);
    else url.searchParams.delete('project');
    window.history.replaceState(null, '', url);
  }
  if (!studio)
    return (
      <div className="page-body">
        <EmptyView
          icon={<Clapperboard aria-hidden="true" />}
          title="No Duet Studio connected"
          description="Studio drives renders on your own GPUs through Duet Studio. Add a studio entry with its address to the server configuration and restart the server to see your projects here."
        />
      </div>
    );
  const pc = known.machines.find((m) => m.id === studio.machine);
  const jobs = studio.jobs;
  return (
    <div className="studio-page">
      <div className="studio-main">
        {project ? (
          <ProjectPage
            key={project}
            name={project}
            jobs={jobs}
            picked={picked}
            onPick={setPicked}
            onBack={() => open(null)}
          />
        ) : (
          <>
            <div className="studio-heading">
              <h1>Studio</h1>
              <p>
                <StateMark form={studio.online ? 'live' : 'unavailable'} />
                {studio.online
                  ? `Duet Studio on ${pc?.label || 'the PC'}` +
                    (jobs.length
                      ? `, ${jobs.length} ${jobs.length === 1 ? 'job' : 'jobs'} running`
                      : ', nothing rendering')
                  : studio.problem}
              </p>
            </div>
            <ProjectList jobs={jobs} onOpen={open} />
          </>
        )}
      </div>
      <aside className="studio-rail" aria-label="Runs and machines">
        {project && (
          <RunPanel
            key={project}
            name={project}
            shots={picked}
            onShots={setPicked}
            refresh={refresh}
            confirm={confirm}
          />
        )}
        {!project && (
          <JobPanel
            project={null}
            confirm={confirm}
            refresh={refresh}
            revision={0}
          />
        )}
        <MachinesStrip
          state={state}
          known={known}
          confirm={confirm}
          onMachine={onMachine}
        />
      </aside>
    </div>
  );
}

function StepMarks({
  row,
  jobs,
  labelled = false,
}: {
  row: Pick<StudioProjectRow, 'name' | 'steps'> &
    Partial<Pick<StudioProjectRow, 'shots' | 'rendered' | 'upscaled'>>;
  jobs: { project: string; step: string | null }[];
  labelled?: boolean;
}) {
  return (
    <ol className="studio-steps" data-labelled={labelled || undefined}>
      {STUDIO_STEPS.map((step) => {
        const form = stepForm(step.id, row.steps, row.name, jobs);
        const counts =
          step.id === 'render' && row.shots
            ? { done: row.rendered || 0, of: row.shots }
            : step.id === 'upscale' && row.shots
              ? { done: row.upscaled || 0, of: row.shots }
              : undefined;
        const words = stepWords(step, form, counts);
        return (
          <li key={step.id} title={words}>
            <StateMark form={form} />
            {labelled && <span aria-hidden="true">{step.short}</span>}
            <span className="sr-only">{words}</span>
          </li>
        );
      })}
    </ol>
  );
}

function ProjectList({
  jobs,
  onOpen,
}: {
  jobs: { project: string; step: string | null }[];
  onOpen: (name: string) => void;
}) {
  const list = useRemote<StudioProjects>('studio/projects', 6000);
  if (list.error && !list.data)
    return <ErrorBox message={list.error.message} retry={list.refresh} />;
  if (!list.data) return <Busy label="Reading Duet Studio projects" />;
  const rows = [...list.data.projects].sort((a, b) => b.edited - a.edited);
  if (!rows.length)
    return (
      <EmptyView
        icon={<Clapperboard aria-hidden="true" />}
        title="No studio projects yet"
        description="Projects are created in Duet Studio on the PC from a song and two singer photos. Once one exists, its shots and renders appear here."
      />
    );
  return (
    <section className="studio-projects" aria-labelledby="studio-projects">
      <h2 id="studio-projects" className="sr-only">
        Projects
      </h2>
      {list.error && (
        <ErrorBox message={list.error.message} retry={list.refresh} />
      )}
      <Table className="studio-project-table">
        <TableHeader>
          <TableRow>
            <TableHead>Project</TableHead>
            <TableHead>Steps</TableHead>
            <TableHead className="numeric">Shots</TableHead>
            <TableHead className="numeric">Length</TableHead>
            <TableHead>Edited</TableHead>
            <TableHead>Final video</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.name} data-project={row.name}>
              <TableCell className="studio-project-cell">
                <span className="studio-thumb" aria-hidden="true">
                  {row.thumb && <img src={studioUrl(row.thumb)} alt="" />}
                </span>
                <span className="studio-project-name">
                  <button
                    type="button"
                    className="studio-open"
                    onClick={() => onOpen(row.name)}
                  >
                    {row.name}
                  </button>
                  <span>{row.error || row.status}</span>
                </span>
              </TableCell>
              <TableCell>
                <StepMarks row={row} jobs={jobs} />
              </TableCell>
              <TableCell className="numeric" data-label="Shots">
                {row.shots}
              </TableCell>
              <TableCell className="numeric" data-label="Length">
                {span(row.seconds)}
              </TableCell>
              <TableCell data-label="Edited">{edited(row.edited)}</TableCell>
              <TableCell data-label="Final video">
                {row.final ? (
                  <a
                    className="studio-link"
                    href={studioUrl(row.final)}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Watch
                    <ArrowUpRight aria-hidden="true" />
                  </a>
                ) : (
                  '—'
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <p className="studio-legend">
        Steps, left to right: separate vocals, split singers, swap voices,
        keyframes, render, upscale and assemble. A solid mark is done, a dashed
        one is running now.
      </p>
    </section>
  );
}

function Singer({
  side,
  name,
  singer,
}: {
  side: 'Left' | 'Right';
  name: string;
  singer: StudioCharacter | undefined;
}) {
  const semitones = singer?.semitones || 0;
  const voice = singer?.voice
    ? 'Sung with a voice sample' +
      (semitones
        ? `, ${Math.abs(semitones)} ${Math.abs(semitones) === 1 ? 'semitone' : 'semitones'} ${semitones > 0 ? 'up' : 'down'}`
        : '')
    : 'Keeps the voice from the song';
  return (
    <figure className="studio-singer">
      <span className="studio-singer-photo">
        {singer?.photo && (
          <img src={thumbUrl(name, singer.photo, 320)} alt={`${side} singer`} />
        )}
      </span>
      <figcaption>
        <strong>{side} singer</strong>
        <span>{singer?.describe || 'No description.'}</span>
        <span className="studio-muted">{voice}</span>
      </figcaption>
    </figure>
  );
}

function ProjectPage({
  name,
  jobs,
  picked,
  onPick,
  onBack,
}: {
  name: string;
  jobs: { project: string; step: string | null }[];
  picked: number[];
  onPick: (shots: number[]) => void;
  onBack: () => void;
}) {
  const busy = jobs.some((job) => job.project === name);
  const detail = useRemote<StudioProject>(
    'studio/projects/' + name,
    busy ? 5000 : 15000,
  );
  const data = detail.data;
  const specs = data?.project.shots || [];
  const shots = specs.map((spec, index) => {
    const row = data?.shots.find((s) => s.shot === index + 1);
    const keyframe = data?.keyframes.find((k) => k.shot === index + 1);
    return { number: index + 1, spec, row, keyframe };
  });
  const seconds = specs.length
    ? specs[specs.length - 1].end - specs[0].start
    : null;
  return (
    <>
      <div className="studio-heading">
        <Button variant="ghost" size="sm" onClick={onBack}>
          <ArrowLeft aria-hidden="true" />
          All projects
        </Button>
        <h1>{name}</h1>
        {data && (
          <p>
            {specs.length} {specs.length === 1 ? 'shot' : 'shots'} over{' '}
            {span(seconds)}, edited {edited(data.edited).toLowerCase()}
          </p>
        )}
      </div>
      {detail.error && (
        <ErrorBox message={detail.error.message} retry={detail.refresh} />
      )}
      {!data && !detail.error && <Busy label={`Reading ${name}`} />}
      {data && (
        <div className="studio-sections">
          <StepMarks row={{ name, steps: data.steps }} jobs={jobs} labelled />
          {data.final && (
            <section aria-labelledby="studio-final">
              <h2 id="studio-final">Final video</h2>
              <video
                className="studio-final"
                controls
                preload="metadata"
                poster={studioUrl(data.final_preview)}
                src={studioUrl(data.final)}
              />
            </section>
          )}
          <section aria-labelledby="studio-singers">
            <h2 id="studio-singers">Singers</h2>
            <div className="studio-singers">
              <Singer
                side="Left"
                name={name}
                singer={data.project.characters?.left}
              />
              <Singer
                side="Right"
                name={name}
                singer={data.project.characters?.right}
              />
            </div>
          </section>
          <section aria-labelledby="studio-shots">
            <h2 id="studio-shots">Shot list</h2>
            {shots.length ? (
              <ShotTable shots={shots} picked={picked} onPick={onPick} />
            ) : (
              <p className="studio-muted">
                This project has no shots yet. Add them in Duet Studio on the
                PC.
              </p>
            )}
          </section>
          <section aria-labelledby="studio-keyframes">
            <h2 id="studio-keyframes">Keyframes</h2>
            {data.keyframes.length ? (
              <ul className="studio-sheet">
                {data.keyframes.map((k) => (
                  <li key={k.shot}>
                    <a href={studioUrl(k.url)} target="_blank" rel="noreferrer">
                      <img
                        src={thumbOf(k.url)}
                        alt={`Keyframe for shot ${k.shot}`}
                        loading="lazy"
                      />
                    </a>
                    <span>
                      Shot {k.shot}
                      {k.seed != null && (
                        <span className="studio-muted"> seed {k.seed}</span>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="studio-muted">
                No keyframes yet. Run Generate keyframes to draw one still per
                shot.
              </p>
            )}
          </section>
          <section aria-labelledby="studio-previews">
            <h2 id="studio-previews">Shot previews</h2>
            {data.shots.some((s) => s.preview) ? (
              <ul className="studio-sheet studio-previews">
                {data.shots
                  .filter((s) => s.preview)
                  .map((s) => {
                    const keyframe = data.keyframes.find(
                      (k) => k.shot === s.shot,
                    );
                    return (
                      <li key={s.shot}>
                        <video
                          controls
                          preload="none"
                          aria-label={`Shot ${s.shot} preview`}
                          poster={keyframe && thumbOf(keyframe.url)}
                          src={studioUrl(s.preview)}
                        />
                        <span>
                          Shot {s.shot}, {timecode(s.start)} to{' '}
                          {timecode(s.end)}
                          {s.upscaled && (
                            <span className="studio-muted"> upscaled</span>
                          )}
                        </span>
                      </li>
                    );
                  })}
              </ul>
            ) : (
              <p className="studio-muted">
                No shot is rendered yet. Rendered shots play here.
              </p>
            )}
          </section>
        </div>
      )}
    </>
  );
}

type ShotLine = {
  number: number;
  spec: { start: number; end: number; camera?: string; action?: string };
  row?: { rendered: boolean; upscaled: boolean };
  keyframe?: { url: string };
};

// A shot moves through keyframe, render and upscale; the row names how far it got.
function ShotProgress({ shot }: { shot: ShotLine }) {
  const words = shot.row?.upscaled
    ? 'Upscaled'
    : shot.row?.rendered
      ? 'Rendered'
      : shot.keyframe
        ? 'Keyframe'
        : 'Not started';
  return (
    <span className="studio-progress">
      <StateMark
        form={shot.row?.rendered || shot.row?.upscaled ? 'live' : 'idle'}
      />
      {words}
    </span>
  );
}

function ShotTable({
  shots,
  picked,
  onPick,
}: {
  shots: ShotLine[];
  picked: number[];
  onPick: (shots: number[]) => void;
}) {
  const all = picked.length === shots.length;
  return (
    <Table className="studio-shot-table">
      <TableHeader>
        <TableRow>
          <TableHead className="studio-pick">
            <Checkbox
              aria-label="Choose every shot to run"
              checked={all}
              indeterminate={!!picked.length && !all}
              onCheckedChange={(checked) =>
                onPick(checked ? shots.map((s) => s.number) : [])
              }
            />
          </TableHead>
          <TableHead className="numeric">Shot</TableHead>
          <TableHead className="numeric">Start</TableHead>
          <TableHead className="numeric">End</TableHead>
          <TableHead className="numeric">Length</TableHead>
          <TableHead>Camera</TableHead>
          <TableHead>Action</TableHead>
          <TableHead>Done</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {shots.map((shot) => (
          <TableRow
            key={shot.number}
            data-picked={picked.includes(shot.number) || undefined}
          >
            <TableCell className="studio-pick">
              <Checkbox
                aria-label={`Choose shot ${shot.number} to run`}
                checked={picked.includes(shot.number)}
                onCheckedChange={(checked) =>
                  onPick(
                    checked
                      ? [...picked, shot.number].sort((a, b) => a - b)
                      : picked.filter((n) => n !== shot.number),
                  )
                }
              />
            </TableCell>
            <TableCell className="numeric studio-shot-number">
              {shot.number}
            </TableCell>
            <TableCell className="numeric" data-label="Start">
              {timecode(shot.spec.start)}
            </TableCell>
            <TableCell className="numeric" data-label="End">
              {timecode(shot.spec.end)}
            </TableCell>
            <TableCell className="numeric" data-label="Length">
              {(shot.spec.end - shot.spec.start).toFixed(1)} s
            </TableCell>
            <TableCell className="studio-wrap" data-label="Camera">
              {shot.spec.camera || '—'}
            </TableCell>
            <TableCell className="studio-wrap" data-label="Action">
              {shot.spec.action || '—'}
            </TableCell>
            <TableCell data-label="Done">
              <ShotProgress shot={shot} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function RunPanel({
  name,
  shots,
  onShots,
  refresh,
  confirm,
}: {
  name: string;
  shots: number[];
  onShots: (shots: number[]) => void;
  refresh: () => void;
  confirm: (action: ConfirmAction) => void;
}) {
  const [steps, setSteps] = useState<StudioStep[]>([]),
    [where, setWhere] = useState('5090s'),
    [sending, setSending] = useState(false),
    [error, setError] = useState(''),
    [outside, setOutside] = useState(false),
    [revision, setRevision] = useState(0);
  const perShot = STUDIO_STEPS.some((s) => s.perShot && steps.includes(s.id));
  async function run(body: object, force = false) {
    setSending(true);
    setError('');
    setOutside(false);
    try {
      await deckApi(`studio/projects/${name}/run`, 'POST', { ...body, force });
      setRevision((n) => n + 1);
      refresh();
    } catch (e) {
      setError((e as Error).message);
      setOutside(e instanceof DeckError && !!e.outside);
    } finally {
      setSending(false);
    }
  }
  const chosen = {
    steps,
    shots: perShot ? shots : [],
    ...(steps.includes('upscale') ? { where } : {}),
  };
  return (
    <>
      <section className="studio-panel" aria-labelledby="studio-run">
        <h2 id="studio-run">Run</h2>
        <fieldset className="studio-run-steps">
          <legend className="sr-only">Steps to run</legend>
          {STUDIO_STEPS.map((step) => (
            <label key={step.id} className="studio-run-step">
              <Checkbox
                checked={steps.includes(step.id)}
                onCheckedChange={(checked) =>
                  setSteps((list) =>
                    checked
                      ? [...list, step.id]
                      : list.filter((s) => s !== step.id),
                  )
                }
              />
              {step.label}
            </label>
          ))}
        </fieldset>
        {steps.includes('upscale') && (
          <label className="field">
            <span className="field-title">Upscale on</span>
            <Choice
              label="Upscale on"
              value={where}
              onChange={setWhere}
              options={[
                { value: '5090s', label: 'The 5090s' },
                { value: 'sparks', label: 'The Sparks' },
                { value: 'all', label: 'The 5090s and the Sparks' },
              ]}
            />
          </label>
        )}
        <p className="studio-muted studio-run-shots">
          {!perShot
            ? 'Keyframes, render and upscale run per shot; the other steps run on the whole song.'
            : shots.length
              ? `${shots.length === 1 ? 'Shot' : 'Shots'} ${shots.join(', ')}, chosen in the shot list.`
              : 'Every shot. Choose shots in the shot list to run only those.'}
          {perShot && shots.length > 0 && (
            <>
              {' '}
              <Button variant="link" size="sm" onClick={() => onShots([])}>
                Run every shot
              </Button>
            </>
          )}
        </p>
        {error && (
          <ErrorBox message={error}>
            {outside && (
              <Button
                variant="outline"
                size="sm"
                disabled={sending}
                onClick={() => void run(chosen, true)}
              >
                Run anyway
              </Button>
            )}
          </ErrorBox>
        )}
        <div className="studio-run-actions">
          <Button
            disabled={sending || !steps.length}
            onClick={() => void run(chosen)}
          >
            {sending ? 'Starting…' : runLabel(steps)}
          </Button>
          <Button
            variant="outline"
            disabled={sending}
            onClick={() => void run({ steps: ['remaining'] })}
          >
            Run remaining steps
          </Button>
        </div>
      </section>
      <JobPanel
        project={name}
        confirm={confirm}
        refresh={refresh}
        revision={revision}
      />
    </>
  );
}

function useJobLog(project: string | null, revision: number) {
  const [log, setLog] = useState<{
    job: StudioJob | null;
    text: string;
    upscale: StudioJobLog['upscale'];
  } | null>(null);
  const [error, setError] = useState('');
  const [again, setAgain] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let cursor: { id: string; offset: number } | null = null;
    async function poll() {
      let wait = 6000;
      try {
        const query = new URLSearchParams(project ? { project } : {});
        if (cursor) {
          query.set('job', cursor.id);
          query.set('offset', String(cursor.offset));
        }
        const next = await deckApi<StudioJobLog>(
          'studio/job' + (query.size ? '?' + query : ''),
          'GET',
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        const same = !!cursor && cursor.id === next.job?.id;
        cursor =
          next.job && typeof next.offset === 'number'
            ? { id: next.job.id, offset: next.offset }
            : null;
        setLog((previous) => ({
          job: next.job,
          text: (same && previous ? previous.text : '') + (next.log || ''),
          upscale: next.upscale,
        }));
        setError('');
        if (next.job?.state === 'running') wait = 1500;
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, wait);
      }
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [project, revision, again]);
  return { log, error, refresh: () => setAgain((n) => n + 1) };
}

function JobPanel({
  project,
  confirm,
  refresh,
  revision,
}: {
  project: string | null;
  confirm: (action: ConfirmAction) => void;
  refresh: () => void;
  revision: number;
}) {
  const { log, error, refresh: reread } = useJobLog(project, revision);
  const tail = useRef<HTMLPreElement>(null);
  const [now, setNow] = useState(() => Date.now() / 1000);
  const job = log?.job;
  useEffect(() => {
    const box = tail.current;
    if (box && box.scrollHeight - box.scrollTop - box.clientHeight < 48)
      box.scrollTop = box.scrollHeight;
  }, [log?.text]);
  useEffect(() => {
    if (job?.state !== 'running') return;
    const timer = setInterval(() => setNow(Date.now() / 1000), 15000);
    return () => clearInterval(timer);
  }, [job?.state]);
  const lines = (log?.text || '').split('\n').slice(-400).join('\n');
  return (
    <section className="studio-panel" aria-labelledby="studio-job">
      <div className="studio-panel-head">
        <h2 id="studio-job">
          {job?.state === 'running' ? 'Running job' : 'Latest job'}
        </h2>
        {job?.state === 'running' && (
          <Button
            variant="destructive"
            size="sm"
            onClick={() =>
              confirm({
                title: 'Stop this studio job?',
                description: `${job.label} on ${job.project} stops now and its unfinished output is not saved. A render or keyframe prompt already sent to ComfyUI keeps running there until it finishes.`,
                label: 'Stop job',
                cancel: 'Keep it running',
                action: async () => {
                  await deckApi('studio/job/stop', 'POST', { job: job.id });
                  reread();
                  refresh();
                },
              })
            }
          >
            <Square aria-hidden="true" />
            Stop job
          </Button>
        )}
      </div>
      {error && <ErrorBox message={error} retry={reread} />}
      {!log && !error && <Busy label="Reading the job log" />}
      {log && !job && (
        <p className="studio-muted">
          Duet Studio has not run a job since it started. Choose steps and run
          them to see the log here.
        </p>
      )}
      {job && (
        <>
          <div className="studio-job-rows">
            <InstrumentRow
              title="Job"
              value={
                job.label +
                (job.project !== project ? ` on ${job.project}` : '')
              }
            />
            <InstrumentRow
              title="State"
              value={
                <span className="studio-job-state">
                  <StateMark form={jobForm(job.state)} />
                  {JOB_WORDS[job.state] || job.state}
                  {job.state === 'running' && job.current
                    ? `, ${STUDIO_STEPS.find((s) => s.id === job.current)?.label.toLowerCase() || job.current}`
                    : ''}
                </span>
              }
            />
            <InstrumentRow
              title={job.state === 'running' ? 'Running for' : 'Took'}
              value={running(
                ((job.ended || Math.max(now, job.started)) - job.started) / 60,
              )}
            />
          </div>
          {job.note && <p className="studio-muted">{job.note}</p>}
          {!!log.upscale?.length && (
            <ul className="studio-upscales">
              {log.upscale.map((u) => (
                <li key={u.name}>
                  <strong>{u.name}</strong>
                  <span>{u.tail.at(-1)}</span>
                </li>
              ))}
            </ul>
          )}
          <pre
            className="studio-log"
            ref={tail}
            role="log"
            aria-live="off"
            aria-label="Job log"
          >
            {lines || 'The log is empty so far.'}
          </pre>
        </>
      )}
    </section>
  );
}

function deepseekWords(deepseek: StudioDeepSeek) {
  return (
    (
      {
        running: 'Running on both Sparks',
        partly: 'Running on one Spark only',
        stopped: 'Stopped',
        unknown: 'State unknown while a Spark does not answer',
      } as Record<string, string>
    )[deepseek.state] || deepseek.state
  );
}

function MachinesStrip({
  state,
  known,
  confirm,
  onMachine,
}: {
  state: DeckState;
  known: Fleet;
  confirm: (action: ConfirmAction) => void;
  onMachine: (id: string) => void;
}) {
  const machines = useRemote<StudioMachines>('studio/machines', 5000);
  const [sending, setSending] = useState(false),
    [error, setError] = useState('');
  const deepseek = machines.data?.deepseek || state.studio?.deepseek || null;
  async function start() {
    setSending(true);
    setError('');
    try {
      await deckApi('studio/deepseek/start', 'POST', {});
      machines.refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  }
  const groups = studioMachineGroups(machines.data?.rows || [], known);
  return (
    <section className="studio-panel" aria-labelledby="studio-machines">
      <h2 id="studio-machines">Machines</h2>
      {machines.error && (
        <ErrorBox message={machines.error.message} retry={machines.refresh} />
      )}
      {!machines.data && !machines.error && (
        <Busy label="Reading the GPUs Duet Studio uses" />
      )}
      {machines.data && !groups.length && (
        <p className="studio-muted">
          Duet Studio is still taking its first reading of the GPUs.
        </p>
      )}
      <ul className="studio-machines">
        {groups.map((group) => {
          const load = groupLoad(group);
          const machine = group.machine;
          const memory = group.machine ? memoryReading(group.machine) : null;
          const online = group.rows.some((row) => row.online);
          const activity = [
            ...new Set(group.rows.flatMap((row) => row.activity || [])),
          ];
          return (
            <li key={group.id} className="studio-machine">
              <div className="studio-machine-head">
                <StateMark form={online ? 'live' : 'unavailable'} />
                {machine ? (
                  <button
                    type="button"
                    className="studio-machine-name"
                    onClick={() => onMachine(machine.id)}
                  >
                    {group.label}
                  </button>
                ) : (
                  <strong className="studio-machine-name">{group.label}</strong>
                )}
                <span className="studio-machine-figure">
                  <span className="figure">{load ?? '—'}</span>
                  {load != null && '%'}
                  <span className="studio-muted"> GPU load</span>
                </span>
              </div>
              <div className="studio-machine-rows">
                {group.rows.length > 1 &&
                  group.rows.map((row) => (
                    <InstrumentRow
                      key={row.name}
                      title={row.name}
                      value={rowReading(row)}
                    />
                  ))}
                {memory ? (
                  <InstrumentRow
                    title={memory.gpu ? 'GPU memory' : 'Memory'}
                    value={`${Math.round(memory.free)} GiB free of ${Math.round(memory.total)}`}
                  />
                ) : (
                  group.rows.length === 1 && (
                    <InstrumentRow
                      title="Memory"
                      value={rowMemory(group.rows[0])}
                    />
                  )
                )}
              </div>
              {group.rows
                .filter((row) => row.problem)
                .map((row) => (
                  <p key={row.name} className="studio-problem">
                    {row.problem}
                  </p>
                ))}
              {activity.length > 0 && (
                <ul className="studio-activity">
                  {activity.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
      {deepseek && (
        <div className="studio-deepseek">
          <InstrumentRow title="DeepSeek" value={deepseekWords(deepseek)} />
          {deepseek.blocked && (
            <p className="studio-muted">{deepseek.blocked}</p>
          )}
          {deepseek.action && (
            <p className="studio-job-state">
              <StateMark
                form={
                  deepseek.action.ok === null
                    ? 'changing'
                    : deepseek.action.ok
                      ? 'live'
                      : 'unavailable'
                }
              />
              {deepseek.action.message}
            </p>
          )}
          {error && <ErrorBox message={error} />}
          <div className="studio-run-actions">
            {deepseek.can_start && (
              <Button
                variant="secondary"
                size="sm"
                disabled={sending}
                onClick={() => void start()}
              >
                {sending ? 'Starting…' : 'Start DeepSeek'}
              </Button>
            )}
            {deepseek.can_stop && (
              <Button
                variant="destructive"
                size="sm"
                onClick={() =>
                  confirm({
                    title: 'Stop DeepSeek on both Sparks?',
                    description:
                      'The DeepSeek containers stop on both Sparks and free their memory for upscales. Anything using DeepSeek now loses its answers, and starting it again takes several minutes.',
                    label: 'Stop DeepSeek',
                    cancel: 'Keep it running',
                    action: async () => {
                      await deckApi('studio/deepseek/stop', 'POST', {});
                      machines.refresh();
                    },
                  })
                }
              >
                Stop DeepSeek
              </Button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
