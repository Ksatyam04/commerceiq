# CommerceIQ

Commerce data ingestion, versioned quality review, and reproducible analytics.

## Status

The C01 FastAPI foundation uses PostgreSQL 17 for accounts, cookie sessions, tenant memberships and dataset metadata. Tenant routes verify active membership and role permissions before binding the tenant to the database transaction. Startup and readiness check forced row-level security and the runtime grants for registration, sessions, CSRF, tenant and membership changes, audit, idempotency and dataset metadata. The runtime role is denied direct publication-pointer writes. The native integration suite verified CSRF, owner/editor/viewer permissions, foreign-ID denial and runtime-role RLS. Its ordered migration replay created 26 application tables in a disposable schema.

C01 remains at a checkpoint. The full integration command fails the replay check until a database administrator provisions a separate empty CommerceIQ test database on the existing service. The [local runbook](docs/runbooks/local.md) shows how to run the full command and the independent authorization checks.

C02 implements offline CSV and XLSX ingestion with explicit column mappings, source-byte hashes, row lineage, and exact decimal quality reconciliation. The database-backed upload, worker, Parquet build, and publication workflows are pending.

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
