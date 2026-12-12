import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import type { Cohorts, DecimalString, DefinedMetric, RowBucket, RowPage, VersionAnalytics } from './contracts';
import { NetSales } from './net-sales';
import { api, forecastLink, scope, type Dataset, type Page, type Publication, type VersionDetail } from './workbench-api';
import { Notice, Panel, useRead } from './workbench-ui';
import './styles.css';
import './overview.css';

const filters = [
  ['date_from', 'From date', 'date'], ['date_to', 'Through date', 'date'],
  ['product_id', 'Product ID', 'text'], ['country', 'Country', 'text'],
] as const;
const views = { day: 'Daily sales', product: 'By product', country: 'By country', cohorts: 'Cohorts', rows: 'Source rows' };
type View = keyof typeof views;
type Update = (values: Record<string, string>) => void;
type Drill = (bucket: RowBucket, paidOnly?: boolean) => void;
const fmt = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const pct = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 2 });
const headings = [
  ['positive_sales', 'Positive sales', 'sale'], ['signed_returns', 'Signed returns', 'return'],
  ['net_sales', 'Net observed sales', 'accepted'], ['sold_units', 'Sold units', 'sale'],
  ['paid_orders', 'Paid orders', 'paid'], ['average_paid_order_value', 'Average paid-order value', 'paid'],
  ['repeat_customer_share', 'Identified repeat customers', null],
] as const;
const rowBuckets = { '': 'All source rows', accepted: 'Accepted sales and returns', sale: 'Accepted sales',
  return: 'Signed returns', excluded: 'Excluded rows', unparseable: 'Unparseable rows' };

export function overviewLink(tenant: string, dataset: string, version?: string) {
  return `${scope(tenant)}/datasets/${dataset}/overview${version ? '?version=' + version : ''}`;
}

export function Table({ name, headers, children, className = '' }: {
  name: string; headers: string[]; children: ReactNode; className?: string;
}) {
  return <div className={`table-wrap analysis-table ${className}`} role="region" aria-label={name} tabIndex={0}>
    <table><thead><tr>{headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead>
      <tbody>{children}</tbody></table>
  </div>;
}

function ReadStatus({ read, label }: { read: { data?: unknown; error?: unknown; refresh: () => void }; label: string }) {
  return <><Notice error={read.error} retry={read.refresh} />
    {!read.data && !read.error && <p role="status">Loading {label}…</p>}</>;
}

function value(metric: DefinedMetric | undefined, currency: string) {
  if (metric?.value == null) return 'Not defined';
  if (metric.unit === 'ratio') return pct.format(metric.value);
  const amount = fmt.format(metric.value);
  return metric.unit === 'currency' ? `${amount} ${currency}` : amount;
}

function KPIs({ result, drill }: { result: VersionAnalytics; drill: Drill }) {
  const { currency, metrics } = result;
  const product = metrics.find(m => m.name === 'top_product_share');
  const country = metrics.find(m => m.name === 'top_country_share');
  return <section aria-labelledby="sales-kpis">
    <h2 id="sales-kpis">Sales KPIs</h2>
    {result.qualifying_rows === 0 && <p role="status" className="analysis-note">No qualifying rows for these filters.</p>}
    <div className="kpi-grid">{headings.map(([key, label, bucket]) => {
      const metric = metrics.find(item => item.name === key);
      if (!metric) return null;
      return <article className={`kpi-card ${key === 'net_sales' ? 'key-kpi' : ''}`} key={key}>
        <h3>{label}</h3>
        <p className={`kpi-value ${key === 'signed_returns' ? 'return-value' : ''}`} title={metric.value ?? undefined}>
          {value(metric, currency)}
        </p>
        <p>{metric.definition}</p>
        {metric.denominator !== null && <p className="metric-support">
          {fmt.format(metric.denominator)} {metric.unit === 'currency' ? 'paid orders' : 'identified purchasers'}
        </p>}
        {metric.undefined_reason && <p className="metric-support">{metric.undefined_reason}</p>}
        {key === 'repeat_customer_share' && <p className="metric-support">
          Missing identity on {result.anonymous_paid_lines} of {result.paid_lines} paid lines
          {result.missing_identity_share !== null && ` (${pct.format(result.missing_identity_share)})`}.
        </p>}
        {bucket && <button className="text-button" type="button" onClick={() => drill(bucket === 'paid' ? 'sale' : bucket, bucket === 'paid')}
          aria-label={`Inspect rows for ${label}`}>Inspect rows</button>}
      </article>;
    })}
      <article className="kpi-card">
        <h3>Sales concentration</h3>
        <dl className="concentration">{([['Top product', product], ['Top country', country]] as const).map(([label, metric]) =>
          <div key={label} title={metric?.definition}><dt>{label}</dt>
            <dd>{value(metric, currency)}</dd>{metric?.undefined_reason && <small>{metric.undefined_reason}</small>}
          </div>)}</dl>
        <p>Share of positive sales held by the top product and the top known country.</p>
        {product?.denominator != null && <p className="metric-support">{fmt.format(product.denominator)} {currency} in positive sales</p>}
      </article>
    </div>
  </section>;
}

export function PublicationSelect({ datasetPath, dataset, version, update }: {
  datasetPath: string; dataset: Dataset; version: string; update: Update;
}) {
  const [cursor, setCursor] = useState('');
  const history = useRead<Page<Publication>>(`${datasetPath}/publications${cursor ? '?cursor=' + cursor : ''}`);
  const entries = new Map<string, string>();
  if (dataset.current_version_id) entries.set(dataset.current_version_id, 'Current publication');
  for (const record of history.data?.items ?? []) {
    if (!entries.has(record.version_id)) entries.set(record.version_id, `Publication ${record.revision} · ${record.published_at.slice(0, 10)}`);
  }
  if (!entries.has(version)) entries.set(version, `Pinned version ${version.slice(0, 8)}`);
  return <div className="version-select">
    <label>Published version<select value={version} onChange={event => update({ version: event.target.value })}>
      {[...entries].map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select></label>
    <Notice error={history.error} retry={history.refresh} />
    <div className="actions">
      {history.data?.next_cursor && <button className="text-button" onClick={() => setCursor(history.data!.next_cursor!)}>Older publications</button>}
      {cursor && <button className="text-button" onClick={() => setCursor('')}>Latest publications</button>}
    </div>
  </div>;
}

function Breakdown({ path, query, group, update }: { path: string; query: string; group: 'product' | 'country'; update: Update }) {
  const read = useRead<VersionAnalytics>(`${path}/analytics?${query}&group_by=${group}`);
  const result = read.error ? undefined : read.data;
  const title = group === 'product' ? 'Product' : 'Country';
  return <Panel title={`Sales by ${title.toLowerCase()}`}>
    <ReadStatus read={read} label="sales breakdown" />
    {result && (result.buckets.length ? <>
      {result.buckets_truncated && <p className="analysis-note">Showing the first {result.buckets.length} groups in sorted order. KPIs cover the full selection.</p>}
      <Table name={`${title} sales breakdown`} headers={[title, `Positive sales (${result.currency})`,
        `Signed returns (${result.currency})`, `Net observed sales (${result.currency})`, 'Paid orders']}>
        {result.buckets.map(({ key, metrics }) => <tr key={key === null ? 'unknown' : `group:${key}`}>
          <th scope="row">{key === null ? 'Unknown' :
            <button className="text-button" onClick={() => update({ [group === 'product' ? 'product_id' : 'country']: key })}
              aria-label={`Filter by ${title.toLowerCase()} ${key}`}>{key}</button>}</th>
          {(['positive_sales', 'signed_returns', 'net_sales', 'paid_orders'] as const).map(name =>
            <td key={name} className="numeric">{metrics.find(metric => metric.name === name)?.value ?? '—'}</td>)}
        </tr>)}
      </Table>
    </> : <p role="status">No qualifying groups for these filters.</p>)}
  </Panel>;
}

function CohortTable({ path, query, params, update }: { path: string; query: string; params: URLSearchParams; update: Update }) {
  const from = params.get('cohort_from') || '';
  const to = params.get('cohort_to') || '';
  const months = params.get('max_months') || '3';
  const request = new URLSearchParams(query);
  request.set('cohort_from', from || '0001-01-01');
  request.set('cohort_to', to || '9999-12-31');
  request.set('max_months', months);
  const read = useRead<Cohorts>(`${path}/cohorts?${request}`);
  const result = read.error ? undefined : read.data;
  const [error, setError] = useState('');
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const start = String(fields.get('cohort_from'));
    const end = String(fields.get('cohort_to'));
    if (start && end && start > end) {
      setError('Acquired from must be on or before acquired through.');
      return;
    }
    setError('');
    update({ cohort_from: start, cohort_to: end, max_months: String(fields.get('max_months')) });
  }
  return <Panel title="Customer cohorts">
    {result && <p className="muted">{result.definition}</p>}
    <form className="stack" key={`${from}/${to}/${months}`} onSubmit={submit}>
      <div className="field-grid">
        <label>Acquired from<input type="date" name="cohort_from" defaultValue={from} max="9999-12-31" /></label>
        <label>Acquired through<input type="date" name="cohort_to" defaultValue={to} max="9999-12-31" /></label>
        <label>Months per cohort<input type="number" name="max_months" min="1" max="36" defaultValue={months} required /></label>
      </div>
      <button>Update cohorts</button>
    </form>
    <Notice error={error} />
    <ReadStatus read={read} label="cohorts" />
    {result?.warnings.filter(warning => !warning.startsWith('Timezone unknown')).map(warning =>
      <p key={warning} className="analysis-note">{warning}</p>)}
    {result && (result.rows.length ? <Table name="Cohort activity and denominators"
      headers={['Acquisition month', 'Month index', 'Original cohort', 'Active customers', 'Observed days', 'Activity share']}>
      {result.rows.map(cell => <tr key={`${cell.cohort_month}:${cell.month_index}`}>
        <th scope="row">{cell.cohort_month}</th><td>{cell.month_index}</td><td>{cell.cohort_size}</td>
        <td>{cell.active_customers}</td><td>{cell.observed_days} / {cell.window_days}</td>
        <td>{cell.retention === null ? 'Not defined' : pct.format(cell.retention)}</td>
      </tr>)}
    </Table> : <p role="status">No identified paid purchasers in these acquisition months.</p>)}
  </Panel>;
}

function SourceRows({ path, query, bucket, paidOnly, update }: {
  path: string; query: string; bucket: string; paidOnly: boolean; update: Update;
}) {
  const [cursors, setCursors] = useState<string[]>([]);
  const request = new URLSearchParams(query);
  if (bucket) request.set('bucket', bucket);
  if (paidOnly) request.set('paid_only', 'true');
  if (cursors.length) request.set('cursor', cursors.at(-1)!);
  const read = useRead<RowPage>(`${path}/rows?${request}`);
  const result = read.error ? undefined : read.data;
  return <Panel title="Source rows">
    <div className="field-grid row-controls">
      <label>Row bucket<select value={bucket} onChange={event => update({ bucket: event.target.value, paid_only: '' })}>
        {Object.entries(rowBuckets).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
      </select></label>
      <p className="muted">One normalized record per original upload, sheet and source row.
        {paidOnly && ' This view shows positive-priced sale lines only.'}</p>
    </div>
    {paidOnly && <button className="text-button" onClick={() => update({ paid_only: '' })}>Show all sale lines</button>}
    <ReadStatus read={read} label="source rows" />
    {result && (result.items.length ? <Table name="Normalized source rows"
      headers={['Source line', 'Invoice', 'Product', 'Source-local time', 'Country', 'Customer', 'Quantity',
        `Signed amount (${result.currency})`, 'Quality bucket']}>
      {result.items.map(row => <tr key={JSON.stringify([row.upload_id, row.sheet_name, row.source_row_number])}>
        <th scope="row"><details><summary>{row.sheet_name || 'CSV'} row {row.source_row_number}</summary>
          <small>Upload <code>{row.upload_id}</code></small></details></th>
        <td>{row.invoice_id ?? '—'}</td><td>{row.product_id ?? '—'}</td>
        <td>{row.event_local?.replace('T', ' ') ?? '—'}</td><td>{row.country ?? 'Unknown'}</td>
        <td>{row.customer_id ?? 'Unknown'}</td><td className="numeric">{row.quantity ?? '—'}</td>
        <td className="numeric">{row.signed_amount ?? '—'}</td>
        <td>{rowBuckets[row.bucket]}{row.rule_codes.length > 0 &&
          <small className="line-rules">{row.rule_codes.map(rule => rule.replaceAll('_', ' ')).join(', ')}</small>}</td>
      </tr>)}
    </Table> : <p role="status">No source rows for these filters and bucket.</p>)}
    {(cursors.length > 0 || result?.next_cursor) && <div className="actions row-pagination">
      {cursors.length > 0 && <button className="secondary" onClick={() => setCursors(cursors.slice(0, -1))}>Previous page</button>}
      {result?.next_cursor && <button className="secondary" onClick={() => setCursors([...cursors, result.next_cursor!])}>Next page</button>}
    </div>}
  </Panel>;
}

function Reconciliation({ result, drill }: { result: VersionAnalytics; drill: Drill }) {
  const r = result.reconciliation;
  const buckets: [string, RowBucket, number, DecimalString | null][] = [
    ['Accepted sales', 'sale', r.sale_rows, r.sales], ['Accepted returns', 'return', r.return_rows, r.returns],
    ['Excluded parseable', 'excluded', r.excluded_rows, r.excluded_amount],
    ['Unparseable', 'unparseable', r.unparseable_rows, null],
  ];
  return <Panel title="Source reconciliation">
    <p className="muted">Exact signed amounts from {r.source_rows.toLocaleString()} source rows matching the filters.
      Date filters omit rows whose source date could not be parsed.</p>
    <Table name="Exact reconciliation" headers={['Source partition', 'Rows', `Signed amount (${result.currency})`]}>
      <tr><th scope="row">Raw source</th><td>{r.source_rows}</td><td className="numeric">{r.raw_amount}</td></tr>
      {buckets.map(([label, bucket, count, amount]) => <tr key={bucket}>
        <th scope="row"><button className="text-button" onClick={() => drill(bucket)}>{label}</button></th>
        <td>{count}</td><td className="numeric">{amount ?? 'Not parseable'}</td>
      </tr>)}
      <tr><th scope="row">Difference</th><td>{r.source_rows - r.sale_rows - r.return_rows - r.excluded_rows - r.unparseable_rows}</td>
        <td className="numeric">{r.reconciliation_difference}</td></tr>
    </Table>
  </Panel>;
}

export function Overview({ tenant, datasetId }: { tenant: string; datasetId: string }) {
  const [search, setSearch] = useState(location.search);
  const [filterError, setFilterError] = useState('');
  const detail = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const sync = () => { setSearch(location.search); setFilterError(''); };
    window.addEventListener('popstate', sync);
    return () => window.removeEventListener('popstate', sync);
  }, []);
  const params = new URLSearchParams(search);
  const datasetPath = `${api(tenant)}/datasets/${datasetId}`;
  const dataset = useRead<Dataset>(datasetPath);
  const version = params.get('version') || dataset.data?.current_version_id || '';
  const pinned = params.get('version');
  useEffect(() => {
    if (pinned || !version) return;
    const next = new URL(location.href);
    next.searchParams.set('version', version);
    history.replaceState(null, '', next);
    setSearch(next.search);
  }, [version, pinned]);
  const path = `${api(tenant)}/versions/${encodeURIComponent(version)}`;
  const selected = useRead<VersionDetail>(version && dataset.data && !dataset.error ? path : null);
  const valid = selected.data?.dataset_id === datasetId && selected.data.state === 'ready' && !selected.error;
  const query = new URLSearchParams();
  for (const [key] of filters) {
    const filter = params.get(key);
    if (filter) query.set(key, filter);
  }
  const read = useRead<VersionAnalytics>(valid ? `${path}/analytics?${query}&group_by=day` : null);
  const result = read.error ? undefined : read.data;
  const requestedView = params.get('view') || 'day';
  const view = Object.hasOwn(views, requestedView) ? requestedView as View : 'day';
  const bucket = params.get('bucket') || '';
  const paidOnly = params.get('paid_only') === 'true';
  const base = overviewLink(tenant, datasetId);
  const update: Update = values => {
    const next = new URLSearchParams(location.search);
    if (version) next.set('version', version);
    for (const [name, val] of Object.entries(values)) {
      if (val) next.set(name, val);
      else next.delete(name);
    }
    if ('version' in values) {
      for (const key of ['bucket', 'paid_only']) next.delete(key);
    }
    const target = next.size ? '?' + next.toString() : '';
    if (target !== location.search) history.pushState(null, '', base + target);
    setSearch(target);
    setFilterError('');
  };
  const drill: Drill = (selection, paid = false) => {
    update({ view: 'rows', bucket: selection, paid_only: paid ? 'true' : '' });
    detail.current?.focus();
  };
  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const changes = Object.fromEntries(filters.map(([key]) => [key, String(form.get(key) || '')]));
    if (changes.date_from && changes.date_to && changes.date_from > changes.date_to) {
      setFilterError('From date must be on or before through date.');
      return;
    }
    update(changes);
  }
  const imports = `${scope(tenant)}/datasets/${datasetId}/import`;
  return <div className="overview stack">
    <div className="overview-heading">
      <div><a className="back" href={`${scope(tenant)}/datasets`}>All datasets</a>
        <h1>{dataset.data?.name ?? 'Sales overview'}</h1>
        {dataset.data && <p className="muted">{dataset.data.currency} · {dataset.data.timezone_name ?? 'Unknown timezone · source-local dates'}</p>}
      </div>
      {dataset.data && <nav aria-label="Dataset navigation">
        <a className="overview-link" href={imports}>Imports and publication history</a>
        <a className="overview-link" href={forecastLink(tenant, datasetId, version || undefined)}>Forecasts</a>
        <a className="overview-link" href={`${scope(tenant)}/datasets/${datasetId}/scenarios${valid ? `?version=${version}` : ''}`}>
          Decision scenarios</a>
      </nav>}
    </div>
    <ReadStatus read={dataset} label="dataset" />
    {dataset.data && !dataset.error && (version ? <>
      <Panel title="Analysis scope">
        <PublicationSelect datasetPath={datasetPath} dataset={dataset.data} version={version} update={update} />
        <ReadStatus read={selected} label="published version" />
        {selected.data && !valid && !selected.error && <Notice error="This published version is unavailable for this dataset." />}
        {valid && <>
          <form className="stack analysis-filters" key={query.toString()} onSubmit={apply}>
            <div className="field-grid">{filters.map(([key, label, type]) =>
              <label key={key}>{label}<input name={key} type={type} defaultValue={params.get(key) || ''}
                max={type === 'date' ? '9999-12-31' : undefined} maxLength={type === 'text' ? 32768 : undefined} /></label>)}</div>
            <div className="actions"><button>Apply filters</button><button type="button" className="secondary"
              onClick={() => { update(Object.fromEntries(filters.map(([key]) => [key, '']))); }}
              disabled={!query.size}>Clear filters</button></div>
          </form>
          <Notice error={filterError} />
          <p className="analysis-provenance muted small">Version <code>{version}</code> · Created <time>{selected.data?.created_at}</time>
            {result && <> · Definitions {result.metric_version} · Queried <time>{result.computed_at}</time></>}
          </p>
        </>}
      </Panel>
      {valid && <ReadStatus read={read} label="sales KPIs" />}
      {result && <>
        <KPIs result={result} drill={drill} />
        <div className="stack analysis-detail" ref={detail} tabIndex={-1} aria-label="Analysis detail">
          <nav aria-label="Analysis views">{(Object.keys(views) as View[]).map(key =>
            <button key={key} className="secondary" aria-pressed={view === key}
              onClick={() => update({ view: key })}>{views[key]}</button>)}</nav>
          {view === 'day' && <NetSales analytics={{ ...result,
            buckets: result.buckets.flatMap(b => b.key === null ? [] : [{ ...b, key: b.key }]),
            warnings: result.warnings.filter(warning => !warning.startsWith('Timezone unknown')),
          }} />}
          {(view === 'product' || view === 'country') && <Breakdown path={path} query={query.toString()} group={view} update={update} />}
          {view === 'cohorts' && <CohortTable path={path} query={query.toString()} params={params} update={update} />}
          {view === 'rows' && <SourceRows key={JSON.stringify([path, query.toString(), bucket, paidOnly])}
            path={path} query={query.toString()} bucket={bucket} paidOnly={paidOnly} update={update} />}
        </div>
        <Reconciliation result={result} drill={drill} />
      </>}
    </> : <Panel title="No published version"><p>Import a retail file, review the build and publish a version to explore sales.</p>
      <a href={imports}>Open dataset imports</a></Panel>)}
  </div>;
}
