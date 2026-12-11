"""Public shapes for ready-version analytics and normalized row lineage."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import StringConstraints

from .http_contract import Output
from .ingest_contract import NormalizedRow

DecimalText = Annotated[str, StringConstraints(pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")]
Group = Literal["none", "day", "product", "country"]


class Filters(Output):
    date_from: date | None = None
    date_to: date | None = None
    product_id: str | None = None
    country: str | None = None

    def bindings(self):
        return [self.date_from, self.date_to, self.product_id, self.country]


class Provenance(Output):
    version_id: UUID
    currency: str
    metric_version: str
    filters: Filters
    computed_at: datetime


class Metric(Output):
    name: Literal["positive_sales", "signed_returns", "net_sales", "sold_units", "paid_orders",
                  "average_paid_order_value", "repeat_customer_share", "top_product_share", "top_country_share"]
    value: DecimalText | None
    unit: Literal["currency", "units", "orders", "ratio"]
    denominator: DecimalText | None
    definition: str
    undefined_reason: str | None


class MetricBucket(Output):
    key: str | None
    metrics: list[Metric]


class Reconciliation(Output):
    source_rows: int
    sale_rows: int
    return_rows: int
    excluded_rows: int
    unparseable_rows: int
    raw_amount: DecimalText
    sales: DecimalText
    returns: DecimalText
    excluded_amount: DecimalText
    reconciliation_difference: DecimalText


class Analytics(Provenance):
    metrics: list[Metric]
    buckets: list[MetricBucket]
    group_by: Group
    buckets_truncated: bool
    qualifying_rows: int
    paid_lines: int
    anonymous_paid_lines: int
    missing_identity_share: DecimalText | None
    reconciliation: Reconciliation
    warnings: list[str]


class CohortCell(Output):
    cohort_month: str
    month_index: int
    cohort_size: int
    active_customers: int
    observed_days: int
    window_days: int
    retention: DecimalText | None


class Cohorts(Provenance):
    definition: str
    cohort_from: date
    cohort_to: date
    max_months: int
    rows: list[CohortCell]
    warnings: list[str]


class RowPage(Provenance):
    items: list[NormalizedRow]
    next_cursor: str | None
