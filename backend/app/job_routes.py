"""Authorized job commands and reconnectable tenant event stream."""

import asyncio
import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from .http_contract import CsrfHeader, IdempotencyKey, Problem
from .import_jobs import TERMINAL, detail, emit, get_job, job_response, mark_domain_failed, queue
from .import_routes import dataset, queue_candidate
from .ingest_contract import Job, JobAccepted
from .tenants import TENANT_PATH, WRITE_ROLES, audit, authorize_tenant, idempotent
from psycopg.types.json import Jsonb

router = APIRouter(prefix=TENANT_PATH)


@router.get("/jobs/{job_id}", response_model=Job, operation_id="getJob")
def read_job(request: Request, tenant_id: UUID, job_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        return job_response(get_job(conn, tenant_id, job_id))


def control_job(conn, request, tenant, job_id, csrf):
    actor = authorize_tenant(conn, request, tenant, roles=WRITE_ROLES, csrf_token=csrf)
    job = get_job(conn, tenant, job_id, lock=True)
    active_role = conn.execute("""
        SELECT role FROM memberships WHERE tenant_id = %s AND user_id = %s AND active
    """, (tenant, actor)).fetchone()["role"]
    if job["requested_by"] != actor and active_role != "owner":
        raise Problem(403, "ROLE_FORBIDDEN", "Only the requesting editor or an owner can manage this job.")
    return actor, job


@router.post("/jobs/{job_id}/cancel", response_model=Job, operation_id="cancelJob")
def cancel_job(request: Request, tenant_id: UUID, job_id: UUID, idempotency_key: IdempotencyKey,
               csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor, job = control_job(conn, request, tenant_id, job_id, csrf_token)

        def write():
            if job["status"] in TERMINAL or job["cancel_requested_at"]:
                return job_response(job)
            queued = job["status"] == "queued"
            row = conn.execute("""
                UPDATE job_runs SET cancel_requested_at = clock_timestamp(),
                    status = CASE WHEN %s THEN 'cancelled' ELSE status END,
                    progress_detail = CASE WHEN %s THEN %s ELSE progress_detail END,
                    error_code = NULL, updated_at = clock_timestamp()
                WHERE tenant_id = %s AND id = %s RETURNING *
            """, (queued, queued, Jsonb(detail("cancelled")), tenant_id, job_id)).fetchone()
            if queued:
                mark_domain_failed(conn, row)
            emit(conn, row)
            audit(conn, request, tenant_id, actor, "job.cancel", "job", job_id)
            return job_response(row)

        return idempotent(conn, tenant_id, actor, "job.cancel", idempotency_key, str(job_id), 200, write)


def retry_resource(conn, request, tenant, actor, job):
    resource = job["payload"]["resource_id"]
    if job["kind"] == "profile_upload":
        row = conn.execute("""
            SELECT id, dataset_id FROM commerce_uploads
            WHERE tenant_id = %s AND id = %s AND profile_job_id = %s AND status = 'failed'
            FOR UPDATE
        """, (tenant, resource, job["id"])).fetchone()
        if row:
            dataset(conn, tenant, row["dataset_id"], write=True)
            accepted = queue(conn, tenant, actor, job["kind"], row["id"])
            conn.execute("""
                UPDATE commerce_uploads SET status = 'profiling', profile_job_id = %s
                WHERE tenant_id = %s AND id = %s
            """, (accepted["job_id"], tenant, row["id"]))
            return accepted
    elif job["kind"] == "build_version":
        failed = conn.execute("""
            SELECT dataset_id, contract, base_version_id FROM commerce_versions
            WHERE tenant_id = %s AND id = %s AND build_job_id = %s AND state = 'failed'
        """, (tenant, resource, job["id"])).fetchone()
        if failed:
            dataset(conn, tenant, failed["dataset_id"], write=True)
            inputs = conn.execute("""
                SELECT upload_id, mapping_id AS id FROM commerce_version_sources
                WHERE tenant_id = %s AND version_id = %s ORDER BY ordinal
            """, (tenant, resource)).fetchall()
            return queue_candidate(conn, tenant, actor, failed["dataset_id"], uuid4(),
                                   failed["contract"], inputs, failed["base_version_id"])
    else:
        from .forecast_routes import retry_forecast
        return retry_forecast(conn, request, tenant, actor, job)
    raise Problem(409, "JOB_NOT_RETRYABLE", "The job inputs no longer support a retry.")


@router.post("/jobs/{job_id}/retry", status_code=202, response_model=JobAccepted, operation_id="retryJob")
def retry_job(request: Request, tenant_id: UUID, job_id: UUID, idempotency_key: IdempotencyKey,
              csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor, job = control_job(conn, request, tenant_id, job_id, csrf_token)

        def write():
            if job["status"] not in ("cancelled", "failed", "dead_letter"):
                raise Problem(409, "JOB_NOT_RETRYABLE", "Only terminal failed or cancelled jobs can be retried.")
            accepted = retry_resource(conn, request, tenant_id, actor, job)
            audit(conn, request, tenant_id, actor, "job.retry", "job", accepted["job_id"])
            return accepted

        return idempotent(conn, tenant_id, actor, "job.retry", idempotency_key, str(job_id), 202, write, replay_flag=True)


def event_batch(request, tenant, cursor, *, initial=False):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant)
        if initial:
            bounds = conn.execute("""
                SELECT min(id) AS oldest, coalesce(max(id), 0) AS latest
                FROM tenant_events WHERE tenant_id = %s
            """, (tenant,)).fetchone()
            if cursor is None:
                return bounds["latest"], False
            stale = cursor != 0 and (cursor > bounds["latest"] or
                                     bounds["oldest"] is None or cursor < bounds["oldest"])
            return (bounds["latest"] if stale else cursor), stale
        return conn.execute("""
            SELECT id, topic, payload, created_at FROM tenant_events
            WHERE tenant_id = %s AND id > %s ORDER BY id LIMIT 100
        """, (tenant, cursor)).fetchall()


@router.get("/events", operation_id="streamTenantEvents", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
async def tenant_events(request: Request, tenant_id: UUID,
                        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", pattern=r"^[0-9]+$",
                                                                     max_length=19)] = None):
    after = int(last_event_id) if last_event_id is not None else None
    if after is not None and after > 2**63 - 1:
        raise Problem(422, "INVALID_EVENT_CURSOR", "The event cursor is outside the supported range.")
    cursor, stale = await run_in_threadpool(event_batch, request, tenant_id, after, initial=True)

    async def stream():
        nonlocal cursor
        if stale:
            yield f"id: {cursor}\nevent: resync_required\ndata: {{}}\n\n"
        else:
            yield ": connected\n\n"
        while not await request.is_disconnected():
            try:
                rows = await run_in_threadpool(event_batch, request, tenant_id, cursor)
            except Problem:
                return
            for row in rows:
                cursor = row["id"]
                payload = {**row["payload"], "timestamp": row["created_at"].isoformat()}
                yield f"id: {cursor}\nevent: {row['topic']}\ndata: {json.dumps(payload)}\n\n"
            if len(rows) < 100:
                if not rows:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })
