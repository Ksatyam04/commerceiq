"""Tenant-scoped scenario and task commands over PostgreSQL metadata."""

from decimal import Decimal, localcontext
from uuid import UUID

from fastapi import APIRouter, Request
from psycopg import errors, sql

from .decision_contract import (Scenario, ScenarioCreate, ScenarioPage, ScenarioPatch, ScenarioProjection,
                                Task, TaskCreate, TaskPage, TaskPatch)
from .forecast_routes import PredictionCursor, get_run, prediction_slice, verified_report
from .http_contract import CsrfHeader, IdempotencyKey, Limit, Problem, not_found, page
from .tenants import TENANT_PATH, WRITE_ROLES, audit, authorize_tenant, idempotent

router = APIRouter(prefix=TENANT_PATH)
SCENARIOS = "/datasets/{dataset_id}/scenarios"
SCENARIO = "/scenarios/{scenario_id}"
TASKS = SCENARIO + "/tasks"
SCENARIO_COLUMNS = ("id, dataset_id, version_id, experiment_id, title, observations, assumptions, "
                    "adjustment_pct::text AS adjustment_pct, limitations, status, revision, created_at")
TASK_COLUMNS = "id, scenario_id, title, assignee_id, due_date, status, outcome, revision"


def require_dataset(conn, tenant_id, dataset_id):
    if not conn.execute("SELECT 1 FROM commerce_datasets WHERE tenant_id = %s AND id = %s",
                        (tenant_id, dataset_id)).fetchone():
        raise not_found()


def scenario_row(conn, tenant_id, scenario_id, *, lock=False):
    row = conn.execute(f"""
        SELECT {SCENARIO_COLUMNS} FROM commerce_scenarios WHERE tenant_id = %s AND id = %s
    """ + (" FOR UPDATE" if lock else ""), (tenant_id, scenario_id)).fetchone()
    if not row:
        raise not_found()
    return row


def validate_experiment(conn, tenant_id, dataset_id, version_id, experiment_id, adjustment):
    experiment = None
    if experiment_id is not None:
        experiment = conn.execute("""
            SELECT kind, state, config->>'mode' AS mode FROM commerce_experiments
            WHERE (tenant_id, dataset_id, version_id, id) = (%s, %s, %s, %s)
        """, (tenant_id, dataset_id, version_id, experiment_id)).fetchone()
        if not experiment:
            raise not_found()
    if adjustment is not None and (
        not experiment or (experiment["kind"], experiment["state"], experiment["mode"]) != ("forecast", "ready", "forecast")
    ):
        raise Problem(422, "FORECAST_REQUIRED", "A percentage adjustment requires a ready forecast for this snapshot.")


def changes_for(row, body):
    if row["revision"] != body.expected_revision:
        raise Problem(409, "REVISION_CONFLICT", "The record was changed. Refresh and review the latest revision.")
    changes = body.model_dump(exclude_unset=True, exclude={"expected_revision"})
    if changes and row["revision"] == 2_147_483_647:
        raise Problem(409, "REVISION_LIMIT", "The revision limit has been reached.")
    return changes


def revise(conn, table, columns, tenant_id, row, changes):
    # Field names come from the two validated patch models.
    assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(field)) for field in changes)
    return conn.execute(sql.SQL("""
        UPDATE {} SET {}, revision = revision + 1, updated_at = clock_timestamp()
        WHERE tenant_id = %s AND id = %s
        RETURNING {}
    """).format(sql.Identifier(table), assignments, sql.SQL(columns)),
        (*changes.values(), tenant_id, row["id"])).fetchone()


@router.post(SCENARIOS, status_code=201, response_model=Scenario, operation_id="createScenario")
def create_scenario(request: Request, tenant_id: UUID, dataset_id: UUID, body: ScenarioCreate,
                    idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)

        def write():
            if not conn.execute("""
                SELECT 1 FROM commerce_versions
                WHERE (tenant_id, dataset_id, id) = (%s, %s, %s) AND state = 'ready'
            """, (tenant_id, dataset_id, body.version_id)).fetchone():
                raise not_found()
            validate_experiment(conn, tenant_id, dataset_id, body.version_id, body.experiment_id, body.adjustment_pct)
            row = conn.execute(f"""
                INSERT INTO commerce_scenarios (tenant_id, dataset_id, version_id, experiment_id, title, observations,
                                                 assumptions, adjustment_pct, limitations, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING {SCENARIO_COLUMNS}
            """, (tenant_id, dataset_id, body.version_id, body.experiment_id, body.title, body.observations,
                  body.assumptions, body.adjustment_pct, body.limitations, actor)).fetchone()
            audit(conn, request, tenant_id, actor, "scenario.create", "scenario", row["id"])
            return row

        payload = {**body.model_dump(mode="json"), "dataset_id": str(dataset_id)}
        if body.adjustment_pct is not None:
            payload["adjustment_pct"] = format(abs(body.adjustment_pct) if body.adjustment_pct.is_zero()
                                               else body.adjustment_pct, ".3f")
        return idempotent(conn, tenant_id, actor, "scenario.create", idempotency_key, payload, 201, write)


@router.get(SCENARIOS, response_model=ScenarioPage, operation_id="listScenarios")
def list_scenarios(request: Request, tenant_id: UUID, dataset_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        require_dataset(conn, tenant_id, dataset_id)
        rows = conn.execute(f"""
            SELECT {SCENARIO_COLUMNS} FROM commerce_scenarios
            WHERE tenant_id = %s AND dataset_id = %s AND (%s::uuid IS NULL OR id > %s)
            ORDER BY id LIMIT %s
        """, (tenant_id, dataset_id, cursor, cursor, limit + 1)).fetchall()
        return page(rows, limit, "id")


@router.get(SCENARIO, response_model=Scenario, operation_id="getScenario")
def get_scenario(request: Request, tenant_id: UUID, scenario_id: UUID):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        return scenario_row(conn, tenant_id, scenario_id)


@router.get(SCENARIO + "/projection", response_model=ScenarioProjection, operation_id="getScenarioProjection")
def get_scenario_projection(request: Request, tenant_id: UUID, scenario_id: UUID, limit: Limit = 25,
                            cursor: PredictionCursor = None):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        scenario = scenario_row(conn, tenant_id, scenario_id)
        if scenario["adjustment_pct"] is None:
            raise Problem(409, "PROJECTION_NOT_AVAILABLE", "This scenario has no saved forecast adjustment.")
        experiment_id = scenario["experiment_id"]
        validate_experiment(conn, tenant_id, scenario["dataset_id"], scenario["version_id"], experiment_id,
                            scenario["adjustment_pct"])
        run = get_run(conn, tenant_id, experiment_id)
    points = verified_report(request.app.state.storage, run)["points"]
    scope = [str(tenant_id), str(scenario_id), scenario["revision"], run["result"]["predictions_sha256"]]
    items, next_cursor = prediction_slice(request, scope, points, cursor, limit)
    comparison = []
    pct = scenario["adjustment_pct"]
    with localcontext() as ctx:
        ctx.prec = 60
        multiplier = 1 + Decimal(pct) / 100
        for point in items:
            baseline = Decimal(point["predicted_units"])
            adjusted = baseline * multiplier
            comparison.append({"product_id": point["product_id"], "date": point["date"],
                               "baseline_units": format(baseline, "f"), "adjusted_units": format(adjusted, "f"),
                               "difference_units": format(adjusted - baseline, "f")})
    return {"scenario_id": scenario_id, "revision": scenario["revision"], "version_id": scenario["version_id"],
            "experiment_id": experiment_id, "assumption": f"Assumption-based comparison. {pct}% adjustment.",
            "points": comparison, "next_cursor": next_cursor}


@router.patch(SCENARIO, response_model=Scenario, operation_id="patchScenario")
def patch_scenario(request: Request, tenant_id: UUID, scenario_id: UUID, body: ScenarioPatch,
                   csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)
        row = scenario_row(conn, tenant_id, scenario_id, lock=True)
        changes = changes_for(row, body)
        if not changes:
            return row
        if changes.get("adjustment_pct") is not None:
            validate_experiment(conn, tenant_id, row["dataset_id"], row["version_id"],
                                row["experiment_id"], changes["adjustment_pct"])
        row = revise(conn, "commerce_scenarios", SCENARIO_COLUMNS, tenant_id, row, changes)
        audit(conn, request, tenant_id, actor, "scenario.update", "scenario", scenario_id)
        return row


def check_assignment_error(exc):
    if exc.diag.constraint_name == "commerce_task_active_assignee":
        raise Problem(422, "ASSIGNEE_NOT_ACTIVE", "Select an active member of this workspace.") from None


@router.post(TASKS, status_code=201, response_model=Task, operation_id="createTask")
def create_task(request: Request, tenant_id: UUID, scenario_id: UUID, body: TaskCreate,
                idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)

        def write():
            scenario_row(conn, tenant_id, scenario_id)
            try:
                row = conn.execute(f"""
                    INSERT INTO commerce_tasks (tenant_id, scenario_id, title, assignee_id, due_date, created_by)
                    VALUES (%s, %s, %s, %s, %s, %s) RETURNING {TASK_COLUMNS}
                """, (tenant_id, scenario_id, body.title, body.assignee_id, body.due_date, actor)).fetchone()
            except errors.CheckViolation as exc:
                check_assignment_error(exc)
                raise
            audit(conn, request, tenant_id, actor, "task.create", "task", row["id"])
            return row

        payload = {**body.model_dump(mode="json"), "scenario_id": str(scenario_id)}
        return idempotent(conn, tenant_id, actor, "task.create", idempotency_key, payload, 201, write)


@router.get(TASKS, response_model=TaskPage, operation_id="listTasks")
def list_tasks(request: Request, tenant_id: UUID, scenario_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        scenario_row(conn, tenant_id, scenario_id)
        rows = conn.execute(f"""
            SELECT {TASK_COLUMNS} FROM commerce_tasks
            WHERE tenant_id = %s AND scenario_id = %s AND (%s::uuid IS NULL OR id > %s)
            ORDER BY id LIMIT %s
        """, (tenant_id, scenario_id, cursor, cursor, limit + 1)).fetchall()
        return page(rows, limit, "id")


@router.patch("/tasks/{task_id}", response_model=Task, operation_id="patchTask")
def patch_task(request: Request, tenant_id: UUID, task_id: UUID, body: TaskPatch, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=WRITE_ROLES, csrf_token=csrf_token)
        row = conn.execute(f"""
            SELECT {TASK_COLUMNS} FROM commerce_tasks WHERE tenant_id = %s AND id = %s FOR UPDATE
        """, (tenant_id, task_id)).fetchone()
        if not row:
            raise not_found()
        changes = changes_for(row, body)
        if not changes:
            return row
        status = changes.get("status", row["status"])
        outcome = changes.get("outcome", row["outcome"])
        if status == "done" and len("".join((outcome or "").split())) < 5:
            raise Problem(422, "OUTCOME_REQUIRED", "Record an outcome with at least five nonblank characters.")
        try:
            row = revise(conn, "commerce_tasks", TASK_COLUMNS, tenant_id, row, changes)
        except errors.CheckViolation as exc:
            check_assignment_error(exc)
            raise
        audit(conn, request, tenant_id, actor, "task.update", "task", task_id)
        return row
