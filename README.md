# CommerceIQ

Commerce data ingestion, versioned quality review, and reproducible analytics.

## Status

The C01 FastAPI foundation uses PostgreSQL 17 for accounts, cookie sessions, tenant memberships and dataset metadata. Tenant routes verify active membership and role permissions before binding the tenant to the database transaction. Startup and readiness check runtime privileges, including the permission to write audit events, and verify forced row-level security and tenant isolation policies on tenant business tables. The native integration suite verified CSRF, owner/editor/viewer permissions, foreign-ID denial and runtime-role RLS. Its ordered migration replay created 26 application tables in a disposable schema.

C01 remains at a checkpoint. The existing PostgreSQL service needs a separately provisioned empty CommerceIQ test database before the database replay gate can run. The [local runbook](docs/runbooks/local.md) shows how to run both checks.

C02 implements offline CSV and XLSX ingestion with explicit column mappings, source-byte hashes, row lineage, and exact decimal quality reconciliation. The database-backed upload, worker, Parquet build, and publication workflows are pending.

The reference implementation is AI-assisted. Evaluation results are added after their checks run.

Run the offline checks from the repository root with Python 3.12. They generate original synthetic fixtures and require neither a database nor additional packages.

```powershell
python -m unittest discover -s backend/tests -v
```

## Project documentation

- [Architecture](docs/architecture.md)
- [Local API startup and checks](docs/runbooks/local.md)
- [C01 verification](reports/verification/c01.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest test results](docs/test-results.md)
