# commerceiq decisions

Record a decision when it changes an important trade-off. Use date, context, alternatives, choice, reason, consequences and evidence. Prefer a short ADR under docs/adr for durable architecture decisions. Do not fabricate historical decisions or rewrite failures as planned successes.

Initial intended choices are in SPEC.md and shared/CONVENTIONS.md. Exact versions become decisions only after compatibility is verified.

## ADR C02 — offline readers and shared mapping rules

Accepted 2026-12-01. The checkpoint CSV reader hard-coded UTF-8 and comma-separated data from the first record. The API allows three encodings, four delimiters and a physical header row from 1 to 100. The CSV reader now accepts those options and retains its original defaults and physical row identity.

Use the Python standard library for this offline gate. A full spreadsheet library would add an installation dependency and broader workbook behavior. Read only the workbook parts needed for selected tabular data, with package and XML validation before interpreting cell values. Keep retail mapping and decimal reconciliation independent of both source formats. This limits the XLSX reader to the tabular features documented in [architecture](docs/architecture.md). C03 owns streaming upload and worker integration.

The C02 verification command and observed results are recorded in [test results](docs/test-results.md).

## ADR C01 — readiness checks the runtime authorization boundary

Accepted 2026-12-01. The checkpoint's readiness query returned HTTP 200 under the migration owner because forced row-level security still applied to that role. The shared contract requires the API to run under a restricted role separate from table ownership. Startup and readiness now use the same check for role privileges, table ownership and active RLS. The regression case uses the configured owner and runtime logins against the same PostgreSQL 17 schema. This behavior requires no change to the baseline DDL or grants.

## ADR C01 — verify schema replay and empty-database replay independently

Accepted 2026-12-01. The original integration suite could replay the baseline in a disposable schema inside the populated development database. The C01 acceptance contract requires a separate empty database. Keep the existing authorization fixture and add an explicit empty-database replay using the existing roles and native client. The replay validates the database name and emptiness before creating its verification schema in the migration transaction. This keeps the development baseline and role privileges intact. The PostgreSQL catalog confirmed that the configured roles cannot create the required database, so provisioning remains a prerequisite for the separate replay.

## ADR C01 — align generated identity and error schemas with the shared API

Accepted 2026-12-02. The generated schemas omitted shared response constraints, including the closed Problem object and its UUID trace ID. Declare the constraints in the runtime OpenAPI schema and explicitly project the two public identity fields before serialization. The contract test reproduced the missing Problem constraint and passed after the fix. This updates the HTTP boundary without a database migration.

## ADR C01 — check forced RLS across tenant business tables

Accepted 2026-12-02. Startup and readiness checked active RLS only on datasets, even though the shared and domain DDL require forced RLS across tenant business tables. The readiness endpoint returned HTTP 200 with RLS disabled on a shared audit table and with forced RLS removed from a domain version table. Inspect tables with a `tenant_id` column in the application schema for active and forced RLS. Keep the membership gateway available to verify identities before tenant binding. The change queries the PostgreSQL catalog and requires no database migration. [C01 verification](reports/verification/c01.md) records the regression results.

## ADR C01 — verify the tenant policy at startup and readiness

Accepted 2026-12-02. Active and forced RLS flags remained set when the tenant policy was removed, its write predicate was broadened, or a new permissive read policy widened access. Startup and readiness now inspect the PostgreSQL 17 policy catalog for the shared tenant predicate on reads and writes. Applicable permissive policies combine with OR, so the runtime role must have exactly one such policy. Restrictive policies can still narrow access. The check compares the PostgreSQL 17 catalog expressions to the predicates installed by the shared and domain baseline. The baseline and grants are unchanged. [C01 verification](reports/verification/c01.md) records the HTTP results from the disposable fixture.

## ADR C01 — require the runtime role to lack schema CREATE

Accepted 2026-12-02. Readiness returned HTTP 200 after the fixture granted the runtime role `CREATE` on the application schema. That grant lets the role own new objects in the schema and conflicts with the separation of migration and runtime privileges. Use PostgreSQL's effective schema privilege check in the existing startup and readiness query. The configured development roles already satisfy the check, so no migration is required. [C01 verification](reports/verification/c01.md) records the before-and-after result.

## ADR C01 — require the audit write grant at readiness

Accepted 2026-12-02. The C01 grant migration gives the runtime role `INSERT` on `audit_events` because tenant creation, membership changes and dataset writes record their audit events in the same transaction. Readiness returned HTTP 200 after the disposable fixture revoked that grant, even though tenant creation rolled back. Check the effective table grant during startup and readiness. The development role already holds the grant from migration 001. [C01 verification](reports/verification/c01.md) records the regression and recovery.

## ADR C01 — verify dataset write grants at readiness

Accepted 2026-12-02. Readiness returned HTTP 200 after the fixture removed grants required to create datasets and increment revisions. It also reported healthy after the role gained direct update permission on the publication pointer. Verify the effective column privileges required by migration 001 and deny direct pointer inserts and updates while the C01 API serves dataset metadata. The existing development grants satisfy this check. [C01 verification](reports/verification/c01.md) records the regression and restoration.

## ADR C01 — require identity writes and explicit migration evidence

Accepted 2026-12-03. The readiness endpoint reported healthy while removing either of two runtime column grants caused a required identity mutation to fail. Check the effective `UPDATE` grants for session revocation and preauth CSRF consumption at startup and readiness. Migration 001 already grants both columns.

The full native test command previously exited successfully when no separate empty test database was configured. Require the database test to fail explicitly in that case so a successful command provides evidence for both C01 gates. Authorization remains independently runnable against synthetic tenants in a disposable schema. [C01 verification](reports/verification/c01.md) records the observed results.

## ADR C01 — require registration and tenant operation grants at readiness

The pending registration regression reproduced a mismatch. Removing `INSERT` on `users` caused registration to return HTTP 500 while readiness still returned HTTP 200. Check the effective C01 API table and column grants at startup and readiness, including user and session inserts, using the permissions already defined by migration 001. The registration test revokes each insert in turn and retries the same email after restoring the grant to verify that a failed session insert leaves no partial account. [C01 verification](reports/verification/c01.md) records the results.

## ADR C04 — promote a reviewed version during its first publication

C03 leaves a finalized, immutable candidate in `review`. The draft publication API assumed the first target was already `ready` but provided no separate transition for candidates with zero warnings or for the final acknowledgment. C04 uses the owner publication command for the transition. Acknowledgments record the reviewer's reason. The remaining review counts determine eligibility, including for a candidate with zero warnings.

The API verifies the manifest, Parquet digest and exact reconciliation before taking the dataset lock. It locks the dataset and version, checks the revision and quality gates, and commits the ready transition, history, pointer, audit, tenant event and idempotency receipt in one PostgreSQL transaction. The Parquet and manifest already exist in private storage. A rollback applies the same verification to an earlier ready version and adds a history event. Files that fail verification make the version unavailable until the original bytes are restored or an owner publishes a verified version.

The coverage finding counts missing dates using `affected_days`. Row-level quality findings report `affected_rows`. The coverage count follows the declared missing-day policy and includes explicit unknown days.

## ADR C05 — derive cohort activity and calendar coverage at different grains

The overview checkpoint used accepted sales and returns to identify observed dates. This conflicted with import review, which counts every parsed source date, including dates represented by excluded or unparseable amounts. Reuse that coverage meaning in the cohort query. Its numerator still requires identified positive-priced sale activity and its denominator still comes from the full version. Under unknown-day policy, a covered date containing only excluded rows can establish observation with zero qualifying activity. An explicitly unknown date remains incomplete.

The checkpoint's lateral calendar series lost the entire February window in DuckDB 1.5.4 when a clipped month with zero days shared its start date with a valid month. Generate up to 31 candidate dates per distinct activity month and keep the dates within that month's clipped window. The cohort grid preserves out-of-scope cells with a zero-day window and undefined retention. This is a read-path change using the existing artifact and coverage contract.

## ADR C06 — preserve snapshot links and validate decision writes

The baseline task constraint uses `btrim`, which counts internal whitespace toward the five-character minimum in the task API contract. Migration 004 adds a database check that counts nonblank characters and a membership trigger that serializes each explicit assignment with membership updates. It runs after the baseline checksum check. A change that omits the assignee preserves an existing assignment after membership deactivation.

The baseline scenario column stores `numeric(8,3)`. The API now documents the three-decimal input step and rejects finer adjustments to avoid silently rounding a saved assumption. A scenario edit preserves its version and experiment references. The experiment link grants cover metadata for validating the relationship and adjustment eligibility.

## ADR C07 — conservatively fence dates and pin the development selection

The evaluation contract calls for verified business-source aliases across revisions. C03 records physical hashes and mapping and row lineage without assigning a verified business-source identity. C07 uses these hashes to pin inputs and reserves tenant-private product-date groups together with a workspace-wide date fence. The date fence spans product renames, scopes and datasets. Existing outcome access during C07 is recorded as an append-only date range. This can classify unrelated data in the same tenant and dates as exposed. The service rejects the final submission in that case and supports explicitly exploratory scoring. Reports qualify final results as locked historical evaluations with unverified source aliases and external access.

The product contract fixes a seven-day horizon for baseline evaluation. The API contract also describes projections and future methods. C07 implements the baseline backtest subset, C08 owns forward projection and its interface, and learned and recommendation work is scheduled separately. The server validates a proposed holdout against a completed development artifact rather than accepting a supplied hash as evidence. Migration 005 grants forecast access under existing tenant RLS and makes terminal results and forecast inputs immutable.

The checkpoint recorded open-ended outcome reads with unbounded dates. That allowed an older snapshot to disqualify later observations it could never expose. The API now derives inspection bounds from the verified Parquet rows matching the filters and the declared coverage intersecting the request. Declared coverage may expose zero-sales days, and visible rows can extend beyond coverage. The inspection commits under the workspace date lock before the response. Existing append-only inspection records retain their original bounds.

## ADR C08 — project beyond the declared observation calendar

The scenario API required a ready forward forecast for percentage adjustments, while the C07 worker accepted historical backtests only. Add the contracted exploratory forecast mode and keep the same product eligibility, seven-day baselines and development scoring. Anchor forecast training at the final complete day. Apply the development winner to the latest observed week, record exposure for that week before dispatch and attach no actual labels or score to the future horizon. The C07 backtest keeps its existing reservation and evaluation behavior. The known compatible C07 source fingerprint allows previously frozen inputs to resume with the same historical scoring implementation.

Use the existing experiment, scenario and task relations and checksum-verified artifact to implement `getScenarioProjection`. Store the user-entered percentage with the scenario revision and calculate decimal baseline, adjusted and difference values on read. The existing schema and grants cover the new read path.
