"""Request and response models for decisions tied to an analytical snapshot."""

from datetime import date, datetime
from decimal import Decimal
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, StringConstraints, WithJsonSchema, model_validator
from pydantic.json_schema import SkipJsonSchema

from .http_contract import Input, Output

ScenarioStatus = Literal["draft", "reviewed", "archived"]
TaskStatus = Literal["todo", "in_progress", "done", "cancelled"]
ScenarioTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160,
                                                 pattern=r"^[^\x00]+$")]
TaskTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200,
                                             pattern=r"^[^\x00]+$")]
Assumptions = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=4000,
                                               pattern=r"^[^\x00]+$")]
Notes = Annotated[str, StringConstraints(max_length=8000, pattern=r"^[^\x00]*$")]
Outcome = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000, pattern=r"^[^\x00]*$")]

def date_string(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Use a calendar date in YYYY-MM-DD format.")
    return value


DateInput = Annotated[date, BeforeValidator(date_string)]


def json_number(value):
    if type(value) not in (float, int):
        raise ValueError("A JSON number is required.")
    return value


Adjustment = Annotated[
    Decimal,
    Field(ge=-100, le=1000, multiple_of=Decimal("0.001"), allow_inf_nan=False),
    BeforeValidator(json_number),
    WithJsonSchema({"type": "number", "minimum": -100, "maximum": 1000, "multipleOf": 0.001}),
]
DecimalText = Annotated[str, Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")]


class ScenarioCreate(Input):
    version_id: UUID
    experiment_id: UUID | None
    title: ScenarioTitle
    observations: Notes
    assumptions: Assumptions
    adjustment_pct: Adjustment | None
    limitations: Notes


class RevisionPatch(Input):
    expected_revision: int = Field(ge=0, le=2_147_483_647, strict=True)

    @model_validator(mode="before")
    @classmethod
    def reject_null_updates(cls, data):
        if isinstance(data, dict):
            for key in ("title", "observations", "assumptions", "limitations", "status"):
                if key in data and data[key] is None:
                    raise ValueError(f"{key} cannot be null.")
        return data


class ScenarioPatch(RevisionPatch):
    title: ScenarioTitle | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    observations: Notes | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    assumptions: Assumptions | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    adjustment_pct: Adjustment | None = None
    limitations: Notes | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    status: ScenarioStatus | SkipJsonSchema[None] = Field(default_factory=lambda: None)


class Scenario(Output):
    id: UUID
    dataset_id: UUID
    version_id: UUID
    experiment_id: UUID | None
    title: str
    observations: str
    assumptions: str
    adjustment_pct: DecimalText | None
    limitations: str
    status: ScenarioStatus
    revision: int
    created_at: datetime


class TaskCreate(Input):
    title: TaskTitle
    assignee_id: UUID | None
    due_date: DateInput | None


class TaskPatch(RevisionPatch):
    title: TaskTitle | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    assignee_id: UUID | None = None
    due_date: DateInput | None = None
    status: TaskStatus | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    outcome: Outcome | None = None


class Task(Output):
    id: UUID
    scenario_id: UUID
    title: str
    assignee_id: UUID | None
    due_date: date | None
    status: TaskStatus
    outcome: str | None
    revision: int


class ScenarioPage(Output):
    items: list[Scenario]
    next_cursor: UUID | None


class ScenarioProjectionPoint(Output):
    product_id: str
    date: date
    baseline_units: DecimalText
    adjusted_units: DecimalText
    difference_units: DecimalText


class ScenarioProjection(Output):
    scenario_id: UUID
    revision: int
    version_id: UUID
    experiment_id: UUID
    assumption: str
    points: list[ScenarioProjectionPoint]
    next_cursor: str | None


class TaskPage(Output):
    items: list[Task]
    next_cursor: UUID | None
