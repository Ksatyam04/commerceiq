# commerceiq decisions

Record a decision when it changes an important trade-off. Use date, context, alternatives, choice, reason, consequences and evidence. Prefer a short ADR under docs/adr for durable architecture decisions. Do not fabricate historical decisions or rewrite failures as planned successes.

Initial intended choices are in SPEC.md and shared/CONVENTIONS.md. Exact versions become decisions only after compatibility is verified.

## ADR C02 — offline readers and shared mapping rules

Accepted 2026-12-01. The checkpoint CSV reader hard-coded UTF-8 and comma-separated data from the first record. The API allows three encodings, four delimiters and a physical header row from 1 to 100. The CSV reader now accepts those options and retains its original defaults and physical row identity.

Use the Python standard library for this offline gate. A full spreadsheet library would add an installation dependency and broader workbook behavior. Read only the workbook parts needed for selected tabular data, with package and XML validation before interpreting cell values. Keep retail mapping and decimal reconciliation independent of both source formats. This limits the XLSX reader to the tabular features documented in [architecture](docs/architecture.md). C03 owns streaming upload and worker integration.

The C02 verification command and observed results are recorded in [test results](docs/test-results.md).
