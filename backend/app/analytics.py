"""Bounded DuckDB reads over the one manifest-verified Parquet snapshot."""

import base64
import binascii
import hmac
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from threading import BoundedSemaphore, Timer
from uuid import UUID

import duckdb

from .analytics_contract import Reconciliation
from .csv_source import SourceError
from .http_contract import Problem
from .import_files import private_path
from .parquet_artifact import PARQUET, canonical_json, verify_version_artifact

SQL_ROOT = Path(__file__).with_name("sql")
FILTERS = (SQL_ROOT / "analytics_filter.sql").read_text(encoding="utf-8")
KPI_SQL = (SQL_ROOT / "kpis.sql").read_text(encoding="utf-8")
COHORT_SQL = (SQL_ROOT / "cohorts.sql").read_text(encoding="utf-8").format(filters=FILTERS)
ROWS_SQL = (SQL_ROOT / "source_rows.sql").read_text(encoding="utf-8").format(filters=FILTERS)
GROUPS = {"day": "event_local::DATE::VARCHAR", "product": "product_id", "country": "country"}
QUERY_SLOTS = BoundedSemaphore(2)
COHORT_DEFINITION = (
    "First observed positive-priced purchase by identified customer in this version. "
    "Month 0 shows activity in the acquisition month. Later months show repeat purchase activity. "
    "The original cohort stays fixed. Activity uses the selected dates, product and country."
)
DEFINITIONS = {
    "positive_sales": "Signed amount of accepted sale lines, including zero-priced sales.",
    "signed_returns": "Signed amount of accepted return and cancellation lines.",
    "net_sales": "Positive sales plus signed returns.",
    "sold_units": "Quantity on accepted sale lines before returns.",
    "paid_orders": "Distinct invoices with at least one positive-priced accepted sale line.",
    "average_paid_order_value": "Positive-priced accepted sale amount divided by paid orders.",
    "repeat_customer_share": "Share of identified paid purchasers with at least two distinct paid invoices.",
    "top_product_share": "Largest product's accepted sale amount divided by positive sales.",
    "top_country_share": "Largest known country's accepted sale amount divided by all positive sales, including unknown country.",
}


def kpi_sql(group):
    grouped = group != "none"
    return KPI_SQL.format(
        filters=FILTERS,
        group_key=GROUPS[group] if grouped else "NULL::VARCHAR",
        group_selection=(
            "GROUP BY g HAVING count(*) FILTER (WHERE bucket IN ('sale', 'return')) > 0 "
            "ORDER BY g NULLS LAST LIMIT $6" if grouped else "GROUP BY g"
        ),
        amount_key="g" if grouped else "NULL::VARCHAR",
        amount_group="GROUP BY g" if grouped else "",
        result_order="a.g NULLS LAST",
    )


KPI_QUERIES = {key: kpi_sql(key) for key in ("none", *GROUPS)}


def cursor_key(token, scope, payload):
    return hmac.digest(token.encode(), canonical_json([scope, payload]).encode(), "sha256").hex()


def read_cursor(cursor, token, scope):
    if cursor is None:
        return [None] * 3
    try:
        decoded = base64.b64decode(cursor, altchars=b"-_", validate=True)
        keys, signature = json.loads(decoded)
        upload, sheet, line = keys
        if (not isinstance(upload, str) or not isinstance(sheet, str) or len(sheet) > 200
                or type(line) is not int or not 1 <= line <= 2**63 - 1
                or not isinstance(signature, str)
                or not hmac.compare_digest(cursor_key(token, scope, keys), signature)):
            raise ValueError
        return [UUID(upload), sheet, line]
    except (ValueError, TypeError, binascii.Error):
        raise Problem(422, "INVALID_ROW_CURSOR", "Start again from the first page for these filters.") from None


def next_cursor(row, token, scope):
    keys = [str(row["upload_id"]), row["sheet_name"], row["source_row_number"]]
    payload = canonical_json([keys, cursor_key(token, scope, keys)])
    return base64.urlsafe_b64encode(payload.encode()).decode()


@contextmanager
def snapshot(storage, version):
    if not QUERY_SLOTS.acquire(blocking=False):
        raise Problem(503, "ANALYTICS_BUSY", "Analytics is busy. Try again shortly.")
    try:
        manifest = verify_version_artifact(storage, version)
        path = private_path(storage, f"{version['artifact_key']}/{PARQUET}").as_posix()
        with duckdb.connect(":memory:", config={
            "threads": "2", "memory_limit": "512MiB", "max_temp_directory_size": "0B",
        }) as conn:
            # Permit the one verified file and disable all other external access.
            conn.execute("SET allowed_paths = $1", [[path]])
            conn.execute("SET enable_external_access = false")
            deadline = Timer(15, conn.interrupt)
            deadline.start()
            try:
                yield conn, path, manifest
            finally:
                deadline.cancel()
                deadline.join()
    except (duckdb.InterruptException, duckdb.OutOfMemoryException):
        raise Problem(503, "ANALYTICS_LIMIT", "The query reached its time or memory limit. Narrow the filters.") from None
    except (SourceError, OSError, duckdb.IOException):
        raise Problem(503, "ARTIFACT_UNAVAILABLE", "The version files are unavailable or failed integrity verification.") from None
    except duckdb.Error:
        raise Problem(503, "ANALYTICS_UNAVAILABLE", "The version query could not be completed.") from None
    finally:
        QUERY_SLOTS.release()


def execute(storage, version, filters, *queries):
    with snapshot(storage, version) as (conn, path, manifest):
        results = []
        for query, args in queries:
            result = conn.execute(query, [path, *filters.bindings(), *args])
            columns = [column[0] for column in result.description]
            results.append([dict(zip(columns, row)) for row in result.fetchall()])
        return manifest, results


def provenance(version, manifest, filters):
    return dict(version_id=version["id"], currency=manifest["currency"], metric_version=version["metric_version"],
                filters=filters, computed_at=datetime.now(UTC))


def decimal_text(value):
    return format(value, "f") if isinstance(value, Decimal) else str(value) if value is not None else None


def ratio(value, denominator):
    if value is None or not denominator:
        return None
    with localcontext() as context:
        context.prec = 60
        return (Decimal(value) / Decimal(denominator)).quantize(Decimal("0.0000000001"))


def metric(name, value, unit, denominator=None, reason=None):
    return dict(name=name, value=decimal_text(value), unit=unit,
                denominator=decimal_text(denominator), definition=DEFINITIONS[name],
                undefined_reason=reason if value is None else None)


def metrics(row):
    sales, returns, orders = (row[key] for key in ("sales", "returns", "paid_orders"))
    identified = row["identified"]
    with localcontext() as context:
        context.prec = 48
        net = sales + returns
    return [
        metric("positive_sales", sales, "currency"),
        metric("signed_returns", returns, "currency"),
        metric("net_sales", net, "currency"),
        metric("sold_units", row["sold_units"], "units"),
        metric("paid_orders", orders, "orders"),
        metric("average_paid_order_value", ratio(row["paid_sales"], orders), "currency", orders, "No paid orders."),
        metric("repeat_customer_share", ratio(row["repeat"], identified), "ratio", identified,
               "No identified purchasers."),
        metric("top_product_share", ratio(row["top_product"], sales), "ratio", sales, "No positive sales."),
        metric("top_country_share", ratio(row["top_country"], sales), "ratio", sales,
               "No positive sales or no known country."),
    ]


def reconciliation(row, manifest, filters):
    counts = ("sale_rows", "return_rows", "excluded_rows", "unparseable_rows")
    recorded = manifest["reconciliation"]
    total_keys = {
        "source_rows": "input_rows", "raw_amount": "raw_signed_amount", "sales": "accepted_sales_amount",
        "returns": "accepted_returns_amount", "excluded_amount": "excluded_parseable_amount",
    }
    if (row["reconciliation_difference"] != 0 or row["source_rows"] != sum(row[key] for key in counts)
            or (all(value is None for value in filters.bindings()) and any(
                row[key] != Decimal(recorded[source]) for key, source in {**dict(zip(counts, counts)), **total_keys}.items()
            ))):
        raise Problem(503, "ARTIFACT_UNAVAILABLE", "The version reconciliation failed integrity verification.")
    return {key: row[key] if isinstance(row[key], int) else decimal_text(row[key])
            for key in Reconciliation.model_fields}


def warnings(manifest):
    return ["Timezone unknown. Dates use the source-local calendar."] if manifest["timezone_basis"] == "unknown" else []
