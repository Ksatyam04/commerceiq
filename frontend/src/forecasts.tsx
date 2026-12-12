import { useEffect, useState, type FormEvent } from 'react';
import { ForecastScenarioForm } from './decisions';
import { JobState, terminal, useJob } from './job-state';
import { overviewLink, PublicationSelect, Table } from './overview';
import { ApiError, api, forecastLink, post, scope, type Accepted, type Dataset, type Membership, type Page, type VersionDetail } from './workbench-api';
import { Notice, PageActions, Panel, unitText, useForm, useRead } from './workbench-ui';

const methods = { seasonal_naive_7: '7-day seasonal naive', trailing_mean_7: 'Trailing 7-day mean' };
const states = { queued: 'Queued', running: 'Running', ready: 'Ready', failed: 'Failed',
  ineligible: 'Ineligible', cancelled: 'Cancelled' };
type Mode = 'backtest' | 'forecast';
type Run = {
  id: string; version_id: string; job_id: string; state: keyof typeof states; created_at: string;
  evaluation_scope: 'development' | 'final' | 'exploratory';
  input: { config: { mode: Mode; product_ids: string[]; country: string | null; development_cutoffs: string[];
    calendar: VersionDetail['coverage'] }; external_exposure?: { status: string; notes: string } | null };
  eligibility_reasons: string[]; missing_dates: string[]; warnings: string[];
  included_products: string[]; excluded_products: string[]; selected_method: keyof typeof methods | null;
  metrics: { method: keyof typeof methods; metric: string; value: string | null; support: number; undefined_reason: string | null }[];
  predictions_sha256: string | null; code_revision: string;
};
type Point = { product_id: string; date: string; cutoff: string; method: keyof typeof methods;
  predicted_units: string; actual_units: string | null; horizon_step: number };
type ForecastScope = { tenant: string; datasetId: string; version: string };
const errorNames: Record<string, string> = { mae: 'MAE (units)', bias: 'Signed bias (units)', wape: 'WAPE',
  unweighted_product_mae: 'Unweighted product MAE (units)' };
const percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 4 });

function runName(run: Run) {
  if (run.input.config.mode === 'forecast') return 'Forward projection';
  if (run.evaluation_scope === 'final') return 'Locked historical evaluation';
  return run.evaluation_scope === 'exploratory' ? 'Exploratory backtest' : 'Development backtest';
}

function shiftDay(day: string, offset: number) {
  const shifted = new Date(`${day}T00:00:00Z`);
  shifted.setUTCDate(shifted.getUTCDate() + offset);
  const year = shifted.getUTCFullYear();
  return year >= 1 && year <= 9999 ? shifted.toISOString().slice(0, 10) : null;
}

function ForecastForm({ path, calendar, onQueue }: { path: string; calendar: VersionDetail['coverage']; onQueue: (id: string) => void }) {
  const form = useForm();
  const [mode, setMode] = useState<Mode>('backtest');
  const [error, setError] = useState('');
  const [first, setFirst] = useState(shiftDay(calendar.complete_from, 27) ?? '');
  const firstCutoff = mode === 'forecast' ? shiftDay(calendar.complete_to, -28) : first;
  const last = firstCutoff && shiftDay(firstCutoff, 28);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError('');
    const fields = new FormData(event.currentTarget);
    const productIds = String(fields.get('products') ?? '').split(/\r?\n/).map(value => value.trim()).filter(Boolean);
    if (!productIds.length || productIds.length > 100 || new Set(productIds).size !== productIds.length) {
      setError('Enter 1 to 100 distinct product IDs, one per line.');
      return;
    }
    if (!firstCutoff || !last || !shiftDay(firstCutoff, -27) || (mode === 'forecast' && !shiftDay(last, 7))) {
      setError('Choose dates that leave room for the full training and prediction windows.');
      return;
    }
    const payload = {
      kind: 'forecast', evaluation_scope: mode === 'forecast' ? 'exploratory' : 'development', holdout_id: null,
      config: { mode, product_ids: productIds, country: String(fields.get('country') ?? '').trim() || null,
        horizon_days: 7, development_cutoffs: [firstCutoff, shiftDay(firstCutoff, 7), shiftDay(firstCutoff, 14)],
        methods: Object.keys(methods), calendar, selection_rule: 'lowest_development_global_wape_then_mae', random_seed: 0 },
    };
    void form.run(async () => {
      const run = await post<Accepted>(path, payload, form.key(payload));
      onQueue(run.resource_id);
    });
  }
  return <form className="stack" onSubmit={submit} aria-busy={form.busy}>
    <label>Run type<select value={mode} onChange={event => { setMode(event.target.value as Mode); setError(''); }}>
      <option value="backtest">Development backtest</option><option value="forecast">Forward projection</option>
    </select></label>
    <label>Product IDs<textarea name="products" rows={3} required aria-describedby="forecast-products" /></label>
    <p className="muted small forecast-hint" id="forecast-products">Enter exact IDs from the sales breakdown, one per line.</p>
    <div className="field-grid">
      <label>Country (optional)<input name="country" /></label>
      {mode === 'backtest' && <label>First development cutoff<input type="date" value={first} required
        min="0001-01-28" max="9999-12-03" onChange={event => setFirst(event.target.value)} /></label>}
    </div>
    <p className="muted small">Seven-day horizon. Both baselines are scored over three development windows.</p>
    {mode === 'forecast' && <p className="muted small">Projects after {calendar.complete_to} using the latest 56 days of the declared calendar.
      Queueing records exposure through {calendar.complete_to} and can make overlapping dates ineligible for locked evaluation.</p>}
    <Notice error={error || form.error} />
    <div className="actions"><button disabled={form.busy}>{form.busy ? 'Queueing…' : 'Queue forecast'}</button></div>
  </form>;
}

function ForecastHistory({ tenant, datasetId, version, path, selected }: ForecastScope & { path: string; selected?: Run }) {
  const [cursor, setCursor] = useState<string>();
  const read = useRead<Page<Run>>(`${path}${cursor ? `?cursor=${cursor}` : ''}`);
  const history = read.error ? undefined : read.data;
  return <Panel title="Forecast runs">
    <Notice error={read.error} retry={read.refresh} />
    {!read.data && !read.error && <p role="status">Loading forecast runs…</p>}
    {history?.items.length === 0 && <p className="muted">No runs on this page for the selected version.</p>}
    <ul className="record-list forecast-runs">{history?.items.map(item => {
      const run = selected?.id === item.id ? selected : item;
      return <li key={run.id}><div><a aria-current={selected?.id === run.id ? 'page' : undefined}
        href={forecastLink(tenant, datasetId, version, run.id) + '#forecast-report'}>{runName(run)}</a>
        <p className="muted small">{new Date(run.created_at).toLocaleString()} · {run.input.config.product_ids.join(', ')}</p></div>
        <span>{states[run.state]}</span></li>;
    })}</ul>
    <PageActions cursor={cursor} next={history?.next_cursor} select={setCursor} />
  </Panel>;
}

function Errors({ run }: { run: Run }) {
  const detailed = run.metrics.filter(metric => metric.metric.includes('/'));
  const metrics = (group: Run['metrics']) => group.map(row => {
    const [name, kind, value] = row.metric.split('/');
    return <tr key={`${row.method}-${row.metric}`}><th scope="row">{methods[row.method]}</th>
      <td>{errorNames[name]}{kind === 'cutoff' ? ` · ${value}` : kind === 'step' ? ` · Day ${value}` : ''}</td>
      <td title={row.value ?? undefined}>{row.value === null ?
        (row.undefined_reason === 'zero_actual_denominator' ? 'Undefined: zero actual units' : 'Undefined') :
        name === 'wape' ? percent.format(Number(row.value)) : unitText(row.value)}</td><td>{row.support}</td></tr>;
  });
  const headers = ['Baseline', 'Metric', 'Value', 'Support'];
  return <Panel title={run.evaluation_scope === 'final' ? 'Locked historical errors' :
    run.evaluation_scope === 'exploratory' && run.input.config.mode === 'backtest' ? 'Exploratory historical errors' : 'Development errors'}>
    <p className="muted small">MAE is mean absolute error. WAPE divides total absolute error by total actual units.
      Signed bias is mean predicted minus actual units. Support counts product-days, or products for unweighted product MAE.</p>
    <Table className="forecast-summary" name="Baseline error summary" headers={headers}>
      {metrics(run.metrics.filter(metric => !metric.metric.includes('/')))}</Table>
    {detailed.length > 0 && <details className="details"><summary>Errors by cutoff and forecast day</summary>
      <Table name="Errors by cutoff and forecast day" headers={headers}>{metrics(detailed)}</Table></details>}
  </Panel>;
}

function Predictions({ path, projection }: { path: string; projection: boolean }) {
  const [cursor, setCursor] = useState<string>();
  const read = useRead<Page<Point>>(`${path}/predictions${cursor ? `?cursor=${cursor}` : ''}`);
  const headers = ['Product', 'Date', 'Cutoff', 'Day', 'Baseline', 'Predicted units'];
  if (!projection) headers.push('Actual units');
  return <Panel title={projection ? 'Future predictions' : 'Historical predictions'}>
    <Notice error={read.error} retry={read.refresh} />
    {!read.data && !read.error && <p role="status">Loading predictions…</p>}
    {read.data && !read.error && <>
      {read.data.items.length ? <Table name="Versioned predictions" headers={headers}>
        {read.data.items.map(row => <tr key={`${row.product_id}/${row.cutoff}/${row.date}/${row.method}`}>
          <th scope="row">{row.product_id}</th><td>{row.date}</td><td>{row.cutoff}</td><td>{row.horizon_step}</td>
          <td>{methods[row.method]}</td><td>{unitText(row.predicted_units)}</td>
          {!projection && <td>{row.actual_units === null ? 'Unavailable' : unitText(row.actual_units)}</td>}
        </tr>)}
      </Table> : <p>No predictions on this page.</p>}
      <PageActions cursor={cursor} next={read.data.next_cursor} select={setCursor} />
    </>}
    {Boolean(read.error) && cursor && <PageActions cursor={cursor} select={setCursor} />}
  </Panel>;
}

function ForecastReport({ tenant, datasetId, version, run, refresh, canWrite }: ForecastScope & {
  run: Run; refresh: () => void; canWrite: boolean;
}) {
  const job = useJob(tenant, run.job_id);
  const jobStatus = job.data?.status;
  useEffect(() => {
    const active = run.state === 'queued' || run.state === 'running';
    if (active && (terminal(jobStatus) || (jobStatus && jobStatus !== run.state))) refresh();
  }, [jobStatus, run.state, refresh]);
  const path = `${api(tenant)}/experiments/${run.id}`;
  const { config, external_exposure: declaration } = run.input;
  const jobParams = new URLSearchParams({ dataset: datasetId, version, run: run.id });
  return <>
    <Panel title={runName(run)}>
      <p className="forecast-state" role="status">{states[run.state]}</p>
      <dl className="stats compact forecast-scope"><div><dt>Requested products</dt><dd>{config.product_ids.join(', ')}</dd></div>
        <div><dt>Country</dt><dd>{config.country ?? 'All countries'}</dd></div>
        <div><dt>Development cutoffs</dt><dd>{config.development_cutoffs.join(' · ')}</dd></div></dl>
      <JobState job={job} countLabel="Predictions" />
      <a href={`${scope(tenant)}/jobs/${run.job_id}?${jobParams}`}>Open job details</a>
      {run.eligibility_reasons.length > 0 && <div className="analysis-note"><h3>Eligibility reasons</h3>
        <ul>{run.eligibility_reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
        {run.missing_dates.length > 0 && <p>Missing or partial dates ({run.missing_dates.length}) · {run.missing_dates.join(', ')}</p>}</div>}
      {run.excluded_products.length > 0 && <p>Excluded for insufficient early activity · {run.excluded_products.join(', ')}</p>}
      {run.selected_method && <p>Selected in development · <strong>{methods[run.selected_method]}</strong></p>}
      {run.warnings.length > 0 && <ul className="muted small">{run.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
      {declaration && <p className="muted small">Declared external exposure · {declaration.status.replaceAll('_', ' ')}
        {declaration.notes && ` · ${declaration.notes}`}</p>}
      <details className="details"><summary>Run provenance</summary><dl className="stack decision-notes">
        <div><dt>Published version</dt><dd><code>{run.version_id}</code></dd></div>
        <div><dt>Experiment ID</dt><dd><code>{run.id}</code></dd></div>
        <div><dt>Code revision</dt><dd><code>{run.code_revision}</code></dd></div>
        {run.predictions_sha256 && <div><dt>Prediction SHA-256</dt><dd><code>{run.predictions_sha256}</code></dd></div>}
      </dl></details>
    </Panel>
    {run.state === 'ready' && <>
      <Errors run={run} />
      <Predictions path={path} projection={config.mode === 'forecast'} />
      {canWrite && config.mode === 'forecast' && <ForecastScenarioForm tenant={tenant} datasetId={datasetId}
        version={version} experiment={run.id} />}
    </>}
  </>;
}

function VersionForecasts({ tenant, datasetId, version, snapshot, runId, canWrite }: ForecastScope & {
  snapshot: VersionDetail; runId: string | null; canWrite: boolean;
}) {
  const path = `${api(tenant)}/versions/${version}/experiments`;
  const read = useRead<Run>(runId ? `${api(tenant)}/experiments/${encodeURIComponent(runId)}` : null);
  const failure = read.error;
  const retryable = Boolean(failure && (!(failure instanceof ApiError) || failure.status >= 500));
  const run = (!failure || retryable) && read.data?.version_id === version ? read.data : undefined;
  useEffect(() => {
    if (!retryable) return;
    const timer = window.setTimeout(read.refresh, 5000);
    return () => window.clearTimeout(timer);
  }, [failure, read.refresh, retryable]);
  return <>
    <div className={canWrite ? 'work-grid' : undefined}>
      <ForecastHistory tenant={tenant} datasetId={datasetId} version={version} path={path} selected={run} />
      {canWrite && <Panel title="New forecast"><ForecastForm path={path} calendar={snapshot.coverage}
        onQueue={id => location.assign(forecastLink(tenant, datasetId, version, id) + '#forecast-report')} /></Panel>}
    </div>
    {runId && <div className="stack" id="forecast-report">
      <Notice error={read.error} retry={read.refresh} />
      {retryable && <p className="muted small" role="status">Retrying the forecast report in 5 seconds.</p>}
      {!read.data && !read.error && <p role="status">Loading forecast report…</p>}
      {read.data && read.data.version_id !== version && <Notice error="This run is unavailable for the selected version." />}
      {run && <ForecastReport key={run.id} tenant={tenant} datasetId={datasetId} version={version} run={run}
        refresh={read.refresh} canWrite={canWrite} />}
    </div>}
  </>;
}

export function Forecasts({ tenant, datasetId, role }: Omit<ForecastScope, 'version'> & { role: Membership['role'] }) {
  const params = new URLSearchParams(location.search);
  const requestedVersion = params.get('version');
  const path = `${api(tenant)}/datasets/${datasetId}`;
  const dataset = useRead<Dataset>(path);
  const version = requestedVersion || dataset.data?.current_version_id || '';
  const selected = useRead<VersionDetail>(dataset.data && version ? `${api(tenant)}/versions/${encodeURIComponent(version)}` : null);
  const snapshot = selected.data;
  const valid = snapshot?.dataset_id === datasetId && snapshot.state === 'ready';
  useEffect(() => {
    if (requestedVersion || !valid || dataset.error || selected.error) return;
    const url = new URL(location.href);
    url.searchParams.set('version', version);
    history.replaceState(history.state, '', url);
  }, [requestedVersion, valid, dataset.error, selected.error, version]);
  const back = overviewLink(tenant, datasetId, valid ? version : undefined);
  return <div className="stack forecasts">
    <div><a className="back" href={back}>Dataset overview</a><h1>Sales forecasts</h1>
      {dataset.data && <p className="page-meta">{dataset.data.name} · Daily observed positive sold units</p>}</div>
    <Notice error={dataset.error} retry={dataset.refresh} />
    {!dataset.data && !dataset.error && <p role="status">Loading dataset…</p>}
    {dataset.data && !dataset.error && (version ? <>
      <Panel title="Observation calendar">
        <PublicationSelect datasetPath={path} dataset={dataset.data} version={version}
          update={values => location.assign(forecastLink(tenant, datasetId, values.version))} />
        <Notice error={selected.error} retry={selected.refresh} />
        {!snapshot && !selected.error && <p role="status">Loading version calendar…</p>}
        {snapshot && !valid && <Notice error="This published version is unavailable for this dataset." />}
        {valid && <p className="muted">{snapshot.coverage.complete_from} to {snapshot.coverage.complete_to} ·
          {' '}{dataset.data.timezone_name ?? 'Source-local dates, timezone unknown'} ·
          {' '}{snapshot.coverage.unknown_dates.length} declared unknown days · Unlisted days are treated as{' '}
          {snapshot.coverage.missing_day_policy === 'observed_zero' ? 'observed zero' : 'unknown when source rows are absent'}.</p>}
      </Panel>
      {valid && !selected.error && <VersionForecasts key={version} tenant={tenant} datasetId={datasetId} version={version}
        snapshot={snapshot} runId={params.get('run')} canWrite={role !== 'viewer'} />}
    </> : <p>Publish a dataset version to run or view forecasts.</p>)}
  </div>;
}
