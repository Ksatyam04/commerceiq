"""Tenant-scoped review and atomic publication of verified immutable versions."""

from decimal import Decimal, DecimalException, localcontext
from uuid import UUID

from fastapi import APIRouter, Request

from .csv_source import SourceError
from .http_contract import CsrfHeader, IdempotencyKey, Limit, Problem, not_found, page
from .import_routes import VERSION_COLUMNS, dataset
from .ingest_contract import ReconciliationSummary, VersionDetail
from .parquet_artifact import PARQUET, verify_version_artifact
from .publication_contract import FindingPage, Publication, PublicationCreate, PublicationPage, Review, ReviewCreate, Severity
from .tenants import TENANT_PATH, WRITE_ROLES, audit, authorize_tenant, emit_tenant_event, idempotent

router = APIRouter(prefix=TENANT_PATH)
PUBLICATION_COLUMNS = "id, dataset_id, version_id, revision, reason, published_by, published_at"
REVIEW_COLUMNS = "id, finding_id, reason, reviewed_by, reviewed_at"
QUALITY_COUNTS = """
    SELECT count(*) FILTER (WHERE q.severity = 'error') AS blocking_findings,
           count(*) FILTER (WHERE q.severity = 'warning' AND r.id IS NULL) AS pending_warnings
    FROM commerce_quality_findings q LEFT JOIN commerce_quality_reviews r
    ON (r.tenant_id, r.version_id, r.finding_id) = (q.tenant_id, q.version_id, q.id)
    WHERE q.tenant_id = %s AND q.version_id = %s AND q.affected_rows > 0
"""


def find_version(conn, tenant, version_id):
    row = conn.execute(f"""
        SELECT {VERSION_COLUMNS}, tenant_id, artifact_key, manifest FROM commerce_versions
        WHERE tenant_id = %s AND id = %s
    """, (tenant, version_id)).fetchone()
    if row is None:
        raise not_found()
    return row


def reconciliation(version):
    try:
        manifest = version["manifest"]
        counts = manifest["reconciliation"]
        summary = ReconciliationSummary.model_validate({
            field: counts[field] for field in ReconciliationSummary.model_fields
        })
        source, excluded, unparseable = (version[key] for key in ("source_rows", "excluded_rows", "unparseable_rows"))
        accepted = summary.sale_rows + summary.return_rows
        with localcontext() as context:
            context.prec = 48
            amounts = [Decimal(getattr(summary, field)) for field in (
                "raw_signed_amount", "accepted_sales_amount", "accepted_returns_amount", "excluded_parseable_amount",
            )]
            if (min(summary.sale_rows, summary.return_rows, excluded, unparseable) < 0
                    or accepted != version["accepted_rows"]
                    or excluded != counts["excluded_rows"] or unparseable != counts["unparseable_rows"]
                    or source != accepted + excluded + unparseable
                    or source != counts["input_rows"] or source != manifest["files"][PARQUET]["rows"]
                    or not all(amount.is_finite() for amount in amounts)
                    or amounts[0] != sum(amounts[1:])
                    or Decimal(version["reconciliation_difference"]) != 0):
                raise ValueError("Invalid reconciliation")
        return summary
    except (KeyError, TypeError, ValueError, DecimalException) as exc:
        raise Problem(503, "ARTIFACT_UNAVAILABLE", "The version reconciliation failed integrity verification.") from exc


def verified_reconciliation(storage, version):
    try:
        verify_version_artifact(storage, version)
    except SourceError as exc:
        raise Problem(503, "ARTIFACT_UNAVAILABLE",
                      "The version files are unavailable or failed integrity verification.") from exc
    return reconciliation(version)


@router.get("/versions/{version_id}", response_model=VersionDetail, operation_id="getVersion")
def get_version(request: Request, tenant_id: UUID, version_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        version = find_version(conn, tenant_id, version_id)
        summary = (verified_reconciliation(request.app.state.storage, version)
                   if version["state"] in ("review", "ready") else None)
        counts = conn.execute(QUALITY_COUNTS, (tenant_id, version_id)).fetchone()
        was_published = conn.execute("""
            SELECT EXISTS (SELECT 1 FROM commerce_publications
            WHERE tenant_id = %s AND dataset_id = %s AND version_id = %s) AS present
        """, (tenant_id, version["dataset_id"], version_id)).fetchone()["present"]
        return {**{key: value for key, value in version.items() if key in VersionDetail.model_fields},
                **counts, "reconciliation": summary, "was_published": was_published}


@router.get("/versions/{version_id}/findings", response_model=FindingPage, operation_id="listFindings")
def list_findings(request: Request, tenant_id: UUID, version_id: UUID, cursor: UUID | None = None,
                  limit: Limit = 25, severity: Severity | None = None):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        find_version(conn, tenant_id, version_id)
        rows = conn.execute("""
            SELECT q.id, q.version_id, q.rule_code, q.severity, q.affected_rows, q.parseable_amount::text,
                   q.details->'affected_days' AS affected_days,
                   coalesce(q.details->'examples', '[]'::jsonb) AS examples,
                   r.id IS NOT NULL AS acknowledged,
                   CASE WHEN r.id IS NOT NULL THEN jsonb_build_object(
                     'id', r.id, 'finding_id', r.finding_id, 'reason', r.reason,
                     'reviewed_by', r.reviewed_by, 'reviewed_at', r.reviewed_at) END AS review
            FROM commerce_quality_findings q LEFT JOIN commerce_quality_reviews r
            ON (r.tenant_id, r.version_id, r.finding_id) = (q.tenant_id, q.version_id, q.id)
            WHERE q.tenant_id = %s AND q.version_id = %s AND (%s::text IS NULL OR q.severity = %s)
              AND (%s::uuid IS NULL OR q.id > %s)
            ORDER BY q.id LIMIT %s
        """, (tenant_id, version_id, severity, severity, cursor, cursor, limit + 1)).fetchall()
        for row in rows:
            row["message"] = row["rule_code"].replace("_", " ").capitalize()
        return page(rows, limit, "id")


@router.post("/versions/{version_id}/reviews", response_model=Review, status_code=201, operation_id="acknowledgeWarning")
def acknowledge_warning(request: Request, tenant_id: UUID, version_id: UUID, body: ReviewCreate,
                        idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)

        def write():
            version = conn.execute("""
                SELECT state FROM commerce_versions WHERE tenant_id = %s AND id = %s FOR UPDATE
            """, (tenant_id, version_id)).fetchone()
            finding = conn.execute("""
                SELECT severity, affected_rows FROM commerce_quality_findings
                WHERE tenant_id = %s AND version_id = %s AND id = %s
            """, (tenant_id, version_id, body.finding_id)).fetchone()
            if version is None or finding is None:
                raise not_found()
            if finding["severity"] != "warning" or not finding["affected_rows"]:
                raise Problem(409, "FINDING_NOT_REVIEWABLE", "Only warnings affecting source rows can be acknowledged.")
            if version["state"] != "review":
                raise Problem(409, "REVIEW_CLOSED", "This version is outside its quality review stage.")
            review = conn.execute(f"""
                INSERT INTO commerce_quality_reviews (tenant_id, version_id, finding_id, reason, reviewed_by)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, finding_id) DO NOTHING
                RETURNING {REVIEW_COLUMNS}
            """, (tenant_id, version_id, body.finding_id, body.reason, actor)).fetchone()
            if review is None:
                raise Problem(409, "WARNING_ALREADY_REVIEWED", "This warning already has a recorded acknowledgment.")
            audit(conn, request, tenant_id, actor, "quality.acknowledge", "quality_review", review["id"])
            return review

        return idempotent(conn, tenant_id, actor, "quality.acknowledge", idempotency_key,
                          {"version_id": str(version_id), **body.model_dump(mode="json")}, 201, write)


@router.get("/datasets/{dataset_id}/publications", response_model=PublicationPage, operation_id="listPublications")
def list_publications(request: Request, tenant_id: UUID, dataset_id: UUID, cursor: UUID | None = None,
                      limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        dataset(conn, tenant_id, dataset_id)
        before_revision = None
        if cursor:
            entry = conn.execute("""
                SELECT revision FROM commerce_publications WHERE tenant_id = %s AND dataset_id = %s AND id = %s
            """, (tenant_id, dataset_id, cursor)).fetchone()
            if entry is None:
                raise not_found()
            before_revision = entry["revision"]
        rows = conn.execute(f"""
            SELECT {PUBLICATION_COLUMNS} FROM commerce_publications
            WHERE tenant_id = %s AND dataset_id = %s AND (%s::integer IS NULL OR revision < %s)
            ORDER BY revision DESC LIMIT %s
        """, (tenant_id, dataset_id, before_revision, before_revision, limit + 1)).fetchall()
        return page(rows, limit, "id")


@router.post("/datasets/{dataset_id}/publications", response_model=Publication, status_code=201,
             operation_id="publishVersion")
def publish_version(request: Request, tenant_id: UUID, dataset_id: UUID, body: PublicationCreate,
                    idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=("owner",), csrf_token=csrf_token)

        def write():
            version = find_version(conn, tenant_id, body.version_id)
            if version["dataset_id"] != dataset_id:
                raise not_found()
            if version["state"] not in ("review", "ready"):
                raise Problem(409, "VERSION_NOT_READY", "Wait for a successful candidate build.")
            # Fingerprint the immutable files before taking the dataset and version row locks.
            verified_reconciliation(request.app.state.storage, version)
            target = conn.execute("""
                SELECT revision, archived, current_version_id FROM commerce_datasets
                WHERE tenant_id = %s AND id = %s FOR UPDATE
            """, (tenant_id, dataset_id)).fetchone()
            if target is None:
                raise not_found()
            if target["revision"] != body.expected_revision:
                raise Problem(409, "REVISION_CONFLICT", "The dataset revision changed. Refresh and try again.")
            if target["archived"]:
                raise Problem(409, "DATASET_ARCHIVED", "Restore the dataset before publishing.")
            if target["current_version_id"] == body.version_id:
                raise Problem(409, "ALREADY_CURRENT", "This version is already the current publication.")
            if target["revision"] == 2_147_483_647:
                raise Problem(409, "REVISION_LIMIT", "The dataset revision limit has been reached.")
            args = (tenant_id, body.version_id)
            locked = conn.execute("""
                SELECT state, manifest_sha256 FROM commerce_versions
                WHERE tenant_id = %s AND id = %s AND dataset_id = %s FOR UPDATE
            """, (*args, dataset_id)).fetchone()
            if (locked is None or locked["state"] not in ("review", "ready")
                    or locked["manifest_sha256"] != version["manifest_sha256"]):
                raise Problem(409, "VERSION_CHANGED", "The version changed during verification. Refresh and try again.")
            counts = conn.execute(QUALITY_COUNTS, args).fetchone()
            if counts["blocking_findings"] or counts["pending_warnings"]:
                raise Problem(409, "QUALITY_REVIEW_REQUIRED", "Resolve blocking findings and acknowledge pending warnings.")
            if locked["state"] == "review":
                conn.execute("""
                    UPDATE commerce_versions SET state = 'ready', ready_at = clock_timestamp()
                    WHERE tenant_id = %s AND id = %s
                """, args)
            revision = target["revision"] + 1
            publication = conn.execute(f"""
                INSERT INTO commerce_publications (tenant_id, dataset_id, version_id, revision, reason, published_by)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING {PUBLICATION_COLUMNS}
            """, (tenant_id, dataset_id, body.version_id, revision, body.reason, actor)).fetchone()
            changed = conn.execute("""
                UPDATE commerce_datasets SET current_version_id = %s, revision = %s
                WHERE tenant_id = %s AND id = %s AND revision = %s
            """, (body.version_id, revision, tenant_id, dataset_id, body.expected_revision)).rowcount
            if changed != 1:
                raise Problem(409, "REVISION_CONFLICT", "The dataset revision changed. Refresh and try again.")
            action = "version.rollback" if locked["state"] == "ready" else "version.publish"
            audit(conn, request, tenant_id, actor, action, "publication", publication["id"])
            emit_tenant_event(conn, tenant_id, "publication.updated", {
                "resource_id": str(publication["id"]), "dataset_id": str(dataset_id),
                "version_id": str(body.version_id), "revision": revision, "action": action,
            })
            return publication

        return idempotent(conn, tenant_id, actor, "version.publish", idempotency_key,
                          {"dataset_id": str(dataset_id), **body.model_dump(mode="json")}, 201, write)
