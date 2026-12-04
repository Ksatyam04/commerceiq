// Dataset and Problem follow the implemented C01 HTTP models. Analytics follows API.yaml.
export interface Dataset {
  id: string;
  name: string;
  currency: string;
  timezone_basis: 'declared' | 'unknown';
  timezone_name: string | null;
  current_version_id: string | null;
  revision: number;
  archived: boolean;
  created_at: string;
}

export interface DatasetRename {
  expected_revision: number;
  name: string;
}

export interface Problem {
  type: string;
  title: string;
  status: number;
  detail: string;
  code: string;
  trace_id: string;
  errors?: { field: string; message: string }[];
}

export type Result<T> =
  | { kind: 'ok'; value: T }
  | { kind: 'problem'; problem: Problem }
  | { kind: 'offline' };

// The caller owns authorization and HTTP. A null read denotes an empty selection
// or collection and is distinct from a 404 for a requested resource.
export interface DatasetSource {
  read(signal: AbortSignal): Promise<Result<Dataset | null>>;
  rename(input: DatasetRename, signal: AbortSignal): Promise<Result<Dataset>>;
}

export type DecimalString = `${number}`;

interface Metric {
  name: 'positive_sales' | 'signed_returns' | 'net_sales' | 'sold_units' |
    'paid_orders' | 'average_paid_order_value' | 'repeat_customer_share' |
    'top_product_share' | 'top_country_share';
  value: DecimalString | null;
  unit: 'currency' | 'units' | 'orders' | 'ratio';
  denominator: DecimalString | null;
  undefined_reason: string | null;
}

export interface Analytics {
  version_id: string;
  currency: string;
  metric_version: string;
  filters: { date_from: string; date_to: string; product_id: string | null; country: string | null };
  metrics: Metric[];
  buckets: { key: string; metrics: Metric[] }[];
  qualifying_rows: number;
  warnings: string[];
  computed_at: string;
}
