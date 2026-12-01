# CommerceIQ release evidence

All boxes start unchecked. Store each result with command/test name, timestamp, code revision, fixture/hash, observed outcome and limitations in `reports/verification/`. “Implemented” and “verified” are distinct states.

## Complete analytical MVP — C00–C10

- [ ] A clean documented Windows startup starts PostgreSQL-backed API, frontend and worker on the assigned ports; health/readiness reflects unavailable dependencies.
- [ ] Owner/editor/viewer actions match the contract. Session, preauth CSRF, mutation CSRF, inactive membership and foreign resource IDs are tested.
- [ ] Two previously unseen CSVs with different headers and values complete upload, profiling, mapping, preview, build, quality review and publication. One XLSX traverses the same path.
- [ ] Changing a mapping creates a revision; the old snapshot and its report remain reproducible. Reimporting identical physical bytes is detected, and invoice-plus-product is never used as a line key.
- [ ] Row-count conservation, disjoint quality buckets and exact decimal reconciliation pass. Missing customers remain in sales totals. Cancellation contradictions, invalid amounts and unknown timezone are visible.
- [ ] At least twelve meaningful quality checks have fixtures: required fields, numeric parsing, overflow, date parsing, currency consistency, sign/cancellation agreement, zero quantity, missing identity, duplicate content, stable line identity where present, coverage gaps and aggregate reconciliation.
- [ ] Failed/cancelled builds preserve the last publication. Concurrent/stale publication returns conflict; idempotent repetition does not add a second publication. Rollback adds history and changes the pointer safely.
- [ ] Termination before/after artifact finalization and before/after metadata commit has a recoverable outcome. A stale lease cannot complete or publish a new result. No partial artifact is reported ready.
- [ ] Eight defined KPIs, date/product/country filters, cohorts and source-row drill-through agree with independent fixture totals. All responses identify their version, units, definitions and denominators.
- [ ] Baseline forecasting runs on an eligible 56-day-or-longer fixture, with three development origins and one locked final horizon. Ineligible data shows reasons. WAPE zero-denominator and future-feature perturbation tests pass.
- [ ] Reimporting/reformatting a consumed source, changing mapping/version IDs or overlapping target dates cannot create fresh-final evidence. The exposure service rejects prior development/inspection/final groups; an explicitly exploratory report remains available. A genuinely fresh frozen bundle runs all predeclared baselines once, while concurrent reservations and job retries preserve one claim per group. External-exposure declarations and unresolved identities are visible.
- [ ] A scenario persists an assumption, snapshot, optional experiment and revision. Assigned tasks persist through refresh; done requires a recorded outcome and respects membership.
- [ ] Live jobs use real stage/count events, authorized SSE reconnect/resync and current-state GET. Browser refresh does not lose job identity. Failed jobs expose safe codes and usable retry behavior.
- [ ] CSV/XLSX limits, unsafe paths, formula cells, export injection and foreign artifact downloads are tested with bounded fixtures. Browser output escapes untrusted content.
- [ ] OpenAPI validation, real PostgreSQL migrations, backend tests, frontend tests/build and browser vertical-flow tests run successfully. No success stubs or mocked-only persistence qualify.
- [ ] Performance report records actual machine, dataset/hash, timings and memory; it contains no invented target achievement. A demonstration shows first upload, second publication, forecast and task completion.

## Advanced release — C11–C13

- [ ] Append/correction identity rules survive duplicate batch, overlapping file, late record and conflicting external-ID cases.
- [ ] A learned forecast is compared fairly with both baselines and may lose. All preprocessing and selection remain inside development windows.
- [ ] Recommendation popularity and co-purchase methods share a temporal split and catalog; Recall@K, Hit@K, support and coverage are distinguished.
- [ ] At least one cleaning/identity sensitivity study and one measured SQL optimization preserve the metric definitions and input snapshot.
- [ ] Consumed final tests are declared; later exploratory changes are not sold as independent confirmation.

## Owner mastery — separate from release completion

- [ ] Independently write and defend the exercises in LEARNING.md.
- [ ] Reproduce one ingestion reconciliation, one forecast evaluation and one tenant-boundary failure test.
- [ ] Explain a real wrong result, its root cause and correction without reading generated prose.
- [ ] Change one meaningful query/validation rule, predict its effects, then verify them.

An agent may mark reference-product checks verified from actual evidence. Only the owner can attest to independent mastery. No checked box adds professional employment tenure or proves business impact.

## SQL/database role evidence

Apply shared/SQL_ENGINEERING_EVIDENCE.md to the existing gates: C05 retains actual analytical queries and hand-checked results; C10 records engine-specific DuckDB and PostgreSQL plans and measurements. The later C13 optimization remains a separate advanced gate. No evidence is passed until recorded from the running product; no new flagship or task ID is introduced.
