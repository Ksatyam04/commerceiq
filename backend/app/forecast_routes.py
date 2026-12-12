"""Authorized C07 API for runs, owner review and the private prediction report."""

import hmac
from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from psycopg.types.json import Jsonb

from . import forecast, forecast_exposure as exposure
from .analytics import cursor_key
from .auth import SESSION_COOKIE, cookie_token
from .csv_source import SourceError
from .forecast_contract import Experiment, ExperimentPage, ForecastCreate, Holdout, HoldoutCreate, PredictionPage
from .forecast_jobs import read_artifact
from .http_contract import CsrfHeader, IdempotencyKey, Limit, Problem, not_found, page
from .import_jobs import detail, emit, queue
from .ingest_contract import Coverage, JobAccepted
from .parquet_artifact import canonical_json
from .publication_routes import find_version
from .tenants import TENANT_PATH, WRITE_ROLES, audit, authorize_tenant, idempotent

router = APIRouter(prefix=TENANT_PATH)
RUNS = """
    SELECT e.*, j.status AS job_status FROM commerce_experiments e
    JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
    WHERE e.tenant_id = %s AND e.kind = 'forecast' AND j.kind = 'forecast_baselines'
"""
PredictionCursor = Annotated[str | None, Query(pattern=r"^[0-9]{1,4}\.[a-f0-9]{64}$")]


def ready_version(conn, tenant, version_id):
    version = find_version(conn, tenant, version_id)
    if version["state"] != "ready":
        raise not_found()
    return version


def run_response(row):
    result = row["result"] or {}
    fields = ("id", "version_id", "job_id", "kind", "evaluation_scope", "state", "code_revision", "created_at")
    response = {key: row[key] for key in fields}
    if response["state"] == "queued" and row["job_status"] == "running":
        response["state"] = "running"
    response["input"] = row["config"]["input"]
    for key in ("metrics", "eligibility_reasons", "warnings", "included_products", "excluded_products", "missing_dates"):
        response[key] = result.get(key, [])
    for key in ("selected_method", "selection_manifest_sha256", "predictions_sha256"):
        response[key] = result.get(key)
    return response


def get_run(conn, tenant, run_id):
    row = conn.execute(RUNS + " AND e.id = %s", (tenant, run_id)).fetchone()
    if row is None:
        raise not_found()
    return row


def holdout(conn, tenant, holdout_id, *, lock=False):
    row = conn.execute("""
        SELECT id, version_id, state, protocol_sha256, definition, consumed_at
        FROM commerce_holdouts WHERE tenant_id = %s AND id = %s AND kind = 'forecast'
    """ + (" FOR UPDATE" if lock else ""), (tenant, holdout_id)).fetchone()
    if row is None:
        raise not_found()
    return row


def holdout_response(row):
    return {**row, "definition": row["definition"]["input"]}


def verified_report(storage, run):
    try:
        return read_artifact(storage, run)
    except SourceError as exc:
        raise Problem(503, "FORECAST_ARTIFACT_UNAVAILABLE", "The saved predictions failed integrity verification.") from exc


def prediction_slice(request, scope, rows, cursor, limit):
    token = cookie_token(request, SESSION_COOKIE)
    offset = 0
    if cursor:
        position, signature = cursor.split(".")
        offset = int(position)
        if not hmac.compare_digest(signature, cursor_key(token, scope, offset)):
            raise Problem(422, "INVALID_PREDICTION_CURSOR", "Start again from the first prediction page.")
    end = offset + limit
    next_cursor = f"{end}.{cursor_key(token, scope, end)}" if end < len(rows) else None
    return rows[offset:end], next_cursor


def validate_setup(body, version):
    config = body.config
    if set(config.methods).difference(forecast.METHODS):
        raise Problem(422, "FEATURE_NOT_ENABLED", "Use the two supported baseline methods.")
    if (config.horizon_days != 7 or len(config.methods) != 2 or set(config.methods) != set(forecast.METHODS)
            or len(config.product_ids) != len(set(config.product_ids))):
        raise Problem(422, "INVALID_FORECAST_PROTOCOL", "Use both baselines, a seven-day horizon and unique products.")
    if len(canonical_json(config.product_ids)) > 256 * 1024:
        raise Problem(422, "FORECAST_SCOPE_LIMIT", "Select fewer products to keep the saved report within its byte limit.")
    origins = [day.toordinal() for day in config.development_cutoffs]
    if (len(origins) != 3 or [origins[1] - origins[0], origins[2] - origins[1]] != [7, 7]
            or origins[0] <= 27 or origins[-1] + 14 > date.max.toordinal()):
        raise Problem(422, "INVALID_FORECAST_PROTOCOL", "Supply three increasing cutoffs exactly seven days apart.")
    if config.calendar != Coverage.model_validate(version["coverage"]):
        raise Problem(422, "CALENDAR_MISMATCH", "Use the calendar frozen with the published version.")
    if config.mode == "forecast":
        if body.evaluation_scope != "exploratory" or body.holdout_id:
            raise Problem(422, "INVALID_FORECAST_PROTOCOL", "A forward projection uses exploratory scope without a holdout.")
        if (origins[-1] + 14 != config.calendar.complete_to.toordinal()
                or origins[-1] + 21 > date.max.toordinal()):
            raise Problem(422, "INVALID_FORECAST_PROTOCOL", "End the training window at the last complete day and allow seven future dates.")
    if body.holdout_id and body.evaluation_scope == "development":
        raise Problem(422, "INVALID_FORECAST_PROTOCOL", "Development runs use development horizons only.")
    declaration = body.external_exposure
    if declaration and declaration.status != "none_declared" and not declaration.notes:
        raise Problem(422, "EXPOSURE_NOTES_REQUIRED", "Explain known or uncertain external label access.")
    if body.evaluation_scope == "final":
        if not body.holdout_id or not declaration:
            raise Problem(422, "FINAL_REVIEW_REQUIRED", "Supply the reviewed holdout and external-exposure declaration.")
        if declaration.status != "none_declared":
            raise Problem(409, "HOLDOUT_EXPOSED", "Use exploratory scoring when external exposure is known or uncertain.")


def queue_run(conn, request, tenant, actor, version, body):
    validate_setup(body, version)
    config = body.config
    start, development_end, final_start, final_end = forecast.bounds(config.development_cutoffs)
    is_final = body.evaluation_scope == "final"
    frozen = None
    fit_calendar = config.calendar.complete_from <= start and final_end <= config.calendar.complete_to
    if body.holdout_id:
        exposure.gate(conn, tenant)
        locked = holdout(conn, tenant, body.holdout_id, lock=is_final)
        if locked["version_id"] != version["id"]:
            raise not_found()
        frozen = locked["definition"]["bundle"]
        if (frozen["config"] != config.model_dump(mode="json")
                or frozen["canonical_manifest_sha256"] != version["manifest_sha256"]
                or not forecast.supports_revision(frozen["code_revision"], config.mode)):
            raise Problem(409, "HOLDOUT_PROTOCOL_MISMATCH", "The request must use the exact frozen inputs and code revision.")
        if is_final and locked["state"] != "frozen":
            raise Problem(409, "HOLDOUT_CONSUMED", "This holdout already reserved its one final run.")

    products = ([product for product, volume in frozen["earliest_training_units"].items() if Decimal(volume) > 0]
                if frozen else config.product_ids)
    keys = []
    if fit_calendar:
        first = final_start if frozen else start
        last = final_end if frozen or config.mode == "forecast" else development_end
        keys = exposure.group_keys(products, first, last)
        exposure.lock_groups(conn, tenant, keys)
        if is_final:
            exposure.ensure_unexposed(conn, tenant, keys, first, last)

    experiment_id = uuid4()
    accepted = queue(conn, tenant, actor, "forecast_baselines", experiment_id)
    input_data = body.model_dump(mode="json")
    conn.execute("""
        INSERT INTO commerce_experiments
            (id, tenant_id, dataset_id, version_id, job_id, kind, evaluation_scope, holdout_id, config, code_revision, created_by)
        VALUES (%s, %s, %s, %s, %s, 'forecast', %s, %s, %s, %s, %s)
    """, (experiment_id, tenant, version["dataset_id"], version["id"], accepted["job_id"], body.evaluation_scope,
          body.holdout_id, Jsonb({"input": input_data, "mode": config.mode, "bundle": frozen}),
          frozen["code_revision"] if frozen else forecast.versions()["code_revision"], actor))
    if keys:
        provenance = {"version_id": str(version["id"]), "canonical_manifest_sha256": version["manifest_sha256"],
                      "source_sha256": version["manifest"]["source_sha256"],
                      "first_day": first.isoformat(), "last_day": last.isoformat()}
        kind = "final" if is_final else "inspection" if frozen else "development"
        exposure.record(conn, tenant, actor, accepted["job_id"], keys, kind, provenance,
                        forecast.checksum(frozen) if is_final else None)
    if is_final:
        conn.execute("""
            UPDATE commerce_holdouts SET state = 'consumed', consumed_at = clock_timestamp()
            WHERE tenant_id = %s AND id = %s
        """, (tenant, body.holdout_id))
    audit(conn, request, tenant, actor, "forecast.queue", "experiment", experiment_id)
    return accepted


def retry_forecast(conn, request, tenant, actor, job):
    run = get_run(conn, tenant, job["payload"]["resource_id"])
    body = ForecastCreate.model_validate(run["config"]["input"])
    if run["job_id"] != job["id"] or run["state"] not in ("failed", "cancelled"):
        raise Problem(409, "JOB_NOT_RETRYABLE", "The forecast cannot be retried.")
    if body.evaluation_scope != "final":
        return queue_run(conn, request, tenant, actor, ready_version(conn, tenant, run["version_id"]), body)
    authorize_tenant(conn, request, tenant, roles=("owner",), csrf_token=request.headers.get("X-CSRF-Token"))
    if job["attempt_count"] >= job["max_attempts"] or not forecast.supports_revision(run["code_revision"], body.config.mode):
        raise Problem(409, "JOB_NOT_RETRYABLE", "The frozen code or retry budget is unavailable.")
    conn.execute("""
        UPDATE commerce_experiments SET state = 'queued' WHERE tenant_id = %s AND id = %s
    """, (tenant, run["id"]))
    updated = conn.execute("""
        UPDATE job_runs SET status = 'queued', available_at = clock_timestamp(), progress = 0,
            progress_detail = %s, error_code = NULL, cancel_requested_at = NULL, updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s RETURNING *
    """, (Jsonb(detail("queued")), tenant, job["id"])).fetchone()
    emit(conn, updated)
    return {"job_id": job["id"], "resource_id": run["id"], "replayed": False}


@router.post("/versions/{version_id}/experiments", response_model=JobAccepted, status_code=202,
             operation_id="createExperiment")
def create_experiment(request: Request, tenant_id: UUID, version_id: UUID, body: ForecastCreate,
                      idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        roles = ("owner",) if body.evaluation_scope == "final" else WRITE_ROLES
        actor = authorize_tenant(conn, request, tenant_id, roles=roles, csrf_token=csrf_token)
        version = ready_version(conn, tenant_id, version_id)
        return idempotent(conn, tenant_id, actor, "forecast.queue", idempotency_key,
                          [str(version_id), body.model_dump(mode="json")], 202,
                          lambda: queue_run(conn, request, tenant_id, actor, version, body), replay_flag=True)


@router.post("/versions/{version_id}/holdouts", response_model=Holdout, status_code=201, operation_id="freezeHoldout")
def freeze_holdout(request: Request, tenant_id: UUID, version_id: UUID, body: HoldoutCreate,
                   idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=("owner",), csrf_token=csrf_token)
        version = ready_version(conn, tenant_id, version_id)

        def write():
            selection = conn.execute(RUNS + """
                AND e.version_id = %s AND e.state = 'ready' AND e.evaluation_scope = 'development'
                AND e.result->>'selection_manifest_sha256' = %s ORDER BY e.id LIMIT 1
            """, (tenant_id, version_id, body.selection_manifest_sha256)).fetchone()
            if selection is None:
                raise Problem(422, "DEVELOPMENT_SELECTION_REQUIRED", "Choose an existing completed development selection.")
            bundle = verified_report(request.app.state.storage, selection)["bundle"]
            if (forecast.checksum(bundle) != body.selection_manifest_sha256
                    or bundle["final_start"] != body.final_start.isoformat()
                    or bundle["final_end"] != body.final_end.isoformat()
                    or bundle["config"]["mode"] != "backtest"
                    or not forecast.supports_revision(bundle["code_revision"], "backtest")):
                raise Problem(409, "HOLDOUT_PROTOCOL_MISMATCH", "The dates and code must match the development selection.")
            record = conn.execute("""
                INSERT INTO commerce_holdouts (tenant_id, dataset_id, version_id, kind, final_start, final_end,
                                               protocol_sha256, definition)
                VALUES (%s, %s, %s, 'forecast', %s, %s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING id
            """, (tenant_id, version["dataset_id"], version_id, body.final_start, body.final_end,
                  body.selection_manifest_sha256, Jsonb({"input": body.model_dump(mode="json"), "bundle": bundle}))).fetchone()
            if record is None:
                raise Problem(409, "HOLDOUT_ALREADY_FROZEN", "A final protocol is already frozen for this snapshot and horizon.")
            audit(conn, request, tenant_id, actor, "forecast.freeze", "holdout", record["id"])
            return holdout_response(holdout(conn, tenant_id, record["id"]))

        return idempotent(conn, tenant_id, actor, "forecast.freeze", idempotency_key,
                          [str(version_id), body.model_dump(mode="json")], 201, write)


@router.get("/holdouts/{holdout_id}", response_model=Holdout, operation_id="getHoldout")
def get_holdout(request: Request, tenant_id: UUID, holdout_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        return holdout_response(holdout(conn, tenant_id, holdout_id))


@router.get("/versions/{version_id}/experiments", response_model=ExperimentPage, operation_id="listExperiments")
def list_experiments(request: Request, tenant_id: UUID, version_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        ready_version(conn, tenant_id, version_id)
        rows = conn.execute(RUNS + """
            AND e.version_id = %s AND (%s::uuid IS NULL OR e.id > %s) ORDER BY e.id LIMIT %s
        """, (tenant_id, version_id, cursor, cursor, limit + 1)).fetchall()
        return page([run_response(row) for row in rows], limit, "id")


@router.get("/experiments/{experiment_id}", response_model=Experiment, operation_id="getExperiment")
def get_experiment(request: Request, tenant_id: UUID, experiment_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        return run_response(get_run(conn, tenant_id, experiment_id))


@router.get("/experiments/{experiment_id}/predictions", response_model=PredictionPage, operation_id="getPredictions")
def get_predictions(request: Request, tenant_id: UUID, experiment_id: UUID, limit: Limit = 25,
                    cursor: PredictionCursor = None):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        run = get_run(conn, tenant_id, experiment_id)
    if run["state"] != "ready":
        raise Problem(409, "PREDICTIONS_NOT_READY", "This experiment has no completed predictions.")
    scope = [str(tenant_id), str(experiment_id), run["result"]["predictions_sha256"]]
    rows = verified_report(request.app.state.storage, run)["points"]
    items, next_cursor = prediction_slice(request, scope, rows, cursor, limit)
    return {"experiment_id": experiment_id, "items": items, "next_cursor": next_cursor}
