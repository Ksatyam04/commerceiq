export type Membership = { tenant_id: string; tenant_name: string; role: 'owner' | 'editor' | 'viewer'; active: boolean };
export type Identity = { user: { id: string; email: string }; memberships: Membership[] };
export type Dataset = { id: string; name: string; currency: string; timezone_name: string | null; archived: boolean;
  current_version_id: string | null; revision: number };
export type Sheet = { sheet_name: string; columns: { name: string; inferred_type: string; examples: (string | null)[] }[];
  sampled_rows: number; estimated_rows: number | null; delimiter: string };
export type Upload = { id: string; dataset_id: string; original_name: string; status: string; sha256: string;
  size_bytes: number; encoding: string; job_id: string | null; sheets: Sheet[]; warnings: string[] };
export type Mapping = { id: string; sheet_name: string; revision: number; field_map: Record<string, string> };
export type Fact = { source_row_number: number; invoice_id: string | null; product_id: string | null;
  event_local: string | null; quantity: string | null; unit_price: string | null; signed_amount: string | null;
  bucket: string; rule_codes: string[]; original: Record<string, string | null> };
export type Preview = { mapping_id: string; rows: Fact[]; warnings: string[] };
export type Version = { id: string; dataset_id: string; state: string; job_id: string; source_rows: number | null;
  accepted_rows: number | null; excluded_rows: number | null; unparseable_rows: number | null;
  reconciliation_difference: string | null; manifest_sha256: string | null; created_at: string };
export type VersionDetail = Version & { blocking_findings: number; pending_warnings: number; was_published: boolean;
  reconciliation: { sale_rows: number; return_rows: number; raw_signed_amount: string; accepted_sales_amount: string;
    accepted_returns_amount: string; excluded_parseable_amount: string } | null;
  coverage: { complete_from: string; complete_to: string; missing_day_policy: 'unknown' | 'observed_zero';
    unknown_dates: string[]; assertion: string } };
export type Finding = { id: string; severity: 'warning' | 'error' | 'info'; rule_code: string; message: string;
  affected_rows: number; affected_days: number | null; parseable_amount: string | null; acknowledged: boolean;
  review: { reason: string; reviewed_at: string } | null;
  examples: { sheet_name: string; source_row_number: number }[] };
export type Publication = { id: string; version_id: string; revision: number; reason: string; published_at: string };
export type Job = { id: string; status: string; stage: string; progress: number | null; processed_rows: number | null;
  total_rows: number | null; attempt_count: number; error_code: string | null; updated_at: string };
export type Accepted = { job_id: string; resource_id: string; replayed: boolean };
export type Page<T> = { items: T[]; next_cursor: string | null };

export async function patch<T>(path: string, body: unknown): Promise<T> {
  return read<T>(await fetch(path, { method: 'PATCH', headers: {
    'X-CSRF-Token': await csrf(), 'Content-Type': 'application/json',
  }, body: JSON.stringify(body) }));
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message); }
}

export function problem(status: number, data: { detail?: string; code?: string } | null) {
  const code = data?.code ?? 'REQUEST_FAILED';
  const message = {
    INVALID_FIELD_MAP: 'Check that each field uses a distinct source column.',
    UNKNOWN_MAPPED_COLUMN: 'A mapped column was missing. Check the header row, delimiter and column spelling.',
    INVALID_SEMANTIC_RULES: 'Review the cancellation, transaction and non-merchandise rules.',
    INVALID_PARSE_OPTIONS: 'The decimal and thousands separators must differ.',
    INVALID_CREDENTIALS: 'Check your email and password.',
  }[code];
  return new ApiError(status, code, message ?? data?.detail ?? 'The request could not be completed.');
}

export async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal });
  return read<T>(response);
}

async function read<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => null);
  if (!response.ok) throw problem(response.status, data);
  if (data === null) throw new Error('The server returned an empty response.');
  return data;
}

export async function csrf() {
  return (await get<{ csrf_token: string }>('/api/v1/auth/csrf')).csrf_token;
}

export async function post<T>(path: string, body?: unknown, key?: string): Promise<T> {
  const headers = new Headers({ 'X-CSRF-Token': await csrf() });
  if (key) headers.set('Idempotency-Key', key);
  if (body !== undefined) headers.set('Content-Type', 'application/json');
  return read<T>(await fetch(path, { method: 'POST', headers, body: body === undefined ? undefined : JSON.stringify(body) }));
}

export function errorText(error: unknown) {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.name === 'AbortError') return 'Upload cancelled.';
  return 'Connection interrupted. Check the local API and try again.';
}

export const api = (tenant: string) => `/api/v1/tenants/${tenant}`;
export const scope = (tenant: string) => `/t/${tenant}`;

export function forecastLink(tenant: string, dataset: string, version?: string, run?: string) {
  const params = new URLSearchParams();
  if (version) params.set('version', version);
  if (run) params.set('run', run);
  return `${scope(tenant)}/datasets/${dataset}/forecasts${params.size ? `?${params}` : ''}`;
}
