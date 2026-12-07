"""Build and verify a private canonical artifact before publishing its metadata."""

import json
import os
import shutil
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from hashlib import file_digest, sha256

from .csv_source import SourceError
from .import_files import private_path

PIPELINE_VERSION = "c03-canonical-v1"
METRIC_VERSION = "retail-v1"
COLUMNS = {
    "upload_id": "UUID", "sheet_name": "VARCHAR", "source_row_number": "BIGINT",
    "invoice_id": "VARCHAR", "product_id": "VARCHAR", "event_local": "TIMESTAMP",
    "event_utc_offset_minutes": "SMALLINT",
    "quantity": "DECIMAL(18,4)", "unit_price": "DECIMAL(18,6)", "signed_amount": "DECIMAL(38,10)",
    "customer_id": "VARCHAR", "country": "VARCHAR", "description": "VARCHAR",
    "external_line_id": "VARCHAR", "transaction_type": "VARCHAR", "currency": "VARCHAR",
    "bucket": "VARCHAR", "rule_codes": "VARCHAR[]",
}
PARQUET = "canonical.parquet"
MANIFEST = "manifest.json"


def json_value(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported artifact value type: {type(value).__name__}")


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=json_value, ensure_ascii=True)


def digest_file(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def staged_artifact(stage, result, metadata, checkpoint):
    import duckdb

    stage.mkdir(parents=True)
    source = stage / "canonical.jsonl"
    count = len(result.rows)
    checkpoint("writing_parquet", 0, count)
    with source.open("w", encoding="utf-8", newline="\n") as stream:
        for index, row in enumerate(result.rows, 1):
            record = {field: getattr(row, field) for field in COLUMNS if field != "event_utc_offset_minutes"}
            event = row.event_local
            offset = event.utcoffset() if event is not None else None
            record["event_local"] = event.replace(tzinfo=None) if event is not None else None
            record["event_utc_offset_minutes"] = int(offset.total_seconds() // 60) if offset is not None else None
            stream.write(json.dumps(record, default=json_value, ensure_ascii=True) + "\n")
            if index % 10_000 == 0:
                checkpoint("writing_parquet", index, count)
    schema = ", ".join(f"{column}: '{data_type}'" for column, data_type in COLUMNS.items())
    parquet = stage / PARQUET
    with duckdb.connect(":memory:", config={
        "memory_limit": "512MiB", "threads": "2", "temp_directory": (stage / "spill").as_posix(),
    }) as conn:
        conn.execute("SET enable_progress_bar = false")
        conn.execute(f"""
            COPY (SELECT * FROM read_json($1, format='newline_delimited', columns={{{schema}}}))
            TO $2 (FORMAT PARQUET, COMPRESSION ZSTD)
        """, [source.as_posix(), parquet.as_posix()])
        stored = conn.execute("""
            SELECT count(*), count(DISTINCT (upload_id, sheet_name, source_row_number)),
                count(*) FILTER (WHERE bucket = 'sale'), count(*) FILTER (WHERE bucket = 'return'),
                count(*) FILTER (WHERE bucket = 'excluded'), count(*) FILTER (WHERE bucket = 'unparseable'),
                coalesce(sum(signed_amount), 0),
                coalesce(sum(signed_amount) FILTER (WHERE bucket = 'sale'), 0),
                coalesce(sum(signed_amount) FILTER (WHERE bucket = 'return'), 0),
                coalesce(sum(signed_amount) FILTER (WHERE bucket = 'excluded'), 0),
                count(*) FILTER (WHERE (signed_amount IS NULL) <> (bucket = 'unparseable'))
            FROM read_parquet(?)
        """, [parquet.as_posix()]).fetchone()
    reconciliation = result.reconciliation
    if stored != (count, count, reconciliation.sale_rows, reconciliation.return_rows,
                  reconciliation.excluded_rows, reconciliation.unparseable_rows, reconciliation.raw_signed_amount,
                  reconciliation.accepted_sales_amount, reconciliation.accepted_returns_amount,
                  reconciliation.excluded_parseable_amount, 0):
        raise SourceError("parquet_reconciliation_failed")
    source.unlink()
    if (stage / "spill").is_dir():
        shutil.rmtree(stage / "spill")
    with parquet.open("r+b") as stream:
        os.fsync(stream.fileno())
    manifest = {
        **metadata, "currency": result.currency, "timezone_name": result.timezone_name,
        "timezone_basis": result.timezone_basis, "schema": COLUMNS, "source_sha256": result.source_sha256,
        "reconciliation": asdict(reconciliation), "findings": [asdict(finding) for finding in result.findings],
        "blocking_rule_codes": result.blocking_rule_codes,
        "files": {PARQUET: {"sha256": digest_file(parquet), "size_bytes": parquet.stat().st_size, "rows": count}},
    }
    manifest = json.loads(canonical_json(manifest))
    with (stage / MANIFEST).open("xb") as stream:
        stream.write(canonical_json(manifest).encode("ascii") + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    return manifest, digest_file(stage / MANIFEST)


def recover_artifact(final, expected):
    """Reuse a checksum-verified directory left by a failed metadata commit."""
    try:
        raw = (final / MANIFEST).read_bytes()
        manifest = json.loads(raw)
        entry = manifest["files"][PARQUET]
        actual = {key: value for key, value in manifest.items() if key != "files"}
        if (actual != {key: value for key, value in expected.items() if key != "files"}
                or entry["rows"] != expected["files"][PARQUET]["rows"]
                or (final / PARQUET).stat().st_size != entry["size_bytes"]
                or digest_file(final / PARQUET) != entry["sha256"]):
            raise SourceError("artifact_integrity_failed")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SourceError("artifact_integrity_failed") from exc
    return manifest, sha256(raw).hexdigest()


def verify_version_artifact(storage, version):
    """Check immutable metadata against the exact bytes authorized for this version."""
    key = f"commerce/{version['tenant_id']}/versions/{version['id']}"
    if version["artifact_key"] != key:
        raise SourceError("artifact_integrity_failed")
    try:
        directory = private_path(storage, key)
        manifest_path = private_path(directory, MANIFEST)
        raw = manifest_path.read_bytes()
        if sha256(raw).hexdigest() != version["manifest_sha256"]:
            raise SourceError("artifact_integrity_failed")
        manifest = json.loads(raw)
        if manifest != version["manifest"] or manifest["version_id"] != str(version["id"]):
            raise SourceError("artifact_integrity_failed")
        parquet = private_path(directory, PARQUET)
        entry = manifest["files"][PARQUET]
        if parquet.stat().st_size != entry["size_bytes"] or digest_file(parquet) != entry["sha256"]:
            raise SourceError("artifact_integrity_failed")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SourceError("artifact_integrity_failed") from exc
    return manifest
