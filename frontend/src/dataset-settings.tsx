import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import type { Dataset, DatasetSource, Problem } from './contracts';

type Feedback =
  | { kind: 'validation'; message: string; nameError?: string }
  | { kind: 'conflict' | 'revision-limit' | 'save-failed' | 'saved' };

type Panel =
  | { kind: 'loading' | 'empty' | 'forbidden' | 'read-failed' }
  | { kind: 'offline'; previous?: Dataset }
  | { kind: 'ready'; dataset: Dataset; feedback?: Feedback; saving?: boolean; refreshed?: boolean };

function denied(problem: Problem) {
  return [401, 403, 404].includes(problem.status);
}

function validateName(name: string) {
  if (!name) return 'Enter a dataset name.';
  if ([...name].length > 120) return 'Use 120 characters or fewer.';
  if (name.includes('\0')) return 'Remove the null character from the name.';
}

interface Props {
  source: DatasetSource;
  canRename: boolean;
  onReturn: () => void;
}

export function DatasetSettings({ source, canRename, onReturn }: Props) {
  const id = useId();
  const [panel, setPanel] = useState<Panel>({ kind: 'loading' });
  const [draft, setDraft] = useState('');
  const [lastSeenAt, setLastSeenAt] = useState<Date>();
  const operation = useRef<AbortController | null>(null);
  const notice = useRef<HTMLDivElement>(null);
  const nameField = useRef<HTMLInputElement>(null);

  const load = useCallback(async (previous?: Dataset, recover = false) => {
    operation.current?.abort();
    const request = new AbortController();
    operation.current = request;
    setPanel({ kind: 'loading' });
    try {
      const result = await source.read(request.signal);
      if (request.signal.aborted) return;
      if (result.kind === 'offline') {
        setPanel({ kind: 'offline', previous });
      } else if (result.kind === 'problem') {
        setDraft('');
        setPanel({ kind: denied(result.problem) ? 'forbidden' : 'read-failed' });
      } else if (result.value) {
        if (!previous || result.value.id !== previous.id) setDraft(result.value.name);
        setLastSeenAt(new Date());
        setPanel({ kind: 'ready', dataset: result.value, refreshed: recover && Boolean(previous) });
      } else {
        setDraft('');
        setPanel({ kind: 'empty' });
      }
    } catch {
      if (!request.signal.aborted) setPanel({ kind: 'read-failed' });
    }
  }, [source]);

  useEffect(() => {
    void load();
    return () => operation.current?.abort();
  }, [load]);

  const feedback = panel.kind === 'ready' ? panel.feedback : undefined;
  const refreshed = panel.kind === 'ready' && panel.refreshed;
  const { kind } = panel;
  useEffect(() => {
    if (kind === 'offline' || kind === 'forbidden' || kind === 'read-failed' ||
        (feedback && feedback.kind !== 'saved')) {
      notice.current?.focus();
    } else if (refreshed) {
      nameField.current?.focus();
    }
  }, [kind, feedback, refreshed]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (panel.kind !== 'ready' || panel.saving || !canRename ||
        panel.feedback?.kind === 'conflict' || panel.feedback?.kind === 'revision-limit' ||
        panel.feedback?.kind === 'save-failed') return;

    const { dataset } = panel;
    const name = draft.trim();
    const fail = (feedback: Feedback) => setPanel({ kind: 'ready', dataset, feedback });
    const nameError = validateName(name);
    if (nameError) {
      fail({ kind: 'validation', message: 'Review the dataset name and try again.', nameError });
      return;
    }

    const request = new AbortController();
    operation.current = request;
    setPanel({ kind: 'ready', dataset, saving: true });
    try {
      const result = await source.rename({ expected_revision: dataset.revision, name }, request.signal);
      if (request.signal.aborted) return;
      if (result.kind === 'offline') {
        setPanel({ kind: 'offline', previous: dataset });
      } else if (result.kind === 'ok') {
        setDraft(result.value.name);
        setLastSeenAt(new Date());
        setPanel({ kind: 'ready', dataset: result.value, feedback: { kind: 'saved' } });
      } else if (denied(result.problem)) {
        setDraft('');
        setPanel({ kind: 'forbidden' });
      } else if (result.problem.status === 422) {
        fail({
          kind: 'validation',
          message: 'The dataset change could not be validated.',
          nameError: result.problem.errors?.find(({ field }) => field === 'name')?.message,
        });
      } else if (result.problem.status === 409) {
        fail({ kind: result.problem.code === 'REVISION_LIMIT' ? 'revision-limit' : 'conflict' });
      } else {
        fail({ kind: 'save-failed' });
      }
    } catch {
      if (!request.signal.aborted) fail({ kind: 'save-failed' });
    }
  }

  const nameError = feedback?.kind === 'validation' ? feedback.nameError : undefined;
  const locked = feedback?.kind === 'conflict' || feedback?.kind === 'revision-limit';

  return (
    <section className="cq-panel" aria-labelledby={`${id}-title`}>
      <header className="cq-panel-header">
        <h2 id={`${id}-title`}>Dataset settings</h2>
        {panel.kind === 'ready' && <span className="cq-tag">Revision {panel.dataset.revision}</span>}
      </header>

      {panel.kind === 'loading' && <p role="status" className="cq-notice">Loading dataset settings…</p>}
      {panel.kind === 'empty' && (
        <div className="cq-notice"><h3>No dataset selected</h3>
          <p>Choose a dataset to inspect its settings and publication status.</p>
          <button className="cq-secondary" onClick={onReturn}>Back to datasets</button>
        </div>
      )}
      {panel.kind === 'forbidden' && (
        <div className="cq-notice cq-danger" role="alert" tabIndex={-1} ref={notice}>
          <h3>Dataset unavailable</h3>
          <p>You may lack access, or the dataset may be unavailable.</p>
          <button className="cq-secondary" onClick={onReturn}>Back to datasets</button>
        </div>
      )}
      {panel.kind === 'read-failed' && (
        <div className="cq-notice cq-danger" role="alert" tabIndex={-1} ref={notice}>
          <h3>Could not load dataset settings</h3>
          <button className="cq-secondary" onClick={() => void load()}>Retry loading</button>
        </div>
      )}
      {panel.kind === 'offline' && (
        <div className="cq-notice cq-warning" role="alert" tabIndex={-1} ref={notice}>
          <h3>Connection unavailable</h3>
          <p>Reconnect and refresh before making changes.</p>
          {panel.previous && (
            <>
              <p>Last known revision {panel.previous.revision}.
                {lastSeenAt && <> Checked <time dateTime={lastSeenAt.toISOString()}>{lastSeenAt.toLocaleString()}</time>.</>}
              </p>
              <p>Your draft is held for review.</p>
            </>
          )}
          <button className="cq-secondary" onClick={() => void load(panel.previous, true)}>Reconnect and refresh</button>
        </div>
      )}

      {panel.kind === 'ready' && (
        <>
          <dl className="cq-metadata">
            <div><dt>Currency</dt><dd>{panel.dataset.currency}</dd></div>
            <div><dt>Source timezone</dt><dd>{panel.dataset.timezone_name ?? 'Unknown'}</dd></div>
            <div><dt>Publication</dt><dd>{panel.dataset.current_version_id ? 'Published' : 'Unpublished'}</dd></div>
          </dl>
          {canRename ? (
            <form noValidate onSubmit={submit} aria-busy={panel.saving || undefined}>
              {refreshed && (
                <p role="status" className="cq-notice">Current revision loaded. Review your draft before saving.</p>
              )}
              {feedback?.kind === 'conflict' && (
                <div className="cq-notice cq-warning" role="alert" tabIndex={-1} ref={notice}>
                  <h3>Dataset revision changed</h3>
                  <p>Refresh to see the latest saved name and revision. Your draft will be kept for review.</p>
                  <button type="button" className="cq-secondary" onClick={() => void load(panel.dataset, true)}>
                    Refresh current revision
                  </button>
                </div>
              )}
              {feedback?.kind === 'validation' && (
                <div className="cq-notice cq-danger" role="alert" tabIndex={-1} ref={notice}>
                  <h3>Check your changes</h3><p>{feedback.message}</p>
                  {nameError && (
                    <button type="button" className="cq-text-button" onClick={() => nameField.current?.focus()}>
                      Dataset name: {nameError}
                    </button>
                  )}
                </div>
              )}
              {(feedback?.kind === 'revision-limit' || feedback?.kind === 'save-failed') && (
                <div className="cq-notice cq-danger" role="alert" tabIndex={-1} ref={notice}>
                  {feedback.kind === 'revision-limit'
                    ? 'This dataset has reached its revision limit.'
                    : 'Could not confirm the change. Refresh the current revision before trying again.'}
                  {feedback.kind === 'save-failed' && (
                    <button type="button" className="cq-secondary" onClick={() => void load(panel.dataset, true)}>
                      Refresh current revision
                    </button>
                  )}
                </div>
              )}
              <label htmlFor={`${id}-name`}>Dataset name</label>
              <input
                id={`${id}-name`} ref={nameField} value={draft} required
                readOnly={panel.saving || locked || feedback?.kind === 'save-failed'}
                aria-invalid={Boolean(nameError) || undefined}
                aria-describedby={`${id}-saved${nameError ? ` ${id}-error` : ''}`}
                onChange={(event) => {
                  setDraft(event.target.value);
                  if (feedback?.kind === 'validation' || feedback?.kind === 'saved') {
                    setPanel({ kind: 'ready', dataset: panel.dataset });
                  }
                }}
              />
              {nameError && <p className="cq-field-error" id={`${id}-error`}>{nameError}</p>}
              <p className="cq-help" id={`${id}-saved`}>Saved name: {panel.dataset.name}</p>
              <button type="submit" disabled={panel.saving || locked || feedback?.kind === 'save-failed'}>
                Save name
              </button>
            </form>
          ) : <p>Dataset name: {panel.dataset.name}. You have read-only access.</p>}
          {panel.saving && <p className="cq-notice" role="status">Saving dataset name…</p>}
          {feedback?.kind === 'saved' && <p className="cq-notice cq-success" role="status">Dataset name saved.</p>}
        </>
      )}
    </section>
  );
}
