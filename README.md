# CommerceIQ

Commerce data ingestion, versioned quality review, and reproducible analytics.

## Status

The C01 FastAPI foundation uses PostgreSQL 17 for accounts, cookie sessions, tenant memberships and dataset metadata. Tenant routes verify active membership and role permissions before binding the tenant to the database transaction. Startup and readiness check forced row-level security and runtime grants. The native integration suite verified CSRF, owner/editor/viewer permissions, foreign-ID denial and runtime-role RLS. Its ordered migration replay created 26 application tables in a disposable schema.

C01 is verified on PostgreSQL 17.12. All 15 native integration tests passed, including the migration replay in a separate empty database with both restricted project roles. The [local runbook](docs/runbooks/local.md) documents how to reproduce the checks.

C02 and C03 implement CSV and XLSX ingestion with streaming upload, background profiling, immutable column mappings, source-byte hashes, row lineage, and exact decimal reconciliation. A worker builds private Parquet and verifies its totals with DuckDB.

C04 adds live comparison and quality review for immutable versions. Editors and owners can acknowledge row-affecting warnings with a reason. Owners can publish a verified candidate or roll back using publication history. PostgreSQL commits the pointer, revision, history, audit, tenant event and idempotency receipt together. Build or publication failures preserve the last good pointer. Reproduce the PostgreSQL and browser checks using the [C04 runbook](docs/runbooks/local.md#c04-quality-review-and-publication).

C05 adds sales exploration for the current or an earlier publication. Eight KPI cards, daily sales, product and country breakdowns, customer cohorts and source-row drill-through share the selected version and filters. DuckDB reads private, verified Parquet. PostgreSQL authorizes access and resolves the published version. Cohorts keep their original membership, and retention is undefined for incomplete observation windows. See the [C05 runbook](docs/runbooks/local.md#c05-versioned-sales-and-cohorts) and [SQL catalog](reports/sql/query-catalog.md).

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
- [C09 local frontend checks](docs/runbooks/local.md#c09-frontend-component-checks)
- [C09 verification](reports/verification/c09.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest test results](docs/test-results.md)
