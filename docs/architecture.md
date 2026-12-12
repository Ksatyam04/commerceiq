# CommerceIQ architecture

## Implemented PostgreSQL foundation

The FastAPI service owns registration, login, logout, CSRF issuance, current identity, tenant creation, membership management, and dataset metadata. Cookies contain opaque session tokens. PostgreSQL stores Argon2id password hashes and token digests. Mutations check the exact origin and CSRF token. Anonymous CSRF grants are short-lived and single-use. Login rotates the session and logout revokes it.

API startup and readiness check the runtime role's required table and column privileges from migration 001. Registration requires inserts into both `users` and `auth_sessions` in one transaction. If session creation fails, the user insert rolls back. The anonymous CSRF token is consumed separately and a retry needs a fresh token. Session rotation and logout require updates to `auth_sessions.revoked_at`. Single-use anonymous CSRF tokens require updates to `preauth_csrf.consumed_at`.

A tenant transaction verifies active membership before binding the tenant for RLS. Owners manage memberships, owners and editors create and edit dataset metadata, and viewers can read. Foreign tenant resources return 404. Membership changes serialize per tenant to preserve the last active owner. Dataset edits compare the expected revision. Dataset creation and membership changes serialize identical idempotency scopes with a transaction-scoped advisory lock. Each stores its receipt with the mutation and audit event in one transaction. The receipt expires after one day.

Tenant creation also writes its audit event in the same transaction as the tenant and owner membership. Startup and readiness require `INSERT` on `audit_events`. A failed audit insert rolls back the tenant and membership together.

Startup and readiness verify the runtime role's effective column grants for creating, renaming and archiving datasets, including the revision update. The foundation API requires the role to lack direct insert and update privileges on the publication pointer.

`shared/core.sql` creates identity and operational tables. `schema.sql` adds CommerceIQ metadata tables with tenant-qualified foreign keys. `migrations/001_c01_runtime.sql` grants the C01 API's database permissions to the separate runtime role. API startup and readiness require PostgreSQL 17, a restricted runtime role without `CREATE` on the application schema, and active, forced RLS on tables with a `tenant_id` column in that schema. They verify that the runtime role has a single applicable permissive policy and that it binds both reads and writes to the transaction's tenant. Restrictive policies can narrow access further. Membership lookup runs through the identity gateway before tenant binding, so `memberships` is exempt from the RLS check. The [C01 verification report](../reports/verification/c01.md) records the test cases and observed permissions.

Membership has one row per `(tenant_id, user_id)`. It keeps roles with the tenant membership and account details with the user. A dataset is one row keyed by its UUID and has a unique `(tenant_id, id)` pair for references from other tenant tables. Its required creator references the tenant's membership pair. Its nullable publication pointer references a version by tenant, dataset and version ID, so the relationship requires both tenant and dataset ownership. PostgreSQL stores this transactional metadata. DuckDB queries each immutable Parquet snapshot at source-row grain.

```mermaid
erDiagram
    tenants ||--o{ memberships : scopes
    users ||--o{ memberships : has
    tenants ||--o{ commerce_datasets : owns
    memberships ||--o{ commerce_datasets : creates
    commerce_datasets ||--o{ commerce_versions : contains
    commerce_versions |o--o| commerce_datasets : current_version
```

## Implemented offline path

`ingest_upload` in `backend/app/ingestion.py` accepts original bytes, a display filename, an upload ID, the dataset currency and timezone label, and explicit sheet mappings. It returns the SHA-256 of the original bytes, canonical rows, per-rule counts and amounts, and reconciliation. It performs no filesystem writes or network requests.

| Area | Behavior |
| --- | --- |
| CSV | Supports the API's three encodings, four delimiters, and physical header rows 1–100. Multiline records use their starting physical line as source identity. |
| XLSX | Reads explicitly selected worksheets in standard Transitional OOXML packages. Supports inline and shared strings, invariant native numbers, ISO date cells and common calendar-date styles with either Excel date system. Rows retain worksheet names and physical row numbers. Formatting-only rows and worksheet gaps do not create data rows. Store zero-padded IDs as text to preserve the padding. |
| Upload safety | Uses the display filename only to select the format. Rejects path-like filenames, unsafe package member and relationship paths, symbolic links, malformed ZIP/parsed XML, encryption, macros, and external relationships. ZIP entries are never extracted. DTDs are rejected in parsed XML. XLSX formulas in headers or mapped data cells raise explicit errors. Unmapped formulas are ignored and their cached values are never used. CSV values starting with `=` after leading whitespace are refused in mapped fields. |
| Default bounds | 100 MiB of upload bytes, 3 million data rows across the selected sheets, and 32,768 characters per cell. XLSX allows at most 2,048 ZIP entries, 128 MiB per expanded entry and 512 MiB in total. The offline readers buffer bytes and rows in memory. Runtime memory and throughput require worker verification. |
| Mapping and currency | Canonical identifiers are text. Text numbers follow the declared separators and date text follows the declared date format. Dataset currency applies when no currency column is mapped. A missing, invalid, or mismatched value in a mapped currency column is flagged as a blocker. |
| Local dates | The parser keeps the source clock and any explicit ISO offset. It records a supplied timezone name as the dataset's declared basis. With no declaration the basis is unknown. Source rows alone provide no assertion of calendar coverage. |

The fact grain is one source row keyed by `(upload_id, sheet_name, source_row_number)`. CSV uses an empty sheet name. Missing customer identity leaves a valid row eligible for sales and returns. Every repeated normalized mapped line after the first receives `duplicate_content` and stays in its quality bucket. Duplicate sale and return amounts are also reported separately for sensitivity analysis. Conflicting external line IDs quarantine their parseable rows and produce a blocking finding.

Quantity and price use `DECIMAL(18,4)` and `DECIMAL(18,6)`. The parser rejects overflow and excess nonzero fractional digits. Signed amounts use ten fractional digits throughout calculation. When adapting a Decimal to an API field, serialize it with `format(amount, "f")`.

Non-merchandise and declared adjustments are excluded before sign classification. Unrecognized transaction types, contradictory cancellation signs, zero quantity, negative prices and invalid dates have explicit findings. Every row belongs to exactly one of the sale, return, excluded, and unparseable buckets. The signed raw total equals the sum of sales, signed returns, and parseable exclusions. Rows whose amount could not be parsed remain in the row counts with no assigned amount.

## Frontend components

The React/TypeScript dataset settings panel takes a typed data source. Its read result distinguishes an empty selection from an HTTP problem or disconnection. Its rename request uses the same `name` and `expected_revision` fields as the C01 metadata API. A stale revision or unconfirmed write requires a fresh read before explicit resubmission. Field errors preserve input and link to the field from a focused summary. A 401, 403, or 404 clears the dataset display and draft and offers generic list recovery.

A live caller will supply a tenant-scoped source and server-authorized capabilities. Keep the source stable for the selected resource and key the settings component by tenant and resource identity so a switch discards local state and aborts outstanding operations. Cookie, CSRF and role authorization belong to the future request adapter and the existing server. The planned analytics contract supplies day buckets to the net sales component. Chart geometry is approximate, while the table displays and sorts exact decimal strings. Empty selections and filters show their own states.

The Vite development fixture page injects original synthetic responses. The production build emits reusable components and CSS from `frontend/src/index.ts` and excludes the fixture entry point. No frontend persistence or live analytics are claimed by C09.

## Persisted ingestion and publication

```mermaid
flowchart LR
    node0["Upload"]
    node1["Parse"]
    node2["Quality review"]
    node3["Publish version"]
    node4["Analytics"]
    node0 --> node1 --> node2 --> node3 --> node4
```

FastAPI streams uploads to private storage and persists upload, mapping and job metadata in PostgreSQL. The worker compares DuckDB's Parquet readback with the canonical parser's row counts, unique lineage and exact signed amounts in each partition. It finalizes the manifest and Parquet directory on the same volume before committing the candidate and findings as a single metadata transaction.

The review screen shows the selected and current versions' exact decimal amounts, counts and coverage alongside the candidate's findings. Reviewable warnings require an editor or owner to submit an individual reason. New builds store up to three physical sheet and row references per finding. Currency conflicts and conflicting external line IDs block publication. Informational findings surface unknown timezone and count calendar coverage gaps in days.

An owner supplies a reason, expected dataset revision and idempotency key when publishing. The API checks recorded manifest and Parquet hashes and reconciliation ahead of the dataset row lock. A PostgreSQL transaction promotes the candidate to ready, advances the version pointer and revision, appends history, audit and a tenant event, and records the response. A stale request receives HTTP 409. Within the shared one-day receipt window, the same request returns its original success and a different request with that key receives HTTP 409. Publishing an earlier ready version adds a rollback event.

An unavailable artifact returns HTTP 503 on version detail and publication. A file finalization failure leaves the version unpublished. If the worker loses its database transaction after finalizing a directory, a replacement attempt can reuse verified files after lease recovery. A failed publication transaction leaves the previous pointer intact. These are filesystem and PostgreSQL operations with separate boundaries. The full backup/restore drill remains a release gate. See the [recovery instructions](runbooks/local.md#c04-quality-review-and-publication).

## Versioned sales and cohorts

The overview opens the current publication by default and pins its immutable ID in the URL. The same URL holds date, product and country filters, the selected analysis view and cohort controls. Selecting an earlier publication reads that snapshot without changing the dataset pointer.

The `analytics`, `cohorts` and `rows` routes each authorize active tenant membership, resolve a ready version in PostgreSQL and verify its private manifest and Parquet hashes. An in-memory DuckDB connection reads the verified Parquet path using parameterized SQL, with bounded query concurrency and result sizes. The API returns version and metric-definition IDs, currency, filters and query time. The reconciliation and row tables display exact decimal strings. KPI cards round for display.

The cohort query derives acquisition from all identified positive-priced sale lines in the version. The shared filters restrict subsequent activity against this fixed population. The calendar follows the version's declared coverage and records how many days are observed even when no rows qualify for a KPI. The [SQL catalog](../reports/sql/query-catalog.md) documents the query grains and hand-calculated fixture.

## Decision scenarios and tasks

PostgreSQL stores one scenario per saved decision and one task per follow-up action. Each scenario pins a ready version of the same dataset and may reference an experiment on that snapshot. The dataset, version and experiment references are fixed after creation. The workbench saves observation-based scenarios from the overview and numeric assumptions from a completed forward projection. A C07 backtest can be linked as evidence through the API. The projection endpoint checks the saved artifact digest, applies the scenario's stored decimal adjustment to each point and returns baseline, adjusted and difference units. Continuation cursors are bound to the viewer's session and scenario revision.

Tenant-qualified keys tie tasks to their scenarios and optional assignees to memberships in the same workspace. Migration 004 adds least-privilege column grants, a task pagination index, an assignment trigger and a completion constraint. The assignment trigger locks the active membership row through the assignment transaction. A later membership change can deactivate that member while retaining the historical assignment. An explicit reassignment requires an active member. Clearing an assignment is allowed. Completing a task requires at least five nonblank outcome characters.

Both create operations write audit events and one-day idempotency receipts with the new record. Updates lock the tenant-scoped row, compare `expected_revision`, and commit the change, incremented revision and audit together. The task and scenario lists use stable UUID cursors. A stale edit returns HTTP 409 and the workbench lets the user discard the stale draft and load the current revision.

The workbench links scenarios and overviews by version. When a write returns `ASSIGNEE_NOT_ACTIVE`, the task form refreshes the shared member collection, retains the draft and leaves the rejected selection visible as inactive until the user makes a new choice.

## Historical baseline forecasts

PostgreSQL stores authorized forecast requests, leases, immutable input identities, results, exposure and holdout metadata. The worker verifies the ready version's Parquet and reads daily sold units with the [forecast SQL](../backend/app/sql/forecast_daily.sql). Coverage is calculated independently from dated source rows and the version's declared policy. The last seven observations at each cutoff are the only baseline inputs. The worker never selects products from final-period sales or reads final units during development.

Development stores both methods and their errors alongside a reproducible selection bundle. The owner freeze references its verified checksum. Final dispatch locks and verifies the exposure groups, records the reservation, consumes the holdout and queues the job in one PostgreSQL transaction. The worker verifies that reservation before scoring. Pending reservations survive cancellation or errors. A retry uses the same final job and frozen config. Exposure serialization includes a workspace-level date guard and sorted group locks.

An analytics or source-row request reads the matching row date bounds from the same verified Parquet as the outcome. The API combines those bounds with the part of the declared observation calendar the request covers. It commits this inspection range in PostgreSQL under the workspace exposure lock before returning outcomes. The date fence applies across datasets within that workspace. Prior inspection records retain their original bounds.

The worker writes, flushes and closes the prediction JSON before making the private artifact visible with the committed completed job. If a lease attempt loses its metadata commit after the directory rename, an identical replay can reuse the file by digest. Reads authorize the tenant and verify the stored digest before returning points. Error series and both models' predictions stay available for review. See the [C07 verification](../reports/verification/c07.md).

The forecast workbench reuses the tenant job event stream and falls back to five-second job-status polling. An event or reconnect triggers an authorized read of the persisted job. After a connection or server error on the experiment request, the workbench keeps the last known job status visible and retries the report after five seconds. Access errors hide the report. Browser URLs pin both the published version and the experiment. An exploratory forward job scores the same baselines over the three development windows and uses the selected method on the seven observations ending on the last complete day. The job records historical data exposure through that cutoff before the worker can access amounts. Its artifact keeps scored development points for metric verification and serves seven future points per eligible product with null actuals. Scenario comparisons derive exact decimal results from those future points for the requested scenario revision. The owners' holdout review and one-time reservation remain available through the historical API.
