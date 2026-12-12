import { useId, useState, type FormEvent } from 'react';
import { ApiError, api, forecastLink, get, patch, post, scope, type Dataset, type Membership, type Page, type VersionDetail } from './workbench-api';
import { Notice, PageActions, Panel, unitText, useForm, useRead } from './workbench-ui';
import { overviewLink, Table } from './overview';

type DatasetScope = { tenant: string; datasetId: string; canWrite: boolean };
type Scenario = {
  id: string; dataset_id: string; version_id: string; experiment_id: string | null;
  title: string; observations: string; assumptions: string; limitations: string;
  adjustment_pct: string | null; status: keyof typeof scenarioStates; revision: number;
};
type Task = {
  id: string; title: string; assignee_id: string | null; due_date: string | null;
  status: keyof typeof taskStates; outcome: string | null; revision: number;
};
type Member = Membership & { user_id: string };

const scenarioStates = { draft: 'Draft', reviewed: 'Reviewed', archived: 'Archived' };
const taskStates = { todo: 'To do', in_progress: 'In progress', done: 'Done', cancelled: 'Cancelled' };
const libraryLink = (tenant: string, datasetId: string, version?: string) =>
  `${scope(tenant)}/datasets/${datasetId}/scenarios${version ? `?version=${version}` : ''}`;
const readText = (fields: FormData, name: string) => String(fields.get(name) ?? '');
const conflict = (error: unknown) => error instanceof ApiError && error.code === 'REVISION_CONFLICT';

function StatusField({ states, value }: { states: Record<string, string>; value: string }) {
  const labelId = useId();
  return <label><span id={labelId}>Status</span><select aria-labelledby={labelId} name="status" defaultValue={value}>
    {Object.entries(states).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
  </select></label>;
}

function SaveDecision({ form, label, reload, disabled = false }: {
  form: ReturnType<typeof useForm>; label: string; reload?: () => Promise<unknown>; disabled?: boolean;
}) {
  const stale = conflict(form.error);
  return <>
    <Notice error={form.error} />
    <div className="actions">
      <button disabled={form.busy || stale || disabled}>{form.busy ? 'Saving…' : label}</button>
      {stale && reload && <button type="button" className="secondary" onClick={() => void reload()}>
        Discard edits and load latest</button>}
    </div>
  </>;
}

function ScenarioForm({ path, saved, version, experiment, onSave, reload }: {
  path: string; saved?: Scenario; version: string; experiment?: string;
  onSave: (saved: Scenario) => void; reload?: () => Promise<unknown>;
}) {
  const form = useForm();
  const comparison = !!experiment || saved?.adjustment_pct != null;
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const notes = {
      title: readText(fields, 'title'), observations: readText(fields, 'observations'),
      assumptions: readText(fields, 'assumptions'), limitations: readText(fields, 'limitations'),
    };
    const adjustment_pct = comparison ? Number(fields.get('adjustment')) : null;
    void form.run(async () => {
      if (saved) {
        onSave(await patch(path, { ...notes, ...(comparison && { adjustment_pct }), status: fields.get('status'),
          expected_revision: saved.revision }));
      } else {
        const payload = { ...notes, version_id: version, experiment_id: experiment ?? null, adjustment_pct };
        onSave(await post(path, payload, form.key(payload)));
      }
    });
  }
  return <form className="stack" onSubmit={submit} aria-busy={form.busy}>
    <label>Scenario title<input name="title" defaultValue={saved?.title} maxLength={160} required /></label>
    <label>Assumptions<textarea name="assumptions" defaultValue={saved?.assumptions} rows={3}
      minLength={5} maxLength={4000} required /></label>
    {comparison && <label>Adjustment (%)<input name="adjustment" type="number" min={-100} max={1000}
      step="0.001" defaultValue={saved?.adjustment_pct ?? ''} required /></label>}
    <label>Observations<textarea name="observations" defaultValue={saved?.observations} rows={3} maxLength={8000} /></label>
    <label>Limitations and open questions<textarea name="limitations" defaultValue={saved?.limitations} rows={2} maxLength={8000} /></label>
    {saved && <StatusField states={scenarioStates} value={saved.status} />}
    <SaveDecision form={form} label={saved ? 'Save scenario' : comparison ? 'Save comparison' : 'Create scenario'} reload={reload} />
  </form>;
}

export function ForecastScenarioForm({ tenant, datasetId, version, experiment }: {
  tenant: string; datasetId: string; version: string; experiment: string;
}) {
  return <Panel title="Assumption-based comparison">
    <p>Apply your percentage to each predicted quantity. The comparison represents a planning assumption and does not estimate a causal effect.</p>
    <ScenarioForm path={`${api(tenant)}/datasets/${datasetId}/scenarios`} version={version} experiment={experiment}
      onSave={saved => location.assign(`${libraryLink(tenant, datasetId)}/${saved.id}`)} />
  </Panel>;
}

export function ScenarioLibrary({ tenant, datasetId, canWrite }: DatasetScope) {
  const [cursor, setCursor] = useState<string>();
  const datasetPath = `${api(tenant)}/datasets/${datasetId}`;
  const path = `${datasetPath}/scenarios`;
  const library = libraryLink(tenant, datasetId);
  const dataset = useRead<Dataset>(datasetPath);
  const scenarios = useRead<Page<Scenario>>(`${path}${cursor ? `?cursor=${cursor}` : ''}`);
  const selectedVersion = new URLSearchParams(location.search).get('version');
  const version = selectedVersion || dataset.data?.current_version_id;
  const snapshot = useRead<VersionDetail>(canWrite && version && dataset.data ? `${api(tenant)}/versions/${encodeURIComponent(version)}` : null);
  const ready = snapshot.data?.dataset_id === datasetId && snapshot.data?.state === 'ready';
  return <>
    <a className="back" href={overviewLink(tenant, datasetId, selectedVersion ? encodeURIComponent(selectedVersion) : undefined)}>Dataset overview</a>
    <h1>Decision scenarios</h1>
    <Notice error={dataset.error} retry={dataset.refresh} />
    {!dataset.data && !dataset.error && <p role="status">Loading dataset…</p>}
    {dataset.data && !dataset.error && <><p className="page-meta">{dataset.data.name}</p><div className="work-grid">
      <Panel title="Saved scenarios">
        <Notice error={scenarios.error} retry={scenarios.refresh} />
        {!scenarios.error && !scenarios.data && <p role="status">Loading scenarios…</p>}
        {scenarios.data?.items.length === 0 && <p className="muted">No scenarios on this page.</p>}
        <ul className="record-list">{scenarios.data?.items.map(item => <li key={item.id}>
          <div><a href={`${library}/${item.id}`}>{item.title}</a></div>
          <span>{scenarioStates[item.status]} · Revision {item.revision}</span>
        </li>)}</ul>
        <PageActions cursor={cursor} next={scenarios.data?.next_cursor} select={setCursor} />
      </Panel>
      {canWrite && <Panel title="New scenario">
        <Notice error={snapshot.error} retry={snapshot.refresh} />
        {!version && <p>Publish a dataset version before creating a scenario.</p>}
        {version && !snapshot.data && !snapshot.error && <p role="status">Checking the selected version…</p>}
        {snapshot.data && !ready && <Notice error="Choose a published version from this dataset's overview." />}
        {ready && version && !snapshot.error && <>
          <p>Snapshot <a href={overviewLink(tenant, datasetId, version)}>{version}</a></p>
          <ScenarioForm path={path} version={version} onSave={saved => location.assign(`${library}/${saved.id}`)} />
        </>}
      </Panel>}
    </div></>}
  </>;
}

async function activeMembers(path: string, signal: AbortSignal) {
  const members: Member[] = [];
  let cursor: string | null = null;
  do {
    const result: Page<Member> = await get(`${path}?limit=100${cursor ? `&cursor=${cursor}` : ''}`, signal);
    members.push(...result.items.filter(member => member.active));
    cursor = result.next_cursor;
  } while (cursor);
  return members;
}

function TaskForm({ path, members, userId, task, onSave, reload, refreshMembers }: {
  path: string; members?: Member[]; userId: string; task?: Task;
  onSave: () => void; reload?: () => Promise<unknown>; refreshMembers: () => Promise<unknown>;
}) {
  const form = useForm();
  const current = task?.assignee_id ?? '';
  const [assignee, setAssignee] = useState(current);
  const unavailable = Boolean(assignee && assignee !== current && members &&
    !members.some(member => member.user_id === assignee));
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (unavailable) return;
    const element = event.currentTarget;
    const fields = new FormData(element);
    const basics = { title: fields.get('title'), due_date: fields.get('due_date') || null };
    void form.run(async () => {
      try {
        if (task) {
          await patch(path, { ...basics, ...(assignee !== current && { assignee_id: assignee || null }),
            status: fields.get('status'), outcome: fields.get('outcome') || null, expected_revision: task.revision });
        } else {
          const payload = { ...basics, assignee_id: assignee || null };
          await post(path, payload, form.key(payload));
          setAssignee('');
          element.reset();
        }
      } catch (error) {
        if (error instanceof ApiError && error.code === 'ASSIGNEE_NOT_ACTIVE') void refreshMembers();
        throw error;
      }
      onSave();
    });
  }
  return <form className="stack" onSubmit={submit} aria-busy={form.busy}>
    <label>Task title<input name="title" defaultValue={task?.title} maxLength={200} required /></label>
    <div className="field-grid">
      <label>Assignee<select value={assignee} onChange={event => setAssignee(event.target.value)} disabled={!members}>
        <option value="">Unassigned</option>
        {current && !members?.some(member => member.user_id === current) && <option value={current} disabled>
          {members ? 'Inactive member' : 'Current member'} · {current}</option>}
        {unavailable && <option value={assignee} disabled>Inactive member · {assignee}</option>}
        {members?.map(member => <option key={member.user_id} value={member.user_id}>
          {member.user_id === userId ? `You · ${member.role}` : `${member.role} · ${member.user_id}`}</option>)}
      </select></label>
      <label>Due date<input name="due_date" type="date" max="9999-12-31" defaultValue={task?.due_date ?? ''} /></label>
    </div>
    {task && <><StatusField states={taskStates} value={task.status} />
      <label>Outcome<textarea name="outcome" defaultValue={task.outcome ?? ''} rows={3} maxLength={4000} /></label>
      <p className="muted small">To mark this task done, describe what was done in at least five nonblank characters.</p></>}
    <SaveDecision form={form} label={task ? 'Save task' : 'Create task'} reload={reload} disabled={unavailable} />
  </form>;
}

function ScenarioTasks({ tenant, scenarioId, canWrite, userId }: Omit<DatasetScope, 'datasetId'> & { scenarioId: string; userId: string }) {
  const [cursor, setCursor] = useState<string>();
  const [notice, setNotice] = useState('');
  const path = `${api(tenant)}/scenarios/${scenarioId}/tasks`;
  const tasks = useRead<Page<Task>>(`${path}${cursor ? `?cursor=${cursor}` : ''}`);
  const members = useRead(`${api(tenant)}/memberships`, activeMembers);
  function saved(message: string, firstPage = false) {
    setNotice(message);
    if (firstPage && cursor) setCursor(undefined);
    else void tasks.refresh();
    void members.refresh();
  }
  return <div className="stack">
    <Panel title="Decision tasks">
      {notice && <p className="good" role="status">{notice}</p>}
      <Notice error={tasks.error} retry={tasks.refresh} />
      <Notice error={members.error} retry={members.refresh} />
      {!tasks.data && !tasks.error && <p role="status">Loading tasks…</p>}
      {tasks.data?.items.length === 0 && <p className="muted">No tasks on this page.</p>}
      <ul className="decision-tasks">{tasks.data?.items.map(task => <li key={task.id}>
        <h3>{task.title}</h3>
        <p className="muted small">{taskStates[task.status]} · Revision {task.revision}</p>
        <p>Assignee {task.assignee_id === userId ? 'You' : (task.assignee_id ?? 'Unassigned')}
          {task.assignee_id && members.data && !members.data.some(member => member.user_id === task.assignee_id) && ' (inactive)'}</p>
        {task.due_date && <p>Due <time>{task.due_date}</time></p>}
        {task.outcome && <p className="decision-note">{task.outcome}</p>}
        {canWrite && <details className="details"><summary>Edit task</summary>
          <TaskForm key={task.revision} path={`${api(tenant)}/tasks/${task.id}`} members={members.data} userId={userId}
            task={task} refreshMembers={members.refresh} onSave={() => saved('Task saved.')} reload={async () => {
              await Promise.all([tasks.refresh(), members.refresh()]);
            }} />
        </details>}
      </li>)}</ul>
      <PageActions cursor={cursor} next={tasks.data?.next_cursor} select={setCursor} />
    </Panel>
    {canWrite && <Panel title="New decision task">
      <TaskForm path={path} members={members.data} userId={userId} refreshMembers={members.refresh}
        onSave={() => saved('Task created.', true)} />
    </Panel>}
  </div>;
}

function ScenarioComparison({ path, scenario, reload }: { path: string; scenario: Scenario; reload: () => void }) {
  const [cursor, setCursor] = useState<string>();
  const read = useRead<{
    assumption: string; revision: number; next_cursor: string | null;
    points: { product_id: string; date: string; baseline_units: string; adjusted_units: string; difference_units: string }[];
  }>(`${path}/projection${cursor ? `?cursor=${cursor}` : ''}`);
  const result = read.data?.revision === scenario.revision && !read.error ? read.data : undefined;
  const stale = (read.data && !read.error && !result) ||
    (read.error instanceof ApiError && ['INVALID_PREDICTION_CURSOR', 'PROJECTION_NOT_AVAILABLE'].includes(read.error.code));
  return <Panel title="Assumption-based comparison">
    <p>Saved adjustment {unitText(scenario.adjustment_pct ?? '')}%. This arithmetic comparison does not estimate a causal effect. Quantities are in units.</p>
    {stale ? <Notice error="Load the latest scenario to view its comparison." retry={() => { setCursor(undefined); reload(); }} /> :
      <Notice error={read.error} retry={read.refresh} />}
    {!read.error && !read.data && <p role="status">Loading comparison…</p>}
    {result && <Table className="scenario-projection" name="Scenario projection"
      headers={['Product', 'Date', 'Baseline', 'Adjusted', 'Change']}>
      {result.points.map(point => <tr key={`${point.product_id}/${point.date}`}><th scope="row">{point.product_id}</th>
        <td>{point.date}</td><td>{unitText(point.baseline_units)}</td><td>{unitText(point.adjusted_units)}</td>
        <td>{unitText(point.difference_units)}</td></tr>)}
    </Table>}
    <PageActions cursor={cursor} next={result?.next_cursor} select={setCursor} />
  </Panel>;
}

export function ScenarioDetail({ tenant, datasetId, scenarioId, canWrite, userId }: DatasetScope & { scenarioId: string; userId: string }) {
  const path = `${api(tenant)}/scenarios/${scenarioId}`;
  const read = useRead<Scenario>(path);
  const [saved, setSaved] = useState<Scenario>();
  const latest = read.data && saved && saved.revision >= read.data.revision ? saved : read.data;
  const scenario = latest?.dataset_id === datasetId ? latest : undefined;
  return <>
    <a className="back" href={libraryLink(tenant, datasetId, scenario?.version_id)}>Decision scenarios</a>
    <h1>{scenario?.title ?? 'Decision scenario'}</h1>
    <Notice error={read.error} retry={read.refresh} />
    {!latest && !read.error && <p role="status">Loading scenario…</p>}
    {latest && !scenario && <Notice error="This scenario could not be found in this dataset." />}
    {scenario && !read.error && <div className="stack">
      <p className="page-meta">{scenarioStates[scenario.status]} · Revision {scenario.revision}</p>
      {scenario.adjustment_pct !== null && <ScenarioComparison key={scenario.revision} path={path} scenario={scenario}
        reload={read.refresh} />}
      <div className="work-grid">
        <Panel title="Scenario notes">
          <div className="stack">
            <p>Snapshot <a href={overviewLink(tenant, datasetId, scenario.version_id)}>{scenario.version_id}</a></p>
            {scenario.experiment_id && <p><a href={forecastLink(tenant, datasetId, scenario.version_id, scenario.experiment_id)}>
              Linked forecast experiment</a></p>}
            {canWrite ? <ScenarioForm key={scenario.revision} path={path} saved={scenario} version={scenario.version_id}
              onSave={setSaved} reload={async () => { if (await read.refresh()) setSaved(undefined); }} /> :
              <dl className="stack decision-notes">
                <div><dt>Assumptions</dt><dd className="decision-note">{scenario.assumptions}</dd></div>
                {scenario.observations && <div><dt>Observations</dt><dd className="decision-note">{scenario.observations}</dd></div>}
                {scenario.limitations && <div><dt>Limitations and open questions</dt><dd className="decision-note">{scenario.limitations}</dd></div>}
              </dl>}
          </div>
        </Panel>
        <ScenarioTasks tenant={tenant} scenarioId={scenarioId} canWrite={canWrite} userId={userId} />
      </div>
    </div>}
  </>;
}
