# Latest local verification

## C01 on 2026-12-05 IST

All 15 PostgreSQL 17.12 integration tests passed. The separate empty-database replay verified 26 application tables and 21 forced-RLS tables. [C01 verification](../reports/verification/c01.md)

## C09 component verification

Recorded 2026-12-04T20:20:06+00:00 for C09.
Task acceptance status complete.

| Check | Exit code |
|---|---:|
| frontend-test | 0 |
| frontend-build | 0 |

## C03 native ingestion candidate

The browser exercised the actual upload, mapping, and worker flow with PostgreSQL 17.12 and the restricted application role. It verified a 20-row preview, two immutable revisions, the source and artifact checksums, and exact decimal reconciliation for 180,000 synthetic rows. The fixture sum was 89,999.7500000000. After browser reload the interrupted build remained visible, and a second worker attempt completed the Parquet candidate. The published-version pointer remained unset. The foundation and offline suites also passed. Reproduce with `python -m scripts.project test`, `python -m unittest discover -s backend/tests -v`, and `python -m scripts.project smoke`.
