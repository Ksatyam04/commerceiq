"""Tenant-scoped dataset metadata. Uploads and builds use later workflow routes."""

from uuid import UUID

from fastapi import APIRouter, Request

from .http_contract import (
    CsrfHeader, Dataset, DatasetCreate, DatasetPage, DatasetPatch, IdempotencyKey,
    Limit, Problem, not_found, page,
)
from .tenants import TENANT_PATH, WRITE_ROLES, audit, authorize_tenant, idempotent

router = APIRouter(prefix=TENANT_PATH + "/datasets")
COLUMNS = "id, name, currency, timezone_basis, timezone_name, current_version_id, revision, archived, created_at"


@router.get("", response_model=DatasetPage, operation_id="listDatasets")
def list_datasets(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        rows = conn.execute(f"""
            SELECT {COLUMNS} FROM commerce_datasets
            WHERE tenant_id = %s AND (%s::uuid IS NULL OR id > %s)
            ORDER BY id LIMIT %s
        """, (tenant_id, cursor, cursor, limit + 1)).fetchall()
        return page(rows, limit, "id")


@router.post("", status_code=201, response_model=Dataset, operation_id="createDataset")
def create_dataset(request: Request, tenant_id: UUID, body: DatasetCreate,
                   idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)

        def write():
            dataset = conn.execute(f"""
                INSERT INTO commerce_datasets (tenant_id, name, currency, timezone_basis, timezone_name, created_by)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING {COLUMNS}
            """, (tenant_id, body.name, body.currency, body.timezone_basis, body.timezone_name, actor)).fetchone()
            audit(conn, request, tenant_id, actor, "dataset.create", "dataset", dataset["id"])
            return dataset

        return idempotent(conn, tenant_id, actor, "dataset.create", idempotency_key, body.model_dump(), 201, write)


@router.get("/{dataset_id}", response_model=Dataset, operation_id="getDataset")
def get_dataset(request: Request, tenant_id: UUID, dataset_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        row = conn.execute(f"""
            SELECT {COLUMNS} FROM commerce_datasets WHERE tenant_id = %s AND id = %s
        """, (tenant_id, dataset_id)).fetchone()
        if row is None:
            raise not_found()
        return row


@router.patch("/{dataset_id}", response_model=Dataset, operation_id="patchDataset")
def patch_dataset(request: Request, tenant_id: UUID, dataset_id: UUID, body: DatasetPatch,
                  csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)
        args = (tenant_id, dataset_id)
        row = conn.execute(f"""
            SELECT {COLUMNS} FROM commerce_datasets WHERE tenant_id = %s AND id = %s FOR UPDATE
        """, args).fetchone()
        if row is None:
            raise not_found()
        if row["revision"] != body.expected_revision:
            raise Problem(409, "REVISION_CONFLICT", "The dataset revision changed. Refresh and try again.")
        name = body.name if body.name is not None else row["name"]
        archived = body.archived if body.archived is not None else row["archived"]
        if (name, archived) == (row["name"], row["archived"]):
            return row
        if row["revision"] == 2_147_483_647:
            raise Problem(409, "REVISION_LIMIT", "The dataset revision limit has been reached.")
        row = conn.execute(f"""
            UPDATE commerce_datasets SET name = %s, archived = %s, revision = revision + 1
            WHERE tenant_id = %s AND id = %s RETURNING {COLUMNS}
        """, (name, archived, *args)).fetchone()
        audit(conn, request, tenant_id, actor, "dataset.update", "dataset", dataset_id)
        return row
