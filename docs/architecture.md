# CommerceIQ ingestion architecture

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

## Planned persisted path

```mermaid
flowchart LR
    node0["Upload"]
    node1["Parse"]
    node2["Quality review"]
    node3["Publish version"]
    node4["Analytics"]
    node0 --> node1 --> node2 --> node3 --> node4
```

The planned FastAPI upload streams bytes to private storage and persists metadata and jobs in PostgreSQL. The worker will build immutable Parquet facts for DuckDB. Publication, tenant membership, mapping revision persistence and review gates belong to the database-backed workflow. See the [product specification](../SPEC.md) and [roadmap](../ROADMAP.md).
