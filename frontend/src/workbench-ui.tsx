import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { errorText, get } from './workbench-api';

export const unitText = (units: string) => units.includes('.') ? units.replace(/\.?0+$/, '') : units;

export function useForm() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const retry = useRef<{ payload: string; key: string } | null>(null);
  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError(undefined);
    try { await operation(); retry.current = null; }
    catch (cause) { setError(cause); }
    finally { setBusy(false); }
  };
  const key = (payload: unknown) => {
    const encoded = JSON.stringify(payload);
    if (retry.current?.payload !== encoded) retry.current = { payload: encoded, key: crypto.randomUUID() };
    return retry.current.key;
  };
  return { busy, error, run, key, clearError: () => setError(undefined) };
}

export function useRead<T>(path: string | null, load: (path: string, signal: AbortSignal) => Promise<T> = get<T>) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: unknown }>();
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    if (!path) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    try {
      const data = await load(path, controller.signal);
      if (!controller.signal.aborted) {
        setResult({ path, data });
        return data;
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        setResult(previous => ({ path, error, data: previous?.path === path ? previous.data : undefined }));
      }
    }
  }, [path, load]);
  useEffect(() => {
    void refresh();
    return () => request.current?.abort();
  }, [refresh]);
  return { ...(result?.path === path ? result : undefined), refresh };
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="work-panel"><h2>{title}</h2>{children}</section>;
}

export function PageActions({ cursor, next, select }: { cursor?: string; next?: string | null; select: (value?: string) => void }) {
  if (!cursor && !next) return null;
  return <div className="actions">
    {cursor && <button className="secondary" onClick={() => select()}>First page</button>}
    {next && <button className="secondary" onClick={() => select(next)}>Next page</button>}
  </div>;
}

export function Notice({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return <div className="notice" role="alert">{typeof error === 'string' ? error : errorText(error)}
    {retry && <button className="secondary" onClick={retry}>Try again</button>}</div>;
}
