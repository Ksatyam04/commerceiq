# CommerceIQ

Commerce data ingestion, versioned quality review, and reproducible analytics.

## Status

The C01 FastAPI foundation uses PostgreSQL 17 for accounts, cookie sessions, tenant memberships and dataset metadata. Tenant routes verify active membership and role permissions before binding the tenant to the database transaction. Startup and readiness check forced row-level security and runtime grants. The native integration suite verified CSRF, owner/editor/viewer permissions, foreign-ID denial and runtime-role RLS. Its ordered migration replay created 26 application tables in a disposable schema.

C01 is verified on PostgreSQL 17.12. All 15 native integration tests passed, including the migration replay in a separate empty database with both restricted project roles. The [local runbook](docs/runbooks/local.md) documents how to reproduce the checks.

C02 and C03 implement CSV and XLSX ingestion with streaming upload, background profiling, immutable column mappings, source-byte hashes, row lineage, and exact decimal reconciliation. A worker builds private Parquet and verifies its totals with DuckDB.

C04 adds live comparison and quality review for immutable versions. Editors and owners can acknowledge row-affecting warnings with a reason. Owners can publish a verified candidate or roll back using publication history. PostgreSQL commits the pointer, revision, history, audit, tenant event and idempotency receipt together. Build or publication failures preserve the last good pointer. Reproduce the PostgreSQL and browser checks using the [C04 runbook](docs/runbooks/local.md#c04-quality-review-and-publication).

C05 adds sales exploration for the current or an earlier publication. Eight KPI cards, daily sales, product and country breakdowns, customer cohorts and source-row drill-through share the selected version and filters. DuckDB reads private, verified Parquet. PostgreSQL authorizes access and resolves the published version. Cohorts keep their original membership, and retention is undefined for incomplete observation windows. See the [C05 runbook](docs/runbooks/local.md#c05-versioned-sales-and-cohorts) and [SQL catalog](reports/sql/query-catalog.md).

C06 adds decision scenarios and tasks to the dataset overview. Owners and editors can save assumptions, observations and limitations against the selected published snapshot, assign tasks to active workspace members and record outcomes. Viewers can read saved decisions and return to the pinned overview. PostgreSQL stores each record with its revision and rejects stale edits. If a selected member is deactivated, the picker refreshes and keeps the task draft available for correction. Apply migration 004 to enable the workflow. [C06 runbook](docs/runbooks/local.md#c06-decision-scenarios-and-tasks)

C07 adds API-backed forecasting on immutable published snapshots. The worker compares seven-day seasonal naive and trailing mean at three development cutoffs. It reports short and unknown-day histories as ineligible. An owner reviews and freezes the development selection before reserving one locked historical evaluation. Analytics and source-row inspections record the dates the selected snapshot could expose, so older snapshots can be explored before evaluating later observations. Actuals and predictions are saved in a private, checksum-verified artifact. Apply migration 005 for the forecasting API and worker. [C07 runbook](docs/runbooks/local.md#c07-baseline-forecasting)

C08 adds a **Forecasts** screen that pins the published version and selected run in the URL. Owners and editors can queue a development backtest or an exploratory seven-day forward projection of daily positive sold units. Workspace members can follow worker status and inspect eligibility reasons, historical errors and paginated predictions. The report keeps the last known job status visible and retries automatically after a temporary connection or server error. Owners and editors can save a percentage adjustment against the stored projection and assign a follow-up task from the scenario. The comparison is a planning assumption. Its forecast errors come from the historical development windows. [C08 runbook](docs/runbooks/local.md#c08-forecast-workbench-and-scenario-comparison)

C09 adds reusable dataset settings and net sales components. Its local fixture page exercises loading, empty results, validation, conflict recovery, disconnection and access denial. The net sales chart has a keyboard-accessible sortable table with exact signed values. These component fixtures use synthetic, in-memory responses and are excluded from the production bundle.

The reference implementation is AI-assisted. Evaluation results are added after their checks run.

Run the offline checks from the repository root with Python 3.12. They generate original synthetic fixtures and require neither a database nor additional packages.

```powershell
python -m unittest discover -s backend/tests -v
```

## Project documentation

- [Architecture](docs/architecture.md)
- [Local API startup and checks](docs/runbooks/local.md)
- [C01 verification](reports/verification/c01.md)
- [C05 verification](reports/verification/c05.md)
- [C06 verification](reports/verification/c06.md)
- [C07 verification](reports/verification/c07.md)
- [C08 verification](reports/verification/c08.md)
- [C09 local frontend checks](docs/runbooks/local.md#c09-frontend-component-checks)
- [C09 verification](reports/verification/c09.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest test results](docs/test-results.md)
