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

export interface Metric {
  name: 'positive_sales' | 'signed_returns' | 'net_sales' | 'sold_units' |
    'paid_orders' | 'average_paid_order_value' | 'repeat_customer_share' |
    'top_product_share' | 'top_country_share';
  value: DecimalString | null;
  unit: 'currency' | 'units' | 'orders' | 'ratio';
  denominator: DecimalString | null;
  undefined_reason: string | null;
}

export interface AnalyticsScope {
  version_id: string;
  currency: string;
  metric_version: string;
  filters: { date_from: string | null; date_to: string | null; product_id: string | null; country: string | null };
  computed_at: string;
}

export interface Analytics extends AnalyticsScope {
  metrics: Metric[];
  buckets: { key: string; metrics: Metric[] }[];
  qualifying_rows: number;
  warnings: string[];
}

export type BreakdownGroup = 'day' | 'product' | 'country';
export interface VersionAnalytics extends Omit<Analytics, 'buckets'> {
  metrics: DefinedMetric[];
  buckets: { key: string | null; metrics: DefinedMetric[] }[];
  group_by: BreakdownGroup | 'none';
  buckets_truncated: boolean;
  paid_lines: number;
  anonymous_paid_lines: number;
  missing_identity_share: DecimalString | null;
  reconciliation: {
    source_rows: number; sale_rows: number; return_rows: number; excluded_rows: number; unparseable_rows: number;
    raw_amount: DecimalString; sales: DecimalString; returns: DecimalString; excluded_amount: DecimalString;
    reconciliation_difference: DecimalString;
  };
}

export type DefinedMetric = Metric & { definition: string };

export interface Cohorts extends AnalyticsScope {
  definition: string;
  cohort_from: string;
  cohort_to: string;
  max_months: number;
  warnings: string[];
  rows: { cohort_month: string; month_index: number; cohort_size: number; active_customers: number;
    observed_days: number; window_days: number; retention: DecimalString | null }[];
}

export type RowBucket = 'accepted' | 'sale' | 'return' | 'excluded' | 'unparseable';
export interface RowPage extends AnalyticsScope {
  next_cursor: string | null;
  items: {
    upload_id: string; sheet_name: string; source_row_number: number;
    invoice_id: string | null; product_id: string | null; event_local: string | null;
    quantity: DecimalString | null; unit_price: DecimalString | null; signed_amount: DecimalString | null;
    country: string | null; customer_id: string | null; bucket: Exclude<RowBucket, 'accepted'>; rule_codes: string[];
  }[];
}
