"""Tenant-authorized queries against a pinned, ready CommerceIQ version."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from . import analytics as service
from .analytics_contract import Analytics, Cohorts, Filters, Group, RowPage
from .auth import SESSION_COOKIE, cookie_token
from .csv_source import MAX_CELL
from .forecast_exposure import inspect
from .http_contract import Limit, Problem, not_found
from .publication_routes import find_version
from .tenants import TENANT_PATH, authorize_tenant

router = APIRouter(prefix=TENANT_PATH)
Dimension = Annotated[str | None, Query(min_length=1, max_length=MAX_CELL)]
RowBucket = Literal["accepted", "sale", "return", "excluded", "unparseable"]
INSPECTION_DATES = f"""
    SELECT min(event_local)::DATE AS first_day, max(event_local)::DATE AS last_day
    FROM read_parquet($1) WHERE {service.FILTERS}
"""


def validate_range(start, end):
    if start is not None and end is not None and start > end:
        raise Problem(422, "INVALID_DATE_RANGE", "The start date must be on or before the end date.")


def read_filters(date_from: date | None = None, date_to: date | None = None,
                 product_id: Dimension = None, country: Dimension = None):
    validate_range(date_from, date_to)
    return Filters(date_from=date_from, date_to=date_to, product_id=product_id, country=country)


SharedFilters = Annotated[Filters, Depends(read_filters)]


def ready_version(conn, request, tenant_id, version_id):
    actor = authorize_tenant(conn, request, tenant_id)
    version = find_version(conn, tenant_id, version_id)
    if version["state"] != "ready":
        raise not_found()
    return actor, version


def read_outcomes(request, conn, actor, version, filters, access_path, *queries):
    if not request.app.state.forecasting:
        return service.execute(request.app.state.storage, version, filters, *queries)

    manifest, results = service.execute(request.app.state.storage, version, filters, *queries, (INSPECTION_DATES, []))
    span, = results.pop()
    first, last = span["first_day"], span["last_day"]
    coverage = version["coverage"]
    declared_first = max(filters.date_from or date.min, date.fromisoformat(coverage["complete_from"]))
    declared_last = min(filters.date_to or date.max, date.fromisoformat(coverage["complete_to"]))
    # A covered date can reveal zero sales, and actual rows can be visible outside coverage.
    if declared_first <= declared_last:
        first = min(first, declared_first) if first is not None else declared_first
        last = max(last, declared_last) if last is not None else declared_last
    if first is not None:
        inspect(conn, version["tenant_id"], actor, version["id"], Filters(date_from=first, date_to=last), access_path)
    return manifest, results


@router.get("/versions/{version_id}/analytics", response_model=Analytics, operation_id="getAnalytics")
def get_analytics(request: Request, tenant_id: UUID, version_id: UUID, filters: SharedFilters,
                  group_by: Group = "none", bucket_limit: Annotated[int, Query(ge=1, le=200)] = 100):
    queries = [(service.KPI_QUERIES["none"], [])]
    if group_by != "none":
        queries.append((service.KPI_QUERIES[group_by], [bucket_limit + 1]))
    with request.app.state.connect() as conn:
        actor, version = ready_version(conn, request, tenant_id, version_id)
        manifest, (totals, *groups) = read_outcomes(request, conn, actor, version, filters, "analytics", *queries)
    row = totals[0]
    buckets = groups[0] if groups else []
    truncated = len(buckets) > bucket_limit
    warnings = service.warnings(manifest)
    if truncated:
        warnings.append("The breakdown shows only the first buckets in sorted order. Totals include the full selection.")
    paid_lines, anonymous = row["paid_lines"], row["anonymous_paid_lines"]
    return {
        **service.provenance(version, manifest, filters),
        "metrics": service.metrics(row), "group_by": group_by, "buckets_truncated": truncated,
        "buckets": [{"key": bucket["g"], "metrics": service.metrics(bucket)} for bucket in buckets[:bucket_limit]],
        "qualifying_rows": row["sale_rows"] + row["return_rows"],
        "paid_lines": paid_lines, "anonymous_paid_lines": anonymous,
        "missing_identity_share": service.decimal_text(service.ratio(anonymous, paid_lines)),
        "reconciliation": service.reconciliation(row, manifest, filters), "warnings": warnings,
    }


@router.get("/versions/{version_id}/cohorts", response_model=Cohorts, operation_id="getCohorts")
def get_cohorts(request: Request, tenant_id: UUID, version_id: UUID, filters: SharedFilters,
                cohort_from: date, cohort_to: date, max_months: Annotated[int, Query(ge=1, le=36)] = 12):
    validate_range(cohort_from, cohort_to)
    with request.app.state.connect() as conn:
        _, version = ready_version(conn, request, tenant_id, version_id)
    coverage = version["coverage"]
    params = [cohort_from, cohort_to, max_months, coverage["complete_from"], coverage["complete_to"],
              coverage["missing_day_policy"] == "observed_zero", coverage["unknown_dates"]]
    manifest, (rows,) = service.execute(request.app.state.storage, version, filters, (service.COHORT_SQL, params))
    warnings = service.warnings(manifest)
    if len({row["cohort_month"] for row in rows}) > 36:
        last_cohort = rows[-1]["cohort_month"]
        rows = [row for row in rows if row["cohort_month"] != last_cohort]
        warnings.append("Showing the latest 36 acquisition months. Narrow the cohort range to inspect older cohorts.")
    if any(row["observed_days"] < row["window_days"] for row in rows):
        warnings.append("Incomplete observation windows show the known activity count and leave retention undefined.")
    for row in rows:
        row["cohort_month"] = row["cohort_month"].isoformat()[:7]
        row["retention"] = service.decimal_text(service.ratio(row["active_customers"], row["cohort_size"])
                                                if row["observed_days"] == row["window_days"] > 0 else None)
    return {**service.provenance(version, manifest, filters), "definition": service.COHORT_DEFINITION, "rows": rows,
            "cohort_from": cohort_from, "cohort_to": cohort_to, "max_months": max_months, "warnings": warnings}


@router.get("/versions/{version_id}/rows", response_model=RowPage, operation_id="getRows")
def get_rows(request: Request, tenant_id: UUID, version_id: UUID, filters: SharedFilters,
             bucket: RowBucket | None = None, cursor: Annotated[str | None, Query(max_length=4096)] = None,
             limit: Limit = 25, rule_code: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
             paid_only: bool = False):
    with request.app.state.connect() as conn:
        actor, version = ready_version(conn, request, tenant_id, version_id)
        token = cookie_token(request, SESSION_COOKIE)
        scope = [str(tenant_id), str(version_id), filters.model_dump(mode="json"), bucket, rule_code, paid_only]
        keys = service.read_cursor(cursor, token, scope)
        params = [bucket, rule_code, *keys, limit + 1, paid_only]
        manifest, (rows,) = read_outcomes(request, conn, actor, version, filters, "rows", (service.ROWS_SQL, params))
    cursor_out = service.next_cursor(rows[limit - 1], token, scope) if len(rows) > limit else None
    items = [{key: service.decimal_text(value) if isinstance(value, Decimal) else value
              for key, value in row.items()} for row in rows[:limit]]
    return {**service.provenance(version, manifest, filters), "items": items, "next_cursor": cursor_out}
