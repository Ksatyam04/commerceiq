import type { Analytics, Dataset, DatasetSource, Problem, Result } from '../src/contracts';

export const scenarios = {
  ready: 'Dataset and chart',
  loading: 'Loading dataset',
  empty: 'No dataset selected',
  'empty-chart': 'Empty analytics filters',
  validation: 'Server validation',
  conflict: 'Revision conflict',
  offline: 'Disconnected save',
  forbidden: 'Forbidden dataset',
  'missing': 'Missing dataset',
  'revoked': 'Access revoked on save',
  viewer: 'Read-only dataset',
} as const;

export type Scenario = keyof typeof scenarios;

const sample: Dataset = {
  id: 'c0900000-0000-4000-8000-000000000001',
  name: 'North Market inventory sales',
  currency: 'GBP',
  timezone_basis: 'declared',
  timezone_name: 'Europe/London',
  current_version_id: null,
  revision: 3,
  archived: false,
  created_at: '2026-11-11T08:00:00Z',
};

const dayValues = ['1240.5000000000', '510.2500000000', '-162.7500000000', '0.0000000000'] as const;

export const analytics: Analytics = {
  version_id: 'c0900000-0000-4000-8000-000000000002',
  currency: 'GBP',
  metric_version: 'fixture-v1',
  filters: { date_from: '2026-11-12', date_to: '2026-11-15', product_id: null, country: null },
  metrics: [{ name: 'net_sales', value: '1588.0000000000', unit: 'currency', denominator: null, undefined_reason: null }],
  buckets: dayValues.map((value, index) => ({
    key: `2026-11-${12 + index}`,
    metrics: [{ name: 'net_sales', value, unit: 'currency', denominator: null, undefined_reason: null }],
  })),
  qualifying_rows: 8,
  warnings: [],
  computed_at: '2026-11-16T09:30:00Z',
};

function problem(status: number, code: string, errors?: Problem['errors']): Result<never> {
  return {
    kind: 'problem',
    problem: {
      status, code, errors, type: `urn:commerceiq:problem:${code.toLowerCase()}`,
      title: 'Synthetic request failure', detail: 'Synthetic response detail.',
      trace_id: 'c0900000-0000-4000-8000-000000000003',
    },
  };
}

export function createSource(scenario: Scenario): DatasetSource {
  let dataset = { ...sample };
  let firstAttempt = true;

  return {
    async read(signal) {
      if (scenario === 'loading' && !signal.aborted) {
        await new Promise<void>((resolve) => signal.addEventListener('abort', () => resolve(), { once: true }));
      }
      if (scenario === 'empty') return { kind: 'ok', value: null };
      if (scenario === 'forbidden') return problem(403, 'FORBIDDEN');
      if (scenario === 'missing') return problem(404, 'NOT_FOUND');
      return { kind: 'ok', value: dataset };
    },
    async rename(input) {
      if (scenario === 'revoked') return problem(403, 'FORBIDDEN');
      if (scenario === 'validation' && firstAttempt) {
        firstAttempt = false;
        return problem(422, 'VALIDATION_ERROR', [{ field: 'name', message: 'The dataset name could not be accepted.' }]);
      }
      if (scenario === 'offline' && firstAttempt) {
        firstAttempt = false;
        return { kind: 'offline' };
      }
      if (scenario === 'conflict' && firstAttempt) {
        firstAttempt = false;
        dataset = { ...dataset, name: 'North Market November sales', revision: dataset.revision + 1 };
      }
      if (input.expected_revision !== dataset.revision) return problem(409, 'REVISION_CONFLICT');
      if (input.name !== dataset.name) {
        dataset = { ...dataset, name: input.name, revision: dataset.revision + 1 };
      }
      return { kind: 'ok', value: dataset };
    },
  };
}
