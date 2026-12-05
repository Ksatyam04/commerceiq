"""C03 upload, mapping and candidate version endpoints."""

from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

from .csv_source import SourceError
from .http_contract import CsrfHeader, IdempotencyKey, Limit, Problem, not_found, page
from .import_files import MIME, private_path, preview_rows, raw_key, source_problem, stream_upload, verified_bytes
from .import_jobs import queue
from .import_worker import MAPPING_FIELDS, UPLOAD_SOURCE
from .ingest_contract import (
    JobAccepted, Mapping, MappingCreate, MappingPage, Preview, Upload, UploadPage, Version, VersionCreate, VersionPage,
)
from .ingestion import _input_kind
from .parquet_artifact import METRIC_VERSION, PIPELINE_VERSION, canonical_json
from .tenants import TENANT_PATH, WRITE_ROLES, advisory_lock, audit, authorize_tenant, idempotent
from .auth import digest

router = APIRouter(prefix=TENANT_PATH)
MAPPING_COLUMNS = f"id, upload_id, revision, mapping_sha256, {MAPPING_FIELDS}"
VERSION_COLUMNS = """
    id, dataset_id, state, build_job_id AS job_id, source_mode, base_version_id, source_rows,
    accepted_rows, excluded_rows, unparseable_rows, reconciliation_difference::text,
    manifest_sha256, pipeline_version, metric_version, contract->'coverage' AS coverage, created_at
"""


def writable_actor(conn, request, tenant_id, csrf):
    return authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf)


def dataset(conn, tenant, dataset_id, *, write=False):
    row = conn.execute("""
        SELECT id, archived FROM commerce_datasets WHERE tenant_id = %s AND id = %s
    """ + (" FOR SHARE" if write else ""), (tenant, dataset_id)).fetchone()
    if row is None:
        raise not_found()
    if write and row["archived"]:
        raise Problem(409, "DATASET_ARCHIVED", "Restore the dataset before importing data.")


def find_upload(conn, tenant, upload_id):
    row = conn.execute(UPLOAD_SOURCE + " WHERE u.tenant_id = %s AND u.id = %s", (tenant, upload_id)).fetchone()
    if row is None:
        raise not_found()
    return row


def upload_response(row):
    fields = ("id", "dataset_id", "original_name", "status", "sha256", "size_bytes", "encoding")
    profile = row["profile"]
    return {**{field: row[field] for field in fields}, "job_id": row["profile_job_id"],
            "sheets": profile.get("sheets", []), "warnings": profile.get("warnings", [])}


def check_upload_target(request, tenant, dataset_id, csrf):
    with request.app.state.connect() as conn:
        writable_actor(conn, request, tenant, csrf)
        dataset(conn, tenant, dataset_id)


def persist_upload(request, tenant, dataset_id, csrf, key, file_id, staging, metadata):
    original, kind, encoding, size, sha = metadata
    with request.app.state.connect() as conn:
        actor = writable_actor(conn, request, tenant, csrf)

        def write():
            dataset(conn, tenant, dataset_id, write=True)
            advisory_lock(conn, f"physical-upload:{tenant}:{dataset_id}:{sha}")
            prior = conn.execute(UPLOAD_SOURCE + """
                WHERE u.tenant_id = %s AND u.dataset_id = %s AND f.sha256 = %s
                ORDER BY u.created_at, u.id LIMIT 1
            """, (tenant, dataset_id, sha)).fetchone()
            if prior and prior["profile_job_id"]:
                return {"job_id": prior["profile_job_id"], "resource_id": prior["id"], "replayed": True}
            upload_id = uuid4()
            path_key = raw_key(tenant, file_id)
            target = private_path(request.app.state.storage, path_key)
            target.parent.mkdir(parents=True, exist_ok=True)
            staging.rename(target)
            conn.execute("""
                INSERT INTO stored_files (id, tenant_id, storage_key, sha256, size_bytes, mime_type, status, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, 'available', %s)
            """, (file_id, tenant, path_key, sha, size, MIME[kind], actor))
            accepted = queue(conn, tenant, actor, "profile_upload", upload_id)
            conn.execute("""
                INSERT INTO commerce_uploads (id, tenant_id, dataset_id, stored_file_id, profile_job_id,
                                              original_name, encoding, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (upload_id, tenant, dataset_id, file_id, accepted["job_id"], original, encoding, actor))
            audit(conn, request, tenant, actor, "upload.create", "upload", upload_id)
            return accepted

        return idempotent(conn, tenant, actor, "upload.create", key,
                          [str(dataset_id), original, encoding, sha, size], 202, write, replay_flag=True)


UPLOAD_MULTIPART = {
    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "additionalProperties": False, "required": ["file", "encoding"],
        "properties": {"file": {"type": "string", "format": "binary"},
                       "encoding": {"type": "string", "enum": ["utf-8", "utf-8-sig", "cp1252"]}},
    }}}},
}


@router.post("/datasets/{dataset_id}/uploads", status_code=202, response_model=JobAccepted,
             operation_id="uploadFile", openapi_extra=UPLOAD_MULTIPART)
async def upload_file(request: Request, tenant_id: UUID, dataset_id: UUID,
                      idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    await run_in_threadpool(check_upload_target, request, tenant_id, dataset_id, csrf_token)
    file_id = uuid4()
    staging = private_path(request.app.state.storage, f"commerce/{tenant_id}/incoming/{file_id}.part")
    try:
        metadata = await stream_upload(request, staging)
        return await run_in_threadpool(persist_upload, request, tenant_id, dataset_id,
                                       csrf_token, idempotency_key, file_id, staging, metadata)
    except OSError as exc:
        raise Problem(503, "PRIVATE_STORAGE_ERROR", "Private upload storage is unavailable.") from exc
    finally:
        staging.unlink(missing_ok=True)


@router.get("/datasets/{dataset_id}/uploads", response_model=UploadPage, operation_id="listUploads")
def list_uploads(request: Request, tenant_id: UUID, dataset_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        dataset(conn, tenant_id, dataset_id)
        rows = conn.execute(UPLOAD_SOURCE + """
            WHERE u.tenant_id = %s AND u.dataset_id = %s AND (%s::uuid IS NULL OR u.id > %s)
            ORDER BY u.id LIMIT %s
        """, (tenant_id, dataset_id, cursor, cursor, limit + 1)).fetchall()
        return page([upload_response(row) for row in rows], limit, "id")


@router.get("/uploads/{upload_id}", response_model=Upload, operation_id="getUpload")
def get_upload(request: Request, tenant_id: UUID, upload_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        return upload_response(find_upload(conn, tenant_id, upload_id))


def find_mapping(conn, tenant, mapping_id):
    row = conn.execute(f"""
        SELECT {MAPPING_COLUMNS} FROM commerce_mappings WHERE tenant_id = %s AND id = %s
    """, (tenant, mapping_id)).fetchone()
    if row is None:
        raise not_found()
    return row


def mapping_preview(request, upload, mapping):
    if upload["status"] != "profiled":
        raise Problem(409, "UPLOAD_NOT_PROFILED", "Wait for profiling to finish before mapping this upload.")
    try:
        data = verified_bytes(request.app.state.storage, upload)
        return list(preview_rows(data, _input_kind(upload["original_name"]), upload, mapping))
    except SourceError as exc:
        raise source_problem(exc) from exc
    except OSError as exc:
        raise Problem(503, "PRIVATE_STORAGE_ERROR", "The original upload is unavailable.") from exc


@router.post("/uploads/{upload_id}/mappings", status_code=201, response_model=Mapping,
             operation_id="createMapping", response_model_exclude_none=True)
def create_mapping(request: Request, tenant_id: UUID, upload_id: UUID, body: MappingCreate,
                   idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        writable_actor(conn, request, tenant_id, csrf_token)
        upload = find_upload(conn, tenant_id, upload_id)
    mapping_preview(request, upload, body.source_mapping())
    contract = body.model_dump()
    contract["field_map"] = body.field_map.model_dump(exclude_none=True)
    with request.app.state.connect() as conn:
        actor = writable_actor(conn, request, tenant_id, csrf_token)

        def write():
            dataset(conn, tenant_id, upload["dataset_id"], write=True)
            advisory_lock(conn, f"mapping-revision:{tenant_id}:{upload_id}")
            mapping = conn.execute(f"""
                INSERT INTO commerce_mappings (tenant_id, dataset_id, upload_id, revision,
                    sheet_name, field_map, parse_options, semantic_rules, mapping_sha256, created_by)
                SELECT %s, %s, %s, coalesce(max(revision), 0) + 1, %s, %s, %s, %s, %s, %s
                FROM commerce_mappings WHERE tenant_id = %s AND upload_id = %s
                RETURNING {MAPPING_COLUMNS}
            """, (tenant_id, upload["dataset_id"], upload_id, body.sheet_name, Jsonb(contract["field_map"]),
                  Jsonb(contract["parse_options"]), Jsonb(contract["semantic_rules"]),
                  digest(canonical_json(contract)), actor, tenant_id, upload_id)).fetchone()
            audit(conn, request, tenant_id, actor, "mapping.create", "mapping", mapping["id"])
            return mapping

        return idempotent(conn, tenant_id, actor, "mapping.create", idempotency_key, [str(upload_id), contract], 201, write)


@router.get("/uploads/{upload_id}/mappings", response_model=MappingPage, operation_id="listMappings",
            response_model_exclude_unset=True)
def list_mappings(request: Request, tenant_id: UUID, upload_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        find_upload(conn, tenant_id, upload_id)
        rows = conn.execute(f"""
            SELECT {MAPPING_COLUMNS} FROM commerce_mappings
            WHERE tenant_id = %s AND upload_id = %s AND (%s::uuid IS NULL OR id > %s)
            ORDER BY id LIMIT %s
        """, (tenant_id, upload_id, cursor, cursor, limit + 1)).fetchall()
        return page(rows, limit, "id")


@router.get("/mappings/{mapping_id}", response_model=Mapping, operation_id="getMapping", response_model_exclude_unset=True)
def get_mapping(request: Request, tenant_id: UUID, mapping_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        return find_mapping(conn, tenant_id, mapping_id)


@router.post("/mappings/{mapping_id}/preview", response_model=Preview, operation_id="previewMapping")
def preview_mapping(request: Request, tenant_id: UUID, mapping_id: UUID, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        writable_actor(conn, request, tenant_id, csrf_token)
        mapping = Mapping.model_validate(find_mapping(conn, tenant_id, mapping_id))
        upload = find_upload(conn, tenant_id, mapping.upload_id)
    rows = mapping_preview(request, upload, mapping.source_mapping())
    return {"mapping_id": mapping.id, "mapping_sha256": mapping.mapping_sha256, "rows": rows,
            "warnings": sorted({code for row in rows for code in row["rule_codes"]})}


def queue_candidate(conn, tenant, actor, dataset_id, version_id, contract, mapping_ids, base_id):
    accepted = queue(conn, tenant, actor, "build_version", version_id)
    conn.execute("""
        INSERT INTO commerce_versions (id, tenant_id, dataset_id, base_version_id, build_job_id,
            source_mode, pipeline_version, metric_version, contract, created_by)
        VALUES (%s, %s, %s, %s, %s, 'replacement', %s, %s, %s, %s)
    """, (version_id, tenant, dataset_id, base_id, accepted["job_id"], PIPELINE_VERSION,
          METRIC_VERSION, Jsonb(contract), actor))
    for ordinal, row in enumerate(mapping_ids):
        conn.execute("""
            INSERT INTO commerce_version_sources (tenant_id, dataset_id, version_id, upload_id, mapping_id, ordinal)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (tenant, dataset_id, version_id, row["upload_id"], row["id"], ordinal))
    return accepted


@router.post("/datasets/{dataset_id}/versions", status_code=202, response_model=JobAccepted, operation_id="buildVersion")
def build_version(request: Request, tenant_id: UUID, dataset_id: UUID, body: VersionCreate,
                  idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = writable_actor(conn, request, tenant_id, csrf_token)
        contract = body.model_dump(mode="json")

        def write():
            dataset(conn, tenant_id, dataset_id, write=True)
            if body.source_mode != "replacement":
                raise Problem(422, "FEATURE_NOT_ENABLED", "This build supports replacement snapshots.")
            if body.base_version_id and not conn.execute("""
                SELECT id FROM commerce_versions WHERE tenant_id = %s AND dataset_id = %s AND id = %s
            """, (tenant_id, dataset_id, body.base_version_id)).fetchone():
                raise not_found()
            rows = conn.execute("""
                SELECT m.id, m.upload_id, m.sheet_name, m.semantic_rules
                FROM commerce_mappings m JOIN commerce_uploads u ON (u.tenant_id, u.id) = (m.tenant_id, m.upload_id)
                WHERE m.tenant_id = %s AND m.dataset_id = %s AND m.id = ANY(%s) AND u.status = 'profiled'
                ORDER BY array_position(%s::uuid[], m.id)
            """, (tenant_id, dataset_id, body.mapping_ids, body.mapping_ids)).fetchall()
            if len(rows) != len(body.mapping_ids):
                raise not_found()
            if (len({row["upload_id"] for row in rows}) != 1 or
                    len({row["sheet_name"] for row in rows}) != len(rows)):
                raise Problem(422, "INVALID_VERSION_SOURCES", "Select one mapping per sheet from a single upload.")
            version_id = uuid4()
            accepted = queue_candidate(conn, tenant_id, actor, dataset_id, version_id, contract, rows, body.base_version_id)
            audit(conn, request, tenant_id, actor, "version.build", "version", version_id)
            return accepted

        return idempotent(conn, tenant_id, actor, "version.build", idempotency_key,
                          [str(dataset_id), contract], 202, write, replay_flag=True)


@router.get("/datasets/{dataset_id}/versions", response_model=VersionPage, operation_id="listVersions")
def list_versions(request: Request, tenant_id: UUID, dataset_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        dataset(conn, tenant_id, dataset_id)
        rows = conn.execute(f"""
            SELECT {VERSION_COLUMNS} FROM commerce_versions
            WHERE tenant_id = %s AND dataset_id = %s AND (%s::uuid IS NULL OR id > %s)
            ORDER BY id LIMIT %s
        """, (tenant_id, dataset_id, cursor, cursor, limit + 1)).fetchall()
        return page(rows, limit, "id")


@router.get("/versions/{version_id}", response_model=Version, operation_id="getVersion")
def get_version(request: Request, tenant_id: UUID, version_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        row = conn.execute(f"""
            SELECT {VERSION_COLUMNS} FROM commerce_versions WHERE tenant_id = %s AND id = %s
        """, (tenant_id, version_id)).fetchone()
        if row is None:
            raise not_found()
        return row
