'use client';
import { useId, useState } from 'react';
import { ArrowDownToLine, CircleCheck } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { EmptyView, ErrorBox, Meter, Status } from './deck-controls';
import { activeStatus, bytes, deckApi } from '@/lib/deck-api';
import { destinationLabel, machineLabel, type Fleet } from '@/lib/machines';
import type { ConfirmAction } from './library';
import type { Download } from '@/lib/deck-types';
import { useProductName } from './product-name';

type DownloadVerb = 'pause' | 'resume' | 'cancel';
type RowActions = {
  locked: boolean;
  known?: Fleet;
  act: (job: Download, verb: DownloadVerb) => void;
  confirm: (action: ConfirmAction) => void;
};

export function Downloads({
  jobs,
  refresh,
  confirm,
  locked,
  connected,
  known,
}: {
  confirm: (action: ConfirmAction) => void;
  locked: boolean;
  connected: boolean;
  known?: Fleet;
  jobs: Download[];
  refresh: () => void;
}) {
  const appName = useProductName();
  const [error, setError] = useState('');
  async function act(job: Download, verb: DownloadVerb) {
    setError('');
    try {
      await deckApi('downloads/' + job.id + '/' + verb, 'POST', {});
      refresh();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  if (!jobs.length)
    return connected ? (
      <EmptyView
        icon={<ArrowDownToLine size={28} />}
        title="No downloads yet"
        description="Choose a model in Discover. Transfers run on the destination machine and continue when you close this page."
      />
    ) : (
      <EmptyView
        icon={<ArrowDownToLine size={28} />}
        title="Downloads are not available yet"
        description={`Transfers appear here once ${appName} reaches your machines.`}
      />
    );
  const unfinished = jobs.filter((job) => job.status !== 'completed');
  const completed = jobs.filter((job) => job.status === 'completed');
  const actions: RowActions = {
    locked,
    known,
    confirm,
    act: (job, verb) => void act(job, verb),
  };
  return (
    <div className="download-list">
      {error && <ErrorBox message={error} />}
      {unfinished.length > 0 && (
        <DownloadGroup title="Unfinished" jobs={unfinished} {...actions} />
      )}
      {completed.length > 0 && (
        <DownloadGroup title="Completed" jobs={completed} {...actions} />
      )}
    </div>
  );
}

function DownloadGroup({
  title,
  jobs,
  ...actions
}: RowActions & { title: string; jobs: Download[] }) {
  const heading = useId();
  return (
    <section className="download-group" aria-labelledby={heading}>
      <h3 id={heading}>
        {title} <span className="count">{jobs.length}</span>
      </h3>
      <ul>
        {jobs.map((job) => (
          <DownloadRow key={job.id} job={job} {...actions} />
        ))}
      </ul>
    </section>
  );
}

function DownloadRow({
  job,
  locked,
  known,
  act,
  confirm,
}: RowActions & { job: Download }) {
  const running = ['queued', 'downloading', 'verifying'].includes(job.status);
  const stopped = ['paused', 'failed', 'cancelled'].includes(job.status);
  const done = job.status === 'completed';
  return (
    <li className="download-row">
      <div className="download-title">
        <div>
          <strong>{job.name}</strong>
          <p className="download-repo">{job.repo}</p>
        </div>
        {!done && <Status value={job.status} />}
      </div>
      {!done && (
        <Meter
          value={job.total ? Math.min(100, (job.bytes / job.total) * 100) : 0}
          label={job.name + ' download progress'}
          live={job.status === 'downloading'}
        />
      )}
      <div className="download-meta">
        <span>
          {done
            ? bytes(job.total)
            : bytes(job.bytes) +
              ' of ' +
              bytes(job.total) +
              (job.speed > 0 ? ' at ' + bytes(job.speed) + '/s' : '')}
        </span>
        <span>
          {activeStatus(job.status) && job.currentTarget
            ? machineLabel(job.currentTarget, known)
            : destinationLabel(job.destinations, known)}
        </span>
      </div>
      {job.error && <p className="error-text">{job.error}</p>}
      {stopped && (
        <p className="helper">Partial files are kept so you can resume.</p>
      )}
      {job.status === 'pausing' && (
        <p className="helper">Pausing the transfer.</p>
      )}
      {job.status === 'cancelling' && (
        <p className="helper">Cancelling the transfer.</p>
      )}
      {running && (
        <div className="download-actions">
          <Button size="sm" variant="outline" onClick={() => act(job, 'pause')}>
            Pause
          </Button>
          <Button size="sm" variant="ghost" onClick={() => act(job, 'cancel')}>
            Cancel
          </Button>
        </div>
      )}
      {stopped && (
        <div className="download-actions">
          <Button
            size="sm"
            variant="secondary"
            onClick={() => act(job, 'resume')}
          >
            Resume
          </Button>
          <Button
            size="sm"
            variant="destructive"
            disabled={locked}
            onClick={() =>
              confirm({
                title: 'Delete partial download?',
                description:
                  'This removes its partial files from the selected machines. Download it again from Discover when needed.',
                label: 'Delete partial files',
                action: () => deckApi('downloads/' + job.id, 'DELETE'),
              })
            }
          >
            Delete partial files
          </Button>
        </div>
      )}
      {done && (
        <span className="verified">
          <CircleCheck aria-hidden="true" />
          Checksum verified
        </span>
      )}
    </li>
  );
}
