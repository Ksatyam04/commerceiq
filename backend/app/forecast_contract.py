"""C07 forecasting request and persisted result contracts."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from .csv_source import MAX_CELL
from .http_contract import Input, Output
from .ingest_contract import Coverage

Method = Literal["seasonal_naive_7", "trailing_mean_7", "lag_regression", "hist_gradient_boosting"]
Product = Annotated[str, StringConstraints(min_length=1, max_length=MAX_CELL, pattern=r"^[^\x00]+$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class ForecastConfig(Input):
    mode: Literal["backtest", "forecast"]
    product_ids: list[Product] = Field(min_length=1, max_length=100)
    country: Product | None
    horizon_days: Annotated[int, Field(strict=True, ge=1, le=28)]
    development_cutoffs: list[date] = Field(max_length=10)
    methods: list[Method] = Field(min_length=1, max_length=4)
    calendar: Coverage
    selection_rule: Literal["lowest_development_global_wape_then_mae"]
    random_seed: Annotated[int, Field(strict=True, ge=0)]


class ExposureDeclaration(Input):
    status: Literal["none_declared", "known", "uncertain"]
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class ForecastCreate(Input):
    kind: Literal["forecast"]
    evaluation_scope: Literal["development", "final", "exploratory"]
    holdout_id: UUID | None
    config: ForecastConfig
    external_exposure: ExposureDeclaration | None = None


class HoldoutCreate(Input):
    kind: Literal["forecast"]
    final_start: date
    final_end: date
    selection_manifest_sha256: Digest
    protocol_notes: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=4000)]


class Holdout(Output):
    id: UUID
    version_id: UUID
    state: Literal["frozen", "consumed"]
    protocol_sha256: Digest
    definition: HoldoutCreate
    consumed_at: datetime | None


class ExperimentMetric(Output):
    method: str
    metric: str
    value: str | None
    support: int
    undefined_reason: str | None


class Experiment(Output):
    id: UUID
    version_id: UUID
    job_id: UUID
    kind: Literal["forecast"]
    evaluation_scope: Literal["development", "final", "exploratory"]
    state: Literal["queued", "running", "ready", "failed", "ineligible", "cancelled"]
    input: ForecastCreate
    metrics: list[ExperimentMetric]
    eligibility_reasons: list[str]
    warnings: list[str]
    selected_method: str | None
    selection_manifest_sha256: Digest | None
    predictions_sha256: Digest | None
    included_products: list[str]
    excluded_products: list[str]
    missing_dates: list[date]
    code_revision: str
    created_at: datetime


class ExperimentPage(Output):
    items: list[Experiment]
    next_cursor: UUID | None


class ForecastPoint(Output):
    product_id: str
    date: date
    cutoff: date
    method: str
    actual_units: str | None
    predicted_units: str
    horizon_step: int


class PredictionPage(Output):
    experiment_id: UUID
    items: list[ForecastPoint]
    next_cursor: str | None
