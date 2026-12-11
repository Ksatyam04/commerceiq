import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { errorText, get } from './workbench-api';

export function useRead<T>(path: string | null) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: unknown }>();
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    if (!path) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    try {
      const data = await get<T>(path, controller.signal);
      if (!controller.signal.aborted) {
        setResult({ path, data });
        return data;
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        setResult(previous => ({ path, error, data: previous?.path === path ? previous.data : undefined }));
      }
    }
  }, [path]);
  useEffect(() => {
    void refresh();
    return () => request.current?.abort();
  }, [refresh]);
  return { ...(result?.path === path ? result : undefined), refresh };
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="work-panel"><h2>{title}</h2>{children}</section>;
}

export function Notice({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return <div className="notice" role="alert">{typeof error === 'string' ? error : errorText(error)}
    {retry && <button className="secondary" onClick={retry}>Try again</button>}</div>;
}
