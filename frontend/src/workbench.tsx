import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import {
  ApiError, api, csrf, errorText, get, post, problem, scope,
  type Accepted, type Dataset, type Identity, type Job, type Mapping, type Membership,
  type Page, type Preview, type Sheet, type Upload, type Version,
} from './workbench-api';
import './workbench.css';

const stages: Record<string, string> = {
  queued: 'Waiting for worker', verifying_source: 'Verifying original bytes', profiling: 'Reading source profile',
  saving_profile: 'Saving source profile', canonicalizing: 'Applying mapping and quality rules',
  writing_parquet: 'Writing canonical Parquet', finalizing_artifact: 'Finalizing artifact',
  complete: 'Complete', failed: 'Failed', dead_letter: 'Recovery attempts exhausted',
  cancelled: 'Cancelled', lease_recovery: 'Recovering expired worker lease',
};
const terminal = (state?: string) => Boolean(state && ['succeeded', 'failed', 'dead_letter', 'cancelled'].includes(state));
const human = (value: string) => value.replaceAll('_', ' ').toLowerCase();
const dateTime = (value: string) => new Date(value).toLocaleString();

function useRead<T>(path: string | null) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<unknown>();
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    if (!path) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    try {
      const result = await get<T>(path, controller.signal);
      if (!controller.signal.aborted) { setData(result); setError(undefined); }
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause);
    }
  }, [path]);
  useEffect(() => {
    setData(undefined);
    setError(undefined);
    void refresh();
    return () => request.current?.abort();
  }, [refresh]);
  return { data, error, refresh };
}

function useForm() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const retry = useRef<{ payload: string; key: string } | null>(null);
  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError(undefined);
    try { await operation(); retry.current = null; }
    catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  };
  const key = (payload: unknown) => {
    const encoded = JSON.stringify(payload);
    if (retry.current?.payload !== encoded) retry.current = { payload: encoded, key: crypto.randomUUID() };
    return retry.current.key;
  };
  return { busy, error, run, key };
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="work-panel"><h2>{title}</h2>{children}</section>;
}

function Notice({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return <div className="notice" role="alert">{typeof error === 'string' ? error : errorText(error)}
    {retry && <button className="secondary" onClick={retry}>Try again</button>}</div>;
}

function Account({ onSignedIn }: { onSignedIn: () => void }) {
  const form = useForm();
  const [register, setRegister] = useState(false);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void form.run(async () => {
      await post(`/api/v1/auth/${register ? 'register' : 'login'}`,
        { email: fields.get('email'), password: fields.get('password') });
      onSignedIn();
    });
  }
  return <div className="account"><h1>Retail data workbench</h1>
    <Panel title={register ? 'Create an account' : 'Sign in'}>
      <Notice error={form.error} />
      <form onSubmit={submit} className="stack">
        <label>Email<input name="email" type="email" autoComplete="email" required /></label>
        <label>Password<input name="password" type="password" minLength={12} autoComplete={register ? 'new-password' : 'current-password'} required /></label>
        <button disabled={form.busy}>{register ? 'Create account' : 'Sign in'}</button>
      </form>
      <button className="text-button" onClick={() => setRegister(!register)}>{register ? 'Use an existing account' : 'Create an account'}</button>
    </Panel>
  </div>;
}

function TenantHome({ identity }: { identity: Identity }) {
  const form = useForm();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = new FormData(event.currentTarget).get('name');
    void form.run(async () => {
      const tenant = await post<{ id: string }>('/api/v1/tenants', { name });
      location.assign(`${scope(tenant.id)}/datasets`);
    });
  }
  return <><h1>Workspaces</h1><div className="work-grid">
    <Panel title="Your workspaces"><ul className="record-list">{identity.memberships.filter(m => m.active).map(m =>
      <li key={m.tenant_id}><a href={`${scope(m.tenant_id)}/datasets`}>{m.tenant_name}</a><span>{m.role}</span></li>)}</ul>
      {!identity.memberships.some(m => m.active) && <p className="muted">Create a workspace to import your first dataset.</p>}</Panel>
    <Panel title="Create a workspace"><Notice error={form.error} /><form onSubmit={submit} className="stack">
      <label>Workspace name<input name="name" required maxLength={120} /></label><button disabled={form.busy}>Create workspace</button>
    </form></Panel>
  </div></>;
}

function More({ cursor, onMore }: { cursor?: string | null; onMore: (cursor: string) => void }) {
  return cursor ? <button className="secondary" onClick={() => onMore(cursor)}>Next page</button> : null;
}

function Datasets({ tenant, canWrite }: { tenant: string; canWrite: boolean }) {
  const [cursor, setCursor] = useState<string>();
  const list = useRead<Page<Dataset>>(`${api(tenant)}/datasets${cursor ? `?cursor=${cursor}` : ''}`);
  const form = useForm();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const timezone = String(fields.get('timezone')).trim();
    const payload = { name: fields.get('name'), currency: String(fields.get('currency')).toUpperCase(),
      timezone_basis: timezone ? 'declared' : 'unknown', timezone_name: timezone || null };
    void form.run(async () => {
      const created = await post<Dataset>(`${api(tenant)}/datasets`, payload, form.key(payload));
      location.assign(`${scope(tenant)}/datasets/${created.id}/import`);
    });
  }
  return <><h1>Datasets</h1><div className="work-grid">
    <Panel title="Dataset library">
      <Notice error={list.error} retry={list.refresh} />
      {!list.data && !list.error && <p role="status">Loading datasets…</p>}
      <ul className="record-list">{list.data?.items.map(item => <li key={item.id}>
        <a href={`${scope(tenant)}/datasets/${item.id}/import`}>{item.name}</a><span>{item.currency} · {item.archived ? 'Archived' : (item.timezone_name ?? 'Unknown timezone')}</span>
      </li>)}</ul>
      {list.data?.items.length === 0 && <p className="muted">No datasets on this page.</p>}
      <More cursor={list.data?.next_cursor} onMore={setCursor} />
      {cursor && <button className="text-button" onClick={() => setCursor(undefined)}>First page</button>}
    </Panel>
    {canWrite && <Panel title="New dataset"><Notice error={form.error} /><form onSubmit={submit} className="stack">
      <label>Dataset name<input name="name" required maxLength={120} /></label>
      <label>Currency code<input name="currency" defaultValue="USD" pattern="[a-zA-Z]{3}" required /></label>
      <label>Source timezone <span className="optional">Optional</span><input name="timezone" placeholder="America/New_York" maxLength={100} /></label>
      <button disabled={form.busy}>Create dataset</button>
    </form></Panel>}
  </div></>;
}

function useJob(tenant: string, jobId?: string | null) {
  const job = useRead<Job>(jobId ? `${api(tenant)}/jobs/${jobId}` : null);
  const [connection, setConnection] = useState('Connecting');
  const done = terminal(job.data?.status);
  const inaccessible = job.error instanceof ApiError && [401, 403, 404].includes(job.error.status);
  useEffect(() => {
    if (!jobId || done || inaccessible) return;
    let events: EventSource | undefined;
    let retry: number | undefined;
    let delay = 1000;
    let live = false;
    function connect() {
      events = new EventSource(`${api(tenant)}/events`);
      events.onopen = () => { live = true; delay = 1000; setConnection('Live updates'); void job.refresh(); };
      events.addEventListener('job.updated', (event) => {
        if (JSON.parse(event.data).resource_id === jobId) void job.refresh();
      });
      events.addEventListener('resync_required', () => { void job.refresh(); });
      events.onerror = () => {
        events?.close();
        live = false;
        setConnection('Polling every 5 seconds');
        retry = window.setTimeout(connect, delay);
        delay = Math.min(delay * 2, 30000);
      };
    }
    connect();
    const poll = window.setInterval(() => { if (!live) void job.refresh(); }, 5000);
    return () => { events?.close(); window.clearTimeout(retry); window.clearInterval(poll); };
  }, [tenant, jobId, done, inaccessible, job.refresh]);
  return { ...job, connection };
}

function JobState({ job }: { job: ReturnType<typeof useJob> }) {
  const current = job.data;
  return <div className="job-state">
    <Notice error={job.error} retry={job.refresh} />
    {current ? <>
      <div className="job-title" role="status"><strong>{stages[current.stage] ?? human(current.stage)}</strong>
        <span>{terminal(current.status) ? human(current.status) : job.connection}</span></div>
      {!terminal(current.status) && <progress aria-label="Current stage progress" max={100} value={current.progress ?? undefined} />}
      <dl className="stats compact"><div><dt>Attempt</dt><dd>{current.attempt_count}</dd></div>
        <div><dt>Rows processed</dt><dd>{current.processed_rows?.toLocaleString() ?? 'Pending'}</dd></div>
        <div><dt>Total rows</dt><dd>{current.total_rows?.toLocaleString() ?? 'Unknown'}</dd></div></dl>
      <p className="muted small">Updated {dateTime(current.updated_at)}</p>
      {current.error_code && <p className="notice" role="status">{human(current.error_code)}</p>}
    </> : !job.error && <p role="status">Loading job…</p>}
  </div>;
}

function JobPage({ tenant, jobId, canWrite }: { tenant: string; jobId: string; canWrite: boolean }) {
  const job = useJob(tenant, jobId);
  const form = useForm();
  const params = new URLSearchParams(location.search);
  const target = params.get('upload');
  const dataset = params.get('dataset');
  const version = params.get('version');
  const back = target ? `${scope(tenant)}/uploads/${target}/map` :
    (dataset && version ? `${scope(tenant)}/datasets/${dataset}/versions/${version}/review` : `${scope(tenant)}/datasets`);
  function action(name: 'cancel' | 'retry') {
    void form.run(async () => {
      const path = `${api(tenant)}/jobs/${jobId}/${name}`;
      if (name === 'retry') {
        const next = await post<Accepted>(path, undefined, form.key(name));
        if (version) params.set('version', next.resource_id);
        location.assign(`${scope(tenant)}/jobs/${next.job_id}?${params}`);
      } else {
        await post(path, undefined, form.key(name));
        await job.refresh();
      }
    });
  }
  return <><a className="back" href={back}>{target ? 'Back to upload' : version ? 'Back to candidate' : 'Back to datasets'}</a>
    <h1>Job progress</h1><Panel title="Worker status"><JobState job={job} /><Notice error={form.error} />
      {canWrite && job.data && job.data.status !== 'succeeded' && <button className="secondary" disabled={form.busy}
        onClick={() => action(terminal(job.data?.status) ? 'retry' : 'cancel')}>
        {terminal(job.data.status) ? 'Retry job' : 'Request cancellation'}</button>}
    </Panel></>;
}

function ImportPage({ tenant, datasetId, canWrite }: { tenant: string; datasetId: string; canWrite: boolean }) {
  const source = useRead<Dataset>(`${api(tenant)}/datasets/${datasetId}`);
  const [cursor, setCursor] = useState<string>();
  const [versionCursor, setVersionCursor] = useState<string>();
  const uploads = useRead<Page<Upload>>(`${api(tenant)}/datasets/${datasetId}/uploads${cursor ? `?cursor=${cursor}` : ''}`);
  const versions = useRead<Page<Version>>(`${api(tenant)}/datasets/${datasetId}/versions${versionCursor ? `?cursor=${versionCursor}` : ''}`);
  const form = useForm();
  const [bytes, setBytes] = useState<{ sent: number; total: number | null }>();
  const upload = useRef<XMLHttpRequest | null>(null);
  const fileKey = useRef(crypto.randomUUID());
  useEffect(() => () => upload.current?.abort(), []);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const file = fields.get('file') as File;
    setBytes(undefined);
    void form.run(async () => {
      const token = await csrf();
      const key = form.key([fileKey.current, fields.get('encoding')]);
      const accepted = await new Promise<Accepted>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        upload.current = xhr;
        xhr.open('POST', `${api(tenant)}/datasets/${datasetId}/uploads`);
        xhr.responseType = 'json';
        xhr.setRequestHeader('X-CSRF-Token', token);
        xhr.setRequestHeader('Idempotency-Key', key);
        xhr.upload.onprogress = (event) => setBytes({ sent: event.loaded, total: event.lengthComputable ? event.total : null });
        xhr.onload = () => xhr.status === 202 && xhr.response ? resolve(xhr.response) : reject(problem(xhr.status, xhr.response));
        xhr.onabort = () => reject(new DOMException('Cancelled', 'AbortError'));
        xhr.onerror = () => reject(new Error('Upload connection interrupted.'));
        xhr.send(fields);
      });
      location.assign(`${scope(tenant)}/uploads/${accepted.resource_id}/map`);
    });
  }
  return <><a className="back" href={`${scope(tenant)}/datasets`}>All datasets</a>
    <h1>{source.data?.name ?? 'Dataset import'}</h1><Notice error={source.error} retry={source.refresh} />
    {source.data && <p className="page-meta">{source.data.currency} · {source.data.timezone_name ?? 'Source timezone unknown'}</p>}
    {source.data && <div className="work-grid">
      {canWrite && !source.data.archived && <Panel title="Upload a source file"><p className="muted">CSV or XLSX, up to 100 MiB.</p>
        <Notice error={form.error} /><form onSubmit={submit} className="stack">
          <label>Retail file<input name="file" type="file" accept=".csv,.xlsx" required disabled={form.busy}
            onChange={() => { fileKey.current = crypto.randomUUID(); }} /></label>
          <label>Text encoding<select name="encoding" defaultValue="utf-8-sig" disabled={form.busy}>
            <option value="utf-8-sig">UTF-8 (with or without BOM)</option><option value="utf-8">UTF-8</option>
            <option value="cp1252">Windows-1252</option></select></label>
          <div className="actions"><button disabled={form.busy}>Upload and profile</button>
            {form.busy && <button type="button" className="secondary" onClick={() => upload.current?.abort()}>Cancel upload</button>}</div>
          {form.busy && bytes && <div role="status"><progress aria-label="Bytes sent" value={bytes.total ? bytes.sent : undefined}
            max={bytes.total ?? undefined} /><p className="muted">{bytes.sent.toLocaleString()} bytes sent{bytes.total && ` of ${bytes.total.toLocaleString()}`}</p></div>}
        </form>
      </Panel>}
      <div className="stack">
        <Panel title="Source files"><Notice error={uploads.error} retry={uploads.refresh} />
          <ul className="record-list">{uploads.data?.items.map(item => <li key={item.id}>
            <a href={`${scope(tenant)}/uploads/${item.id}/map`}>{item.original_name}</a><span>{human(item.status)}</span>
          </li>)}</ul>
          {!uploads.error && <p className="muted">{!uploads.data ? 'Loading sources…' : uploads.data.items.length === 0 ? 'No imports on this page.' : ''}</p>}
          <More cursor={uploads.data?.next_cursor} onMore={setCursor} />
          {cursor && <button className="text-button" onClick={() => setCursor(undefined)}>First page</button>}
        </Panel>
        <Panel title="Version candidates"><Notice error={versions.error} retry={versions.refresh} />
          <ul className="record-list">{versions.data?.items.map(item => <li key={item.id}>
            <a href={`${scope(tenant)}/datasets/${datasetId}/versions/${item.id}/review`}>{dateTime(item.created_at)}</a><span>{human(item.state)}</span>
          </li>)}</ul>
          {!versions.error && <p className="muted">{!versions.data ? 'Loading versions…' : versions.data.items.length === 0 ? 'No candidates on this page.' : ''}</p>}
          <More cursor={versions.data?.next_cursor} onMore={setVersionCursor} />
          {versionCursor && <button className="text-button" onClick={() => setVersionCursor(undefined)}>First page</button>}
        </Panel>
      </div>
    </div>}
  </>;
}

const fields = [
  ['invoice_id', 'Invoice ID', true], ['product_id', 'Product ID', true], ['event_local', 'Local event time', true],
  ['quantity', 'Quantity', true], ['unit_price', 'Unit price', true], ['customer_id', 'Customer ID', false],
  ['country', 'Country', false], ['description', 'Description', false], ['external_line_id', 'External line ID', false],
  ['transaction_type', 'Transaction type', false], ['currency', 'Row currency', false],
] as const;

const tokens = (value: FormDataEntryValue | null) => String(value ?? '').split(',').map(part => part.trim()).filter(Boolean);

function Profile({ sheet }: { sheet?: Sheet }) {
  if (!sheet) return null;
  return <details className="details">
    <summary>Detected columns and examples ({sheet.columns.length})</summary>
    {sheet.columns.length ? <div className="table-wrap"><table><thead><tr><th scope="col">Column</th>
      <th scope="col">Inferred type</th><th scope="col">Example values</th></tr></thead><tbody>{sheet.columns.map((column, index) =>
      <tr key={index}><th scope="row">{column.name}</th><td>{column.inferred_type}</td>
        <td>{column.examples.filter(Boolean).join(' · ') || 'Empty'}</td></tr>)}</tbody></table></div> :
      <p className="muted">Enter the actual header row and column names below.</p>}
  </details>;
}

function MappingForm({ tenant, upload, onSave }: { tenant: string; upload: Upload; onSave: (mapping: Mapping) => void }) {
  const [selected, select] = useState(upload.sheets[0]?.sheet_name ?? '');
  const sheet = upload.sheets.find(item => item.sheet_name === selected);
  const form = useForm();
  const workbook = upload.original_name.toLowerCase().endsWith('.xlsx');
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const transactionTypes = Object.fromEntries(['sale', 'return', 'adjustment'].flatMap(
      kind => tokens(values.get(kind)).map(value => [value, kind])));
    const payload = {
      sheet_name: selected, field_map: Object.fromEntries(fields.flatMap(([key]) => values.get(key) ? [[key, values.get(key)]] : [])),
      parse_options: { encoding: values.get('mapping_encoding') ?? upload.encoding, delimiter: values.get('delimiter') ?? ',',
        header_row: Number(values.get('header_row')), date_format: values.get('date_format'),
        decimal_separator: values.get('decimal_separator'), thousands_separator: values.get('thousands_separator') || null },
      semantic_rules: { cancellation_prefixes: tokens(values.get('cancellations')),
        non_merchandise_product_codes: tokens(values.get('non_merchandise')), transaction_type_values: transactionTypes,
        duplicate_content_policy: 'retain_and_flag', contradictory_sign_policy: 'quarantine', missing_customer_policy: 'retain_for_sales' },
    };
    void form.run(async () => {
      onSave(await post(`${api(tenant)}/uploads/${upload.id}/mappings`, payload, form.key(payload)));
    });
  }
  return <Panel title="Map source columns"><Notice error={form.error} />
    {workbook && <label>Worksheet<input list="worksheets" value={selected} onChange={event => select(event.target.value)} />
      <datalist id="worksheets">{upload.sheets.map(item => <option key={item.sheet_name} value={item.sheet_name} />)}</datalist>
    </label>}
    <Profile sheet={sheet} />
    <form onSubmit={submit} className="stack" key={selected}>
      <div className="field-grid">
        <label>Header row<input name="header_row" type="number" min={1} max={100} defaultValue={1} required /></label>
        <label>Date format<select name="date_format">{['ISO8601', 'DD/MM/YYYY', 'MM/DD/YYYY', 'DD/MM/YYYY HH:mm', 'MM/DD/YYYY HH:mm']
          .map(item => <option key={item}>{item}</option>)}</select></label>
        {!workbook && <>
          <label>Delimiter<select name="delimiter" defaultValue={sheet?.delimiter ?? ','}><option value=",">Comma</option>
            <option value=";">Semicolon</option><option value={'\t'}>Tab</option><option value="|">Pipe</option></select></label>
          <label>Mapping encoding<select name="mapping_encoding" defaultValue={upload.encoding}>
            <option value="utf-8-sig">UTF-8 (with or without BOM)</option><option value="utf-8">UTF-8</option>
            <option value="cp1252">Windows-1252</option></select></label>
        </>}
        <label>Decimal separator<select name="decimal_separator"><option value=".">Period</option><option value=",">Comma</option></select></label>
        <label>Thousands separator<select name="thousands_separator"><option value="">None</option><option value=".">Period</option>
          <option value=",">Comma</option><option value=" ">Space</option></select></label>
      </div>
      <fieldset><legend>Canonical fields</legend><div className="field-grid">
        {fields.map(([key, name, required]) => <label key={key}>{name}{!required && <span className="optional"> Optional</span>}
          <input name={key} list="source-columns" autoComplete="off" maxLength={200} required={required} />
        </label>)}
      </div></fieldset>
      <datalist id="source-columns">{sheet?.columns.map((column, index) => <option key={index} value={column.name} />)}</datalist>
      <details className="details"><summary>Retail classification rules</summary>
        <p className="muted">Separate multiple entries with commas.</p><div className="field-grid">
          <label>Cancellation invoice prefixes<input name="cancellations" /></label>
          <label>Non-merchandise product codes<input name="non_merchandise" /></label>
          <label>Sale type values<input name="sale" /></label><label>Return type values<input name="return" /></label>
          <label>Adjustment type values<input name="adjustment" /></label>
        </div>
      </details>
      <button disabled={form.busy || (workbook && !selected.trim())}>Save mapping revision</button>
    </form>
  </Panel>;
}

function PreviewTable({ preview }: { preview: Preview }) {
  const visible = ['invoice_id', 'product_id', 'event_local', 'quantity', 'unit_price'] as const;
  if (!preview.rows.length) return <p className="muted">The selected header has no data rows.</p>;
  return <div className="table-wrap" tabIndex={0} aria-label="Scrollable transformed preview">
    <table className="preview"><caption>Sample preview · up to 20 rows</caption><thead><tr><th scope="col">Source row</th>
      {visible.map(key => <th key={key} scope="col">{fields.find(field => field[0] === key)?.[1]}</th>)}
      <th scope="col">Amount</th><th scope="col">Classification</th></tr></thead>
      <tbody>{preview.rows.map(row => <tr key={row.source_row_number}><th scope="row">{row.source_row_number}</th>
        {visible.map(key => <td key={key}><span className="original">{row.original[key] ?? 'Empty'}</span>
          <strong>{row[key] ?? 'Unavailable'}</strong></td>)}
        <td>{row.signed_amount ?? 'Unavailable'}</td><td>{row.bucket}
          {row.rule_codes.length > 0 && <small>{row.rule_codes.map(human).join(', ')}</small>}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function Revisions({ tenant, upload, canWrite, saved }: { tenant: string; upload: Upload; canWrite: boolean; saved?: Mapping }) {
  const [cursor, setCursor] = useState<string>();
  const list = useRead<Page<Mapping>>(`${api(tenant)}/uploads/${upload.id}/mappings${cursor ? `?cursor=${cursor}` : ''}`);
  const [selected, setSelected] = useState<Mapping[]>([]);
  const [preview, setPreview] = useState<Preview>();
  const previewForm = useForm();
  const buildForm = useForm();
  useEffect(() => {
    if (!saved) return;
    setSelected(prior => [...prior.filter(item => item.sheet_name !== saved.sheet_name), saved]);
    setPreview(undefined);
    void list.refresh();
  }, [saved, list.refresh]);
  function inspect(mapping: Mapping) {
    setPreview(undefined);
    void previewForm.run(async () => setPreview(await post(`${api(tenant)}/mappings/${mapping.id}/preview`)));
  }
  function build(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const scopeDates = tokens(values.get('unknown_dates'));
    const payload = { mapping_ids: selected.map(mapping => mapping.id), source_mode: 'replacement', base_version_id: null,
      coverage: { complete_from: values.get('complete_from'), complete_to: values.get('complete_to'),
        assertion: values.get('assertion'), missing_day_policy: values.get('missing_day_policy'), unknown_dates: scopeDates } };
    void buildForm.run(async () => {
      const accepted = await post<Accepted>(`${api(tenant)}/datasets/${upload.dataset_id}/versions`, payload, buildForm.key(payload));
      location.assign(`${scope(tenant)}/datasets/${upload.dataset_id}/versions/${accepted.resource_id}/review`);
    });
  }
  return <>
    <Panel title="Mapping revisions">
      <Notice error={list.error} retry={list.refresh} /><Notice error={previewForm.error} />
      {saved && <p role="status" className="good">Saved revision {saved.revision}.</p>}
      {!list.error && !list.data && <p role="status">Loading mapping revisions…</p>}
      {list.data?.items.length === 0 && <p className="muted">No saved mappings on this page.</p>}
      <ul className="record-list">{list.data?.items.slice().sort((a, b) => b.revision - a.revision).map(item =>
        <li key={item.id}><div>
          {canWrite ? <label className="check"><input type="checkbox" checked={selected.some(value => value.id === item.id)}
            onChange={event => setSelected(prior => event.target.checked ?
              [...prior.filter(value => value.sheet_name !== item.sheet_name), item] : prior.filter(value => value.id !== item.id))} />
            Revision {item.revision}{item.sheet_name && ` · ${item.sheet_name}`}</label> :
            <strong>Revision {item.revision}{item.sheet_name && ` · ${item.sheet_name}`}</strong>}
          <p className="muted small">{Object.entries(item.field_map).map(([field, column]) => `${human(field)} ← ${column}`).join(' · ')}</p>
        </div>{canWrite && <button className="secondary" disabled={previewForm.busy}
          onClick={() => inspect(item)}>Preview revision {item.revision}</button>}</li>)}</ul>
      <More cursor={list.data?.next_cursor} onMore={setCursor} />
      {cursor && <button className="text-button" onClick={() => setCursor(undefined)}>First page</button>}
      {preview && <PreviewTable preview={preview} />}
    </Panel>
    {canWrite && selected.length > 0 && <Panel title="Build a version candidate">
      <p className="muted">Selected revisions {selected.map(mapping => mapping.revision).join(', ')}. Declare the source coverage.</p>
      <Notice error={buildForm.error} /><form onSubmit={build} className="stack">
        <div className="field-grid">
          <label>Coverage start<input type="date" name="complete_from" required /></label>
          <label>Coverage end<input type="date" name="complete_to" required /></label>
          <label>Missing day policy<select name="missing_day_policy"><option value="unknown">Unknown</option>
            <option value="observed_zero">Observed zero sales</option></select></label>
          <label>Unknown dates <span className="optional">Optional</span><input name="unknown_dates" placeholder="YYYY-MM-DD, YYYY-MM-DD" /></label>
        </div>
        <label>Coverage assertion<textarea name="assertion" minLength={10} maxLength={2000} rows={3} required /></label>
        <button disabled={buildForm.busy}>Build canonical Parquet</button>
      </form>
    </Panel>}
  </>;
}

function MappingPage({ tenant, uploadId, canWrite }: { tenant: string; uploadId: string; canWrite: boolean }) {
  const source = useRead<Upload>(`${api(tenant)}/uploads/${uploadId}`);
  const job = useJob(tenant, source.data?.job_id);
  const [saved, setSaved] = useState<Mapping>();
  useEffect(() => { if (terminal(job.data?.status)) void source.refresh(); }, [job.data?.status, source.refresh]);
  const item = source.data;
  return <><a className="back" href={item ? `${scope(tenant)}/datasets/${item.dataset_id}/import` : `${scope(tenant)}/datasets`}>Back to imports</a>
    <h1>{item?.original_name ?? 'Upload and mapping'}</h1><Notice error={source.error} retry={source.refresh} />
    {!source.error && !item && <p role="status">Loading source…</p>}
    {item && <div className="stack">
      <Panel title="Source profile">
        <dl className="stats"><div><dt>File size</dt><dd>{item.size_bytes.toLocaleString()} bytes</dd></div>
          <div><dt>Profile status</dt><dd>{human(item.status)}</dd></div>
          <div className="digest"><dt>Original SHA-256</dt><dd><code>{item.sha256}</code></dd></div></dl>
        {item.warnings.length > 0 && <p className="notice">{item.warnings.map(human).join(', ')}</p>}
        {item.status !== 'profiled' && item.job_id && <JobState job={job} />}
        {item.job_id && <a href={`${scope(tenant)}/jobs/${item.job_id}?upload=${item.id}`}>Open profiling job</a>}
      </Panel>
      {item.status === 'profiled' && <>
        {canWrite && <MappingForm tenant={tenant} upload={item} onSave={setSaved} />}
        {!canWrite && <Panel title="Detected sheets">{item.sheets.map(sheet => <div key={sheet.sheet_name}>
          <h3>{sheet.sheet_name || 'CSV'}</h3><Profile sheet={sheet} /></div>)}</Panel>}
        <Revisions tenant={tenant} upload={item} canWrite={canWrite} saved={saved} />
      </>}
    </div>}
  </>;
}

function Candidate({ tenant, dataset, versionId }: { tenant: string; dataset: string; versionId: string }) {
  const resource = useRead<Version>(`${api(tenant)}/versions/${versionId}`);
  const version = resource.data;
  const job = useJob(tenant, version?.dataset_id === dataset ? version.job_id : null);
  useEffect(() => { if (terminal(job.data?.status)) void resource.refresh(); }, [job.data?.status, resource.refresh]);
  return <><a className="back" href={`${scope(tenant)}/datasets/${dataset}/import`}>Back to imports</a>
    <h1>Version candidate</h1><Notice error={resource.error} retry={resource.refresh} />
    {!version && !resource.error && <p role="status">Loading candidate…</p>}
    {version && (version.dataset_id !== dataset ? <Notice error="The candidate could not be found in this dataset." /> :
      <div className="stack"><Panel title="Canonical build"><JobState job={job} />
        <a href={`${scope(tenant)}/jobs/${version.job_id}?dataset=${dataset}&version=${version.id}`}>Open build job</a>
      </Panel>
      {version.state === 'review' && <Panel title="Candidate ready for review">
        <dl className="stats"><div><dt>Source rows</dt><dd>{version.source_rows}</dd></div>
          <div><dt>Accepted rows</dt><dd>{version.accepted_rows}</dd></div>
          <div><dt>Excluded rows</dt><dd>{version.excluded_rows}</dd></div>
          <div><dt>Unparseable rows</dt><dd>{version.unparseable_rows}</dd></div>
          <div><dt>Reconciliation difference</dt><dd>{version.reconciliation_difference}</dd></div>
          <div className="digest"><dt>Manifest SHA-256</dt><dd><code>{version.manifest_sha256}</code></dd></div>
        </dl>
      </Panel>}</div>)}
  </>;
}

function Workspace({ member, route }: { member: Membership; route: string[] }) {
  const tenant = member.tenant_id;
  const canWrite = member.role !== 'viewer';
  if (route.length === 1 && route[0] === 'datasets') return <Datasets tenant={tenant} canWrite={canWrite} />;
  if (route.length === 3 && route[0] === 'datasets' && route[2] === 'import')
    return <ImportPage tenant={tenant} datasetId={route[1]} canWrite={canWrite} />;
  if (route.length === 5 && route[0] === 'datasets' && route[2] === 'versions' && route[4] === 'review')
    return <Candidate tenant={tenant} dataset={route[1]} versionId={route[3]} />;
  if (route.length === 3 && route[0] === 'uploads' && route[2] === 'map')
    return <MappingPage tenant={tenant} uploadId={route[1]} canWrite={canWrite} />;
  if (route.length === 2 && route[0] === 'jobs') return <JobPage tenant={tenant} jobId={route[1]} canWrite={canWrite} />;
  return <Notice error="This workspace page could not be found." />;
}

function App() {
  const account = useRead<Identity>('/api/v1/me');
  const logout = useForm();
  const path = location.pathname.split('/').filter(Boolean);
  const tenant = path[0] === 't' ? path[1] : undefined;
  const member = account.data?.memberships.find(item => item.active && item.tenant_id === tenant);
  return <>
    <a className="skip" href="#main">Skip to content</a>
    <header className="site-header"><div className="shell header-inner">
      <a className="brand" href="/"><span aria-hidden="true" className="brand-mark"><i /><i /><i /></span>CommerceIQ</a>
      {account.data && <nav aria-label="Workspace navigation">
        {member && <a href={`${scope(member.tenant_id)}/datasets`}>Datasets</a>}
        <select aria-label="Switch workspace" value={member?.tenant_id ?? ''} onChange={event => {
          const value = event.target.value;
          const hasEdits = document.querySelector('main form:focus-within');
          if (hasEdits && !window.confirm('Switch workspace and discard unsaved changes?')) return;
          location.assign(value ? `${scope(value)}/datasets` : '/');
        }}><option value="">Workspaces</option>{account.data.memberships.filter(item => item.active).map(item =>
          <option key={item.tenant_id} value={item.tenant_id}>{item.tenant_name}</option>)}</select>
        <button type="button" className="text-button" disabled={logout.busy} onClick={() => void logout.run(async () => {
          await post('/api/v1/auth/logout'); location.assign('/');
        })}>Sign out</button>
      </nav>}
    </div></header>
    <main className="shell main" id="main">
      <Notice error={logout.error} />
      {account.data ? (tenant ? (member ? <Workspace member={member} route={path.slice(2)} /> :
        <Notice error="This workspace is unavailable for your account." />) : <TenantHome identity={account.data} />) :
        account.error instanceof ApiError && account.error.status === 401 ? <Account onSignedIn={account.refresh} /> :
          account.error ? <Notice error={account.error} retry={account.refresh} /> : <p role="status">Loading workspace…</p>}
    </main>
  </>;
}

createRoot(document.getElementById('root')!).render(<App />);
