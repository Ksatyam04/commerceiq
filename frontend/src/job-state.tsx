import { useEffect, useState } from 'react';
import { ApiError, api, type Job } from './workbench-api';
import { Notice, useRead } from './workbench-ui';

const stages: Record<string, string> = {
  queued: 'Waiting for worker', verifying_source: 'Verifying original bytes', profiling: 'Reading source profile',
  saving_profile: 'Saving source profile', canonicalizing: 'Applying mapping and quality rules',
  writing_parquet: 'Writing canonical Parquet', finalizing_artifact: 'Finalizing artifact',
  checking_observation_calendar: 'Checking observation calendar', evaluating_baselines: 'Evaluating baselines',
  saving_forecast: 'Saving forecast', complete: 'Complete', failed: 'Failed', dead_letter: 'Recovery attempts exhausted',
  cancelled: 'Cancelled', lease_recovery: 'Recovering expired worker lease',
};
export const terminal = (state?: string) => Boolean(state && ['succeeded', 'failed', 'dead_letter', 'cancelled'].includes(state));
const human = (value: string) => value.replaceAll('_', ' ').toLowerCase();
const dateTime = (value: string) => new Date(value).toLocaleString();

export function useJob(tenant: string, jobId?: string | null) {
  const job = useRead<Job>(jobId ? `${api(tenant)}/jobs/${jobId}` : null);
  const [connection, setConnection] = useState('Connecting');
  const done = terminal(job.data?.status);
  const inaccessible = job.error instanceof ApiError && [401, 403, 404].includes(job.error.status);
  const statusConnection = job.error ? 'Polling every 5 seconds' : connection;
  const needsPolling = statusConnection !== 'Live updates';
  useEffect(() => {
    if (!jobId || done || inaccessible) return;
    let events: EventSource | undefined;
    let retry: number | undefined;
    let delay = 1000;
    function connect() {
      const stream = new EventSource(`${api(tenant)}/events`);
      events = stream;
      stream.onopen = () => { delay = 1000; setConnection('Live updates'); void job.refresh(); };
      stream.addEventListener('job.updated', (event) => {
        if (JSON.parse(event.data).resource_id === jobId) void job.refresh();
      });
      stream.addEventListener('resync_required', () => { void job.refresh(); });
      stream.onerror = () => {
        setConnection('Polling every 5 seconds');
        // Native reconnects retain Last-Event-ID. Recreate only after a fatal HTTP response.
        if (stream.readyState !== EventSource.CLOSED) return;
        retry = window.setTimeout(connect, delay);
        delay = Math.min(delay * 2, 30000);
      };
    }
    connect();
    return () => { events?.close(); window.clearTimeout(retry); };
  }, [tenant, jobId, done, inaccessible, job.refresh]);
  useEffect(() => {
    if (!jobId || done || inaccessible || !needsPolling) return;
    // An open stream can still deliver a job event whose follow-up read fails.
    const timer = window.setInterval(job.refresh, 5000);
    return () => window.clearInterval(timer);
  }, [jobId, done, inaccessible, needsPolling, job.refresh]);
  return { ...job, data: inaccessible ? undefined : job.data, connection: statusConnection };
}

export function JobState({ job, countLabel = 'Rows' }: { job: ReturnType<typeof useJob>; countLabel?: string }) {
  const current = job.data;
  return <div className="job-state">
    <Notice error={job.error} retry={job.refresh} />
    {current ? <>
      <div className="job-title" role="status"><strong>{stages[current.stage] ?? human(current.stage)}</strong>
        <span>{terminal(current.status) ? human(current.status) : job.connection}</span></div>
      {!terminal(current.status) && <progress aria-label="Current stage progress" max={100} value={current.progress ?? undefined} />}
      <dl className="stats compact"><div><dt>Attempt</dt><dd>{current.attempt_count}</dd></div>
        <div><dt>{countLabel} processed</dt><dd>{current.processed_rows?.toLocaleString() ?? 'Pending'}</dd></div>
        <div><dt>Total {countLabel.toLowerCase()}</dt><dd>{current.total_rows?.toLocaleString() ?? 'Unknown'}</dd></div></dl>
      <p className="muted small">Updated {dateTime(current.updated_at)}</p>
      {current.error_code && <p className="notice" role="status">{human(current.error_code)}</p>}
    </> : !job.error && <p role="status">Loading job…</p>}
  </div>;
}
