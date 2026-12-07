"""Quality review and publication HTTP models."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from .http_contract import Input, Output

Severity = Literal["error", "warning", "info"]


class ReviewCreate(Input):
    finding_id: UUID
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000,
                                              pattern=r"^[^\x00]+$")]


class Review(Output):
    id: UUID
    finding_id: UUID
    reason: str
    reviewed_by: UUID
    reviewed_at: datetime


class FindingExample(Output):
    sheet_name: str
    source_row_number: int = Field(ge=1)


class Finding(Output):
    id: UUID
    version_id: UUID
    rule_code: str
    severity: Severity
    affected_rows: int = Field(ge=0)
    affected_days: int | None = Field(ge=1)
    parseable_amount: str | None
    message: str
    acknowledged: bool
    review: Review | None
    examples: list[FindingExample] = Field(max_length=3)


class FindingPage(Output):
    items: list[Finding]
    next_cursor: UUID | None


class PublicationCreate(Input):
    version_id: UUID
    expected_revision: int = Field(strict=True, ge=0, le=2_147_483_647)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=2000,
                                              pattern=r"^[^\x00]+$")]


class Publication(Output):
    id: UUID
    dataset_id: UUID
    version_id: UUID
    revision: int
    reason: str
    published_by: UUID
    published_at: datetime


class PublicationPage(Output):
    items: list[Publication]
    next_cursor: UUID | None
