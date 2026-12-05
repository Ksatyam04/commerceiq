# CommerceIQ

Commerce data ingestion, versioned quality review, and reproducible analytics.

## Status

The C01 FastAPI foundation uses PostgreSQL 17 for accounts, cookie sessions, tenant memberships and dataset metadata. Tenant routes verify active membership and role permissions before binding the tenant to the database transaction. Startup and readiness check forced row-level security and the runtime grants for registration, sessions, CSRF, tenant and membership changes, audit, idempotency and dataset metadata. The runtime role is denied direct publication-pointer writes. The native integration suite verified CSRF, owner/editor/viewer permissions, foreign-ID denial and runtime-role RLS. Its ordered migration replay created 26 application tables in a disposable schema.

C01 is verified on PostgreSQL 17.12. All 15 native integration tests passed, including the migration replay in a separate empty database with both restricted project roles. The [local runbook](docs/runbooks/local.md) documents how to reproduce the checks.

C02 implements offline CSV and XLSX ingestion with explicit column mappings, source-byte hashes, row lineage, and exact decimal quality reconciliation. C03 adds streaming uploads, background profiling, immutable mapping revisions, and a canonical Parquet review candidate. The native browser check reconciled a 180,000-row synthetic CSV after restarting the worker during Parquet creation. Publication and query-backed analytics have separate acceptance gates.

C09 adds reusable dataset settings and net sales components. Its local fixture page exercises loading, empty results, validation, conflict recovery, disconnection and access denial. The net sales chart has a keyboard-accessible sortable table with exact signed values. The fixture page uses synthetic, in-memory responses and is excluded from the production component bundle. Live API and analytics integration remain pending for the frontend.

The reference implementation is AI-assisted. Evaluation results are added after their checks run.

Run the offline checks from the repository root with Python 3.12. They generate original synthetic fixtures and require neither a database nor additional packages.

```powershell
python -m unittest discover -s backend/tests -v
```

## Project documentation

- [Architecture](docs/architecture.md)
- [Local API startup and checks](docs/runbooks/local.md)
- [C01 verification](reports/verification/c01.md)
- [C09 local frontend checks](docs/runbooks/local.md#c09-frontend-component-checks)
- [C09 verification](reports/verification/c09.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest test results](docs/test-results.md)
