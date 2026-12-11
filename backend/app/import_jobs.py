"""Tenant-scoped PostgreSQL job state, attempts and leases."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from .http_contract import not_found
from .tenants import emit_tenant_event

KINDS = ("profile_upload", "build_version", "forecast_baselines")
TERMINAL = ("succeeded", "failed", "cancelled", "dead_letter")
LEASE_SECONDS = 15


def detail(stage, processed_rows=None, total_rows=None, *, determinate=False):
    return {"stage": stage, "processed_rows": processed_rows, "total_rows": total_rows,
            "determinate": determinate}


def job_response(row):
    state = row["progress_detail"]
    return {"id": row["id"], "kind": row["kind"], "status": row["status"],
            "stage": state.get("stage", row["status"]),
            "progress": row["progress"] if state.get("determinate") else None,
            "processed_rows": state.get("processed_rows"), "total_rows": state.get("total_rows"),
            "attempt_count": row["attempt_count"], "error_code": row["error_code"],
            "updated_at": row["updated_at"]}


def get_job(conn, tenant_id, job_id, *, lock=False):
    row = conn.execute("""
        SELECT * FROM job_runs WHERE tenant_id = %s AND id = %s AND kind = ANY(%s)
    """ + (" FOR UPDATE" if lock else ""), (tenant_id, job_id, list(KINDS))).fetchone()
    if row is None:
        raise not_found()
    return row


def emit(conn, row):
    payload = job_response(row)
    emit_tenant_event(conn, row["tenant_id"], "job.updated", {
        "resource_id": str(payload["id"]), "stage": payload["stage"], "status": payload["status"],
        "processed_rows": payload["processed_rows"], "total_rows": payload["total_rows"],
    })


def queue(conn, tenant, actor, kind, resource_id):
    row = conn.execute("""
        INSERT INTO job_runs (tenant_id, kind, requested_by, payload, progress_detail)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
    """, (tenant, kind, actor, Jsonb({"resource_id": str(resource_id)}), Jsonb(detail("queued")))).fetchone()
    emit(conn, row)
    return {"job_id": row["id"], "resource_id": resource_id, "replayed": False}


def mark_domain_failed(conn, job):
    values = (job["tenant_id"], job["payload"]["resource_id"], job["id"])
    if job["kind"] == "profile_upload":
        conn.execute("""
            UPDATE commerce_uploads SET status = 'failed'
            WHERE tenant_id = %s AND id = %s AND profile_job_id = %s AND status = 'profiling'
        """, values)
    elif job["kind"] == "build_version":
        conn.execute("""
            UPDATE commerce_versions SET state = 'failed'
            WHERE tenant_id = %s AND id = %s AND build_job_id = %s AND state = 'building'
        """, values)
    else:
        conn.execute("""
            UPDATE commerce_experiments SET state = %s
            WHERE tenant_id = %s AND id = %s AND job_id = %s AND state = 'queued' AND kind = 'forecast'
        """, ("cancelled" if job["status"] == "cancelled" else "failed", *values))


def end_attempt(conn, job, outcome, error=None):
    conn.execute("""
        UPDATE job_attempts SET finished_at = clock_timestamp(), outcome = %s, error_code = %s
        WHERE tenant_id = %s AND job_id = %s AND lease_token = %s AND finished_at IS NULL
    """, (outcome, error, job["tenant_id"], job["id"], job["lease_token"]))


def reap(conn, tenant):
    expired = conn.execute("""
        SELECT * FROM job_runs WHERE tenant_id = %s AND status = 'running' AND kind = ANY(%s)
          AND lease_expires_at <= clock_timestamp()
        ORDER BY lease_expires_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
    """, (tenant, list(KINDS))).fetchone()
    if expired is None:
        return
    status, code = "queued", "LEASE_EXPIRED"
    if expired["cancel_requested_at"]:
        status, code = "cancelled", None
    elif expired["attempt_count"] >= expired["max_attempts"]:
        status, code = "dead_letter", "LEASE_EXHAUSTED"
    row = conn.execute("""
        UPDATE job_runs SET status = %s, error_code = %s, lease_token = NULL,
            lease_expires_at = NULL, available_at = clock_timestamp() +
            (power(2, attempt_count - 1) + random()) * interval '1 second',
            progress = 0, progress_detail = %s, updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s AND lease_token = %s RETURNING *
    """, (status, code, Jsonb(detail("lease_recovery" if status == "queued" else status)), tenant,
          expired["id"], expired["lease_token"])).fetchone()
    end_attempt(conn, expired, "lease_expired", "LEASE_EXPIRED")
    if status != "queued":
        mark_domain_failed(conn, row)
    emit(conn, row)


def claim(conn, tenant, worker_id):
    row = conn.execute("""
        WITH candidate AS (
            SELECT id FROM job_runs WHERE tenant_id = %s AND status = 'queued'
                AND kind = ANY(%s) AND available_at <= clock_timestamp()
            ORDER BY available_at, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE job_runs j SET status = 'running', attempt_count = attempt_count + 1,
            lease_token = %s, lease_expires_at = clock_timestamp() + %s * interval '1 second',
            progress = 0, progress_detail = %s, error_code = NULL, updated_at = clock_timestamp()
        FROM candidate WHERE j.tenant_id = %s AND j.id = candidate.id RETURNING j.*
    """, (tenant, list(KINDS), uuid4(), LEASE_SECONDS, Jsonb(detail("verifying_source")), tenant)).fetchone()
    if row:
        conn.execute("""
            INSERT INTO job_attempts (tenant_id, job_id, attempt_no, lease_token, worker_id)
            VALUES (%s, %s, %s, %s, %s)
        """, (tenant, row["id"], row["attempt_count"], row["lease_token"], worker_id))
        emit(conn, row)
    return row


class LeaseLost(Exception):
    pass


class JobCancelled(Exception):
    pass


def renew(conn, job):
    row = conn.execute("""
        UPDATE job_runs SET lease_expires_at = clock_timestamp() + %s * interval '1 second'
        WHERE tenant_id = %s AND id = %s AND lease_token = %s AND status = 'running'
          AND lease_expires_at > clock_timestamp() RETURNING cancel_requested_at
    """, (LEASE_SECONDS, job["tenant_id"], job["id"], job["lease_token"])).fetchone()
    if row is None:
        raise LeaseLost
    return bool(row["cancel_requested_at"])


def advance(conn, job, stage, processed=None, total=None):
    percent = (processed * 100 // total) if total and processed is not None else 0
    row = conn.execute("""
        UPDATE job_runs SET progress = %s, progress_detail = %s, updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s AND lease_token = %s AND status = 'running'
          AND lease_expires_at > clock_timestamp() RETURNING *
    """, (percent, Jsonb(detail(stage, processed, total, determinate=bool(total) and processed is not None)),
          job["tenant_id"], job["id"], job["lease_token"])).fetchone()
    if row is None:
        raise LeaseLost
    if row["cancel_requested_at"]:
        raise JobCancelled
    emit(conn, row)


def finish(conn, job, status, error=None, count=None, total=None, result=None):
    row = conn.execute("""
        UPDATE job_runs SET status = %s, error_code = %s, progress = %s, progress_detail = %s, result = %s,
            lease_token = NULL, lease_expires_at = NULL, updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s AND lease_token = %s AND status = 'running'
          AND lease_expires_at > clock_timestamp()
          AND (%s <> 'succeeded' OR cancel_requested_at IS NULL) RETURNING *
    """, (status, error, 100 if status == "succeeded" else 0,
          Jsonb(detail("complete" if status == "succeeded" else status, count, total,
                       determinate=status == "succeeded")), Jsonb(result) if result else None,
          job["tenant_id"], job["id"], job["lease_token"], status)).fetchone()
    if row is None:
        raise LeaseLost
    end_attempt(conn, job, status, error)
    if status != "succeeded":
        mark_domain_failed(conn, row)
    emit(conn, row)
