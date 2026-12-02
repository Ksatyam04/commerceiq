"""Types and responses for the implemented HTTP boundary."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Header, Query
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, model_validator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

Role = Literal["owner", "editor", "viewer"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120,
                                        pattern=r"^[^\x00]+$")]
CsrfHeader = Annotated[str | None, Header(alias="X-CSRF-Token")]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)]
Limit = Annotated[int, Query(ge=1, le=100)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=12, max_length=128, repr=False)


class TenantCreate(Input):
    name: Name


class MemberAdd(Input):
    email: EmailStr = Field(max_length=254)
    role: Role


class MemberChange(Input):
    role: Role
    active: bool = Field(strict=True)


class User(Output):
    id: UUID
    email: str = Field(json_schema_extra={"format": "email"})


class Membership(Output):
    tenant_id: UUID
    tenant_name: str
    user_id: UUID
    role: Role
    active: bool


class Identity(Output):
    user: User
    memberships: list[Membership] = Field(max_length=100)


class CsrfToken(Output):
    csrf_token: str = Field(min_length=16)
    expires_at: datetime


class Tenant(Output):
    id: UUID
    name: str
    created_at: datetime


class DatasetCreate(Input):
    name: Name
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    timezone_basis: Literal["declared", "unknown"]
    timezone_name: str | None = Field(max_length=100)

    @model_validator(mode="after")
    def valid_timezone(self):
        if self.timezone_basis == "unknown":
            if self.timezone_name is not None:
                raise ValueError("Unknown timezone requires a null name.")
            return self
        if not self.timezone_name:
            raise ValueError("Declared timezone requires an IANA timezone name.")
        try:
            ZoneInfo(self.timezone_name)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Declared timezone requires an IANA timezone name.") from None
        return self


class DatasetPatch(Input):
    expected_revision: int = Field(ge=0, le=2_147_483_647, strict=True)
    name: Name | None = None
    archived: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def valid_changes(self):
        if any(getattr(self, key) is None for key in self.model_fields_set - {"expected_revision"}):
            raise ValueError("Dataset changes cannot be null.")
        return self


class Dataset(Output):
    id: UUID
    name: str
    currency: str
    timezone_basis: Literal["declared", "unknown"]
    timezone_name: str | None
    current_version_id: UUID | None
    revision: int
    archived: bool
    created_at: datetime


class MemberPage(Output):
    items: list[Membership]
    next_cursor: str | None


class DatasetPage(Output):
    items: list[Dataset]
    next_cursor: UUID | None


def page(rows, limit: int, key: str):
    return {"items": rows[:limit], "next_cursor": str(rows[limit - 1][key]) if len(rows) > limit else None}


class Problem(Exception):
    def __init__(self, status: int, code: str, detail: str):
        self.status = status
        self.code = code
        self.detail = detail


def not_found():
    return Problem(404, "NOT_FOUND", "The requested resource was not found.")
