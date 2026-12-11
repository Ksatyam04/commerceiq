"""Typed boundaries for the C03 import and job routes."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from .http_contract import Input, Output
from .ingestion import ParseOptions as ParseRules, SemanticRules as RetailRules, SheetMapping

Encoding = Literal["utf-8", "utf-8-sig", "cp1252"]
Column = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[^\x00]+$")]
Bucket = Literal["sale", "return", "excluded", "unparseable"]
State = Literal["building", "review", "ready", "failed"]
JobState = Literal["queued", "running", "succeeded", "failed", "cancelled", "dead_letter"]


class FieldMap(Input):
    invoice_id: Column
    product_id: Column
    event_local: Column
    quantity: Column
    unit_price: Column
    customer_id: Column = None
    country: Column = None
    description: Column = None
    external_line_id: Column = None
    transaction_type: Column = None
    currency: Column = None

    @model_validator(mode="after")
    def distinct(self):
        values = self.model_dump(exclude_none=True).values()
        if len(set(values)) != len(values):
            raise ValueError("Each canonical field requires a distinct source column.")
        return self


class ParseOptions(Input):
    date_format: Literal["ISO8601", "DD/MM/YYYY HH:mm", "MM/DD/YYYY HH:mm", "DD/MM/YYYY", "MM/DD/YYYY"]
    decimal_separator: Literal[".", ","]
    thousands_separator: Literal[".", ",", " "] | None
    encoding: Encoding
    delimiter: Literal[",", ";", "\t", "|"]
    header_row: int = Field(ge=1, le=100, strict=True)


class SemanticRules(Input):
    cancellation_prefixes: tuple[Annotated[str, StringConstraints(max_length=20, pattern=r"^[^\x00]+$")], ...] = Field(max_length=10)
    transaction_type_values: dict[Column, Literal["sale", "return", "adjustment"]] = Field(max_length=1000)
    duplicate_content_policy: Literal["retain_and_flag"]
    contradictory_sign_policy: Literal["quarantine"]
    missing_customer_policy: Literal["retain_for_sales"]
    non_merchandise_product_codes: tuple[Column, ...] = Field(max_length=1000)


class MappingCreate(Input):
    sheet_name: Annotated[str, StringConstraints(max_length=200, pattern=r"^[^\x00]*$")]
    field_map: FieldMap
    parse_options: ParseOptions
    semantic_rules: SemanticRules

    def source_mapping(self):
        return SheetMapping(self.sheet_name, self.field_map.model_dump(exclude_none=True),
                            ParseRules(**self.parse_options.model_dump()),
                            RetailRules(**self.semantic_rules.model_dump()))


class Mapping(MappingCreate):
    id: UUID
    upload_id: UUID
    revision: int
    mapping_sha256: str


class MappingPage(Output):
    items: list[Mapping]
    next_cursor: UUID | None


class ColumnProfile(Output):
    name: str
    inferred_type: Literal["string", "number", "datetime", "mixed", "empty"]
    missing_count_sample: int
    examples: list[str | None]


class SheetProfile(Output):
    sheet_name: str
    columns: list[ColumnProfile]
    sampled_rows: int
    estimated_rows: int | None
    delimiter: Literal[",", ";", "\t", "|"]


class Upload(Output):
    id: UUID
    dataset_id: UUID
    original_name: str
    status: Literal["profiling", "profiled", "failed"]
    sha256: str
    size_bytes: int
    encoding: Encoding
    job_id: UUID | None
    sheets: list[SheetProfile]
    warnings: list[str]


class UploadPage(Output):
    items: list[Upload]
    next_cursor: UUID | None


class NormalizedRow(Output):
    upload_id: UUID
    sheet_name: str
    source_row_number: int
    invoice_id: str | None
    product_id: str | None
    event_local: datetime | None
    quantity: str | None
    unit_price: str | None
    signed_amount: str | None
    customer_id: str | None
    country: str | None
    bucket: Bucket
    rule_codes: list[str]


class SourceRow(NormalizedRow):
    original: dict[str, str | None]


class Preview(Output):
    mapping_id: UUID
    mapping_sha256: str
    rows: list[SourceRow] = Field(max_length=20)
    warnings: list[str]


class Coverage(Input):
    complete_from: date
    complete_to: date
    missing_day_policy: Literal["unknown", "observed_zero"]
    unknown_dates: list[date] = Field(max_length=10_000)
    assertion: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)]

    @model_validator(mode="after")
    def dates_are_in_range(self):
        if self.complete_from > self.complete_to or any(
                not self.complete_from <= day <= self.complete_to for day in self.unknown_dates):
            raise ValueError("Coverage dates must fit within the declared interval.")
        if len(set(self.unknown_dates)) != len(self.unknown_dates):
            raise ValueError("Unknown dates must be unique.")
        return self


class VersionCreate(Input):
    mapping_ids: list[UUID] = Field(min_length=1, max_length=20)
    source_mode: Literal["replacement", "append"]
    base_version_id: UUID | None
    coverage: Coverage

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.mapping_ids)) != len(self.mapping_ids):
            raise ValueError("Mapping IDs must be unique.")
        return self


class Version(Output):
    id: UUID
    dataset_id: UUID
    state: State
    job_id: UUID
    source_mode: Literal["replacement", "append"]
    base_version_id: UUID | None
    source_rows: int | None
    accepted_rows: int | None
    excluded_rows: int | None
    unparseable_rows: int | None
    reconciliation_difference: str | None
    manifest_sha256: str | None
    pipeline_version: str
    metric_version: str
    coverage: Coverage
    created_at: datetime


class VersionPage(Output):
    items: list[Version]
    next_cursor: UUID | None


class ReconciliationSummary(Output):
    sale_rows: int
    return_rows: int
    raw_signed_amount: str
    accepted_sales_amount: str
    accepted_returns_amount: str
    excluded_parseable_amount: str


class VersionDetail(Version):
    reconciliation: ReconciliationSummary | None
    blocking_findings: int
    pending_warnings: int
    was_published: bool


class JobAccepted(Output):
    job_id: UUID
    resource_id: UUID
    replayed: bool


class Job(Output):
    id: UUID
    kind: str
    status: JobState
    stage: str
    progress: int | None
    processed_rows: int | None
    total_rows: int | None
    attempt_count: int
    error_code: str | None
    updated_at: datetime
