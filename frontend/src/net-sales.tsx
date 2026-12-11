import { useId, useState } from 'react';
import type { Analytics, DecimalString } from './contracts';

type Row = { date: string; value: DecimalString | null };
type Sort = { column: 'date' | 'value'; direction: 'ascending' | 'descending' };
const chartLabel = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 2 });

function compareDecimals(left: string, right: string) {
  const places = Math.max(left.split('.')[1]?.length ?? 0, right.split('.')[1]?.length ?? 0);
  function scaled(value: string) {
    const [whole, fraction = ''] = value.split('.');
    return BigInt(whole + fraction.padEnd(places, '0'));
  }
  const a = scaled(left);
  const b = scaled(right);
  return a < b ? -1 : a > b ? 1 : 0;
}

function sortRows(rows: Row[], sort: Sort) {
  const direction = sort.direction === 'ascending' ? 1 : -1;
  return rows.toSorted((a, b) => {
    if (sort.column === 'date') return direction * a.date.localeCompare(b.date);
    if (a.value === null) return b.value === null ? 0 : 1;
    if (b.value === null) return -1;
    return direction * compareDecimals(a.value, b.value) || a.date.localeCompare(b.date);
  });
}

// The caller passes day-grouped analytics for a single version and filter set.
export function NetSales({ analytics }: { analytics: Analytics }) {
  const id = useId();
  const [showTable, setShowTable] = useState(false);
  const [sort, setSort] = useState<Sort>({ column: 'date', direction: 'ascending' });
  const { currency, filters, qualifying_rows } = analytics;
  const rows = analytics.buckets.map(({ key, metrics }) => ({
    date: key,
    value: metrics.find((metric) => metric.name === 'net_sales' && metric.unit === 'currency')?.value ?? null,
  })).toSorted((a, b) => a.date.localeCompare(b.date));
  const amounts = rows.flatMap(({ value }) => value === null ? [] : [value]);
  // Only visual bar widths use floating point. Labels and sorting retain exact strings.
  const scale = amounts.reduce((max, value) => Math.max(max, Math.abs(Number(value))), 0) || 1;
  const negative = amounts.filter((value) => compareDecimals(value, '0') < 0).length;
  const hasChart = qualifying_rows > 0 && rows.length > 0;

  function sortBy(column: Sort['column']) {
    setSort({
      column,
      direction: sort.column === column && sort.direction === 'ascending' ? 'descending' : 'ascending',
    });
  }

  return (
    <section className="cq-panel" aria-labelledby={`${id}-title`}>
      <header className="cq-panel-header">
        <h2 id={`${id}-title`}>Net observed sales</h2>
        {hasChart && (
          <button className="cq-secondary" aria-expanded={showTable} aria-controls={`${id}-table`}
            onClick={() => setShowTable(!showTable)}>
            {showTable ? 'Hide data table' : 'Show data table'}
          </button>
        )}
      </header>
      <p className="cq-help">Accepted sales plus signed returns, by source-local date ({currency}).</p>
      <p className="cq-range">
        {filters.date_from || filters.date_to ? <>
          {filters.date_from ? <time>{filters.date_from}</time> : 'First available date'} to{' '}
          {filters.date_to ? <time>{filters.date_to}</time> : 'last available date'}
        </> : 'All source dates'} · {qualifying_rows} qualifying rows
        {filters.product_id !== null && <> · Product {filters.product_id}</>}
        {filters.country !== null && <> · Country {filters.country}</>}
      </p>
      {!hasChart && (
        <p role="status" className="cq-notice">
          {qualifying_rows === 0 ? 'No qualifying rows for these filters.' : 'No daily breakdown is available.'}
        </p>
      )}
      {hasChart && (
        <>
          <figure className="cq-chart">
            <figcaption>
              {rows.length} daily buckets · {negative} below zero
              {rows.length > amounts.length && <> · {rows.length - amounts.length} with undefined values</>}
            </figcaption>
            <div className="cq-bars" aria-hidden="true">
              {rows.map(({ date, value }) => {
                const amount = value === null ? 0 : Number(value);
                const width = Math.abs(amount) / scale * 100;
                return (
                  <div className="cq-bar-row" key={date}>
                    <span>{date}</span>
                    <span className="cq-track">
                      <span>{amount < 0 && <i className="cq-negative" style={{ width: `${width}%` }} />}</span>
                      <span>{amount > 0 && <i style={{ width: `${width}%` }} />}</span>
                    </span>
                    <span title={value ?? undefined}>{value === null ? 'Not defined' : chartLabel.format(value)}</span>
                  </div>
                );
              })}
            </div>
          </figure>
          <div id={`${id}-table`} hidden={!showTable}>
            <table>
              <caption>Daily net observed sales ({currency})</caption>
              <thead>
                <tr>
                  <th scope="col" aria-sort={sort.column === 'date' ? sort.direction : undefined}>
                    <button className="cq-text-button" onClick={() => sortBy('date')}>Source-local date</button>
                  </th>
                  <th scope="col" aria-sort={sort.column === 'value' ? sort.direction : undefined}>
                    <button className="cq-text-button" onClick={() => sortBy('value')}>Net observed sales ({currency})</button>
                  </th>
                </tr>
              </thead>
              <tbody>
                {sortRows(rows, sort).map(({ date, value }) => (
                  <tr key={date}><th scope="row">{date}</th><td>{value ?? 'Not defined'}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {analytics.warnings.map((warning, index) => <p className="cq-notice cq-warning" key={index}>{warning}</p>)}
      <dl className="cq-metadata cq-provenance">
        <div><dt>Data version</dt><dd>{analytics.version_id}</dd></div>
        <div><dt>Metric definition</dt><dd>{analytics.metric_version}</dd></div>
        <div><dt>Computed at (UTC)</dt><dd><time>{analytics.computed_at}</time></dd></div>
      </dl>
    </section>
  );
}
