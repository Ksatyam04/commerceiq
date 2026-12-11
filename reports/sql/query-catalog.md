# C05 analytical SQL catalog

The C05 checks use DuckDB 1.5.4 over worker-built immutable Parquet and PostgreSQL 17.12 for tenant membership, version metadata, coverage and publication. FastAPI resolves a ready version using the tenant and version IDs, then verifies the manifest and Parquet hashes before querying. The request accepts filter values and one enumerated group expression. The SQL templates and parameter bindings live in [analytics.py](../../backend/app/analytics.py) and [analytics_routes.py](../../backend/app/analytics_routes.py).

## Input grain and binds

An immutable snapshot consists of normalized source lines keyed by `(upload_id, sheet_name, source_row_number)`. `sheet_name` is empty for CSV. Invoice, customer and product IDs are source strings. A repeated invoice-product pair can have several legitimate source lines. Ingest retains duplicate-content lines with a finding and classifies every row into exactly one quality bucket. A missing customer or country stays null. Amounts use `DECIMAL(38,10)` from quantity `DECIMAL(18,4)` and unit price `DECIMAL(18,6)`. An unparseable amount is null.

All four read paths bind the verified file path as `$1`, inclusive source-local date bounds as `$2` and `$3`, exact product ID as `$4` and exact country as `$5`. A null bind omits that filter. Applying a date bound removes rows whose date is null. An exact country filter excludes unknown countries. [Shared predicates](../../backend/app/sql/analytics_filter.sql)

| Query | Result grain | Aggregation, join and null semantics |
| --- | --- | --- |
| [KPIs and breakdowns](../../backend/app/sql/kpis.sql) | One row for the selection, or one row per day, product or country | `chosen` has one row per group. The null-safe join retains the unknown country group without multiplying rows. `amounts` sums signed decimals and counts distinct qualifying invoices. `purchaser_orders` aggregates first by group and identified customer, then `purchasers` counts customers and repeat customers once. The final joins are one-to-one at group grain. `GROUPING SETS` distinguishes product aggregates from country aggregates. `MAX` reports the highest sales amount even when multiple dimension values tie. Null country contributes to the sales denominator and is excluded from the top-known-country numerator. |
| [Reconciliation](../../backend/app/sql/kpis.sql) | One total across all source rows that match the filters | Conditional counts and sums use the persisted quality buckets. SQL `SUM` ignores null amounts and yields zero for an empty sum after `COALESCE`. Unparseable rows still count. The service checks the difference and partition counts and, for the unfiltered snapshot, checks the amounts and counts against the verified build manifest. The manifest's worker SQL also verifies distinct physical row identities. [Worker readback](../../backend/app/parquet_artifact.py) |
| [Cohorts](../../backend/app/sql/cohorts.sql) | One row per acquisition month and month offset | `MIN(...) OVER (PARTITION BY customer_id)` has no window ordering, so the full customer partition determines first observed acquisition. Distinct customer-month membership fixes cohort size before activity filters. The activity join matches a unique grid cell and counts distinct customers. The calendar creates daily rows from 31 offsets per distinct activity month, clipped to the month and date filter. A left join to distinct parsed source dates keeps one row per calendar day. The final left joins preserve grid cells with zero activity or zero calendar days. |
| [Source rows](../../backend/app/sql/source_rows.sql) | One row per matching normalized source line | The bucket, quality rule and paid-line flag are bound. Paid lines require an accepted sale with a positive unit price. Keyset paging compares the complete lineage tuple in ascending order and fetches a look-ahead row. The signed cursor binds the tuple to the tenant, version, filters, row selectors and session. No grouping collapses invoice or product repeats. |

KPI totals cover all matching rows. Grouped responses bind a separate limit and return accepted groups in sorted key order with unknown keys last. Paid orders can appear in multiple groups, so adding group order counts can exceed the distinct overall total. Currency and quantity sums remain exact decimal strings. The service rounds quotients to ten fractional places with half-even rounding. Zero denominators return null and a reason. Missing identity is measured on paid lines, so the numerator and denominator stay defined even when invoice-level identity is ambiguous.

Acquisition bounds select whole months. Cohorts retain the latest 36 acquisition months and at most 36 offsets per cohort. A date is observed only within the declared complete interval and outside its explicit unknown dates. Under `unknown` policy a parsed source date must exist in any quality bucket. Under `observed_zero`, the declaration covers missing source dates within that interval. Return-only, excluded and unparseable-amount rows with parsed dates can support calendar coverage. They contribute zero qualifying customer activity. The API gives active counts for partially observed windows and leaves the rate undefined. Activity in later months describes observed repeat purchasing.

## Hand-calculated fixture

The [synthetic retail fixture rows](../../backend/integration/c05_retail.json) generate a CSV with 12 data rows in USD. The generated CSV SHA-256 is `acef4a11222f9c1cbe9eeef9414822ce095ea655be6ba1ce41a0ee57a0e31861`. The fixture is uploaded, mapped, built, reviewed and published by the [native API tests](../../backend/integration/test_c05.py). The browser smoke also publishes these bytes as its replacement snapshot.

| KPI | Independently derived expected result |
| --- | --- |
| Positive sales | `20 + 5 + 3 + 12 + 20 + 14 + 9 + 0 + 10 = 93 USD`. |
| Signed returns | The return at CSV row 9 is `−10 USD`. |
| Net observed sales | `93 − 10 = 83 USD`. |
| Sold units | `2 + 1 + 1 + 1 + 1 + 2 + 1 + 1 + 1 = 11`. |
| Paid orders | Six distinct invoices `T1`, `T2`, `T3`, `T4`, `T5` and `T7`. Three paid lines share `T1`. `T6` has zero price. |
| Average paid-order value | `93 / 6 = 15.50 USD`. |
| Identified repeat-customer share | A and B each buy twice across separate invoices. C buys once. `2 / 3 = 0.6666666667`. One of eight paid lines lacks customer identity. |
| Sales concentration | Product P has `64 / 93 = 0.6881720430`. The top known country US has `62 / 93 = 0.6666666667`. Unknown country contributes `9 USD` to total sales. |

**Reconciliation and drill-through.** Raw parseable amount `87 = 93 − 10 + 4`. Row count `12 = 9 sales + 1 return + 1 parseable exclusion + 1 unparseable amount`. The February 1–28, P, US filter selects accepted row 6 (`20 USD`) and return row 9 (`−10 USD`). Two one-item pages preserve both positions, yielding the filtered net `10 USD`. Excluded row 11 contributes `4 USD` to raw input, so the filtered reconciliation shows three rows and `14 USD` raw.

**Cohort denominators.** A and B belong to January and C belongs to February. For January at offset 1, A is the only active member, giving `1 / 2 = 50%`. February P/US retains January's denominator of two, and February's cohort remains one with `0 / 1` matching activity since C bought Q. March still shows B's activity, with `30 / 31` days observed because March 11 is unknown. January's offset-2 retention is therefore null. In the stricter `unknown` policy case, February 14–16 has a zero-price line, an excluded line and a dated line with an unparseable quantity. All three days are observed with zero P activity. Extending the range through February 17 yields `3 / 4` observed days and undefined retention.

**Interpretation.** For February P/US, the accepted `20 USD` sale and `−10 USD` return explain the net total, while the separate `4 USD` exclusion is a contradictory cancellation flag worth investigating in the mapping. Source-local dates and the supplied coverage declaration limit what can be inferred. The return remains an independent line without a verified match to an original invoice.

## C07 daily forecast target

[Daily target SQL](../../backend/app/sql/forecast_daily.sql) groups accepted sale lines by exact product ID and source-local date in DuckDB. Its bounded input includes the immutable Parquet path, inclusive dates, product IDs and optional country. It sums canonical quantity before returns, including zero-priced sales. Source-date presence comes from all dated rows independently of target filters. A covered date with only returns can therefore contribute zero units. A genuinely missing date remains unknown under the strict calendar. PostgreSQL records the tested version, calendar, scopes, job and results. See [the C07 fixture and verification](../verification/c07.md).
