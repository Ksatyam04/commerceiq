"""Run authorized forecasting jobs and publish checksum-verified private results."""

import json
import os
import platform
import shutil
from decimal import Decimal
from hashlib import sha256
from time import perf_counter

from psycopg.types.json import Jsonb

from . import forecast
from .csv_source import SourceError
from .forecast_contract import ForecastConfig
from .http_contract import Problem
from .import_files import private_path
from .import_jobs import finish
from .parquet_artifact import canonical_json
from .publication_routes import find_version

PREDICTIONS = "predictions.json"
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024


def artifact_key(tenant, experiment):
    return f"commerce/{tenant}/experiments/{experiment}"


def read_artifact(storage, run):
    if run["artifact_key"] != artifact_key(run["tenant_id"], run["id"]):
        raise SourceError("forecast_artifact_unavailable")
    try:
        with private_path(storage, f"{run['artifact_key']}/{PREDICTIONS}").open("rb") as stream:
            raw = stream.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw) > MAX_ARTIFACT_BYTES or sha256(raw).hexdigest() != run["result"]["predictions_sha256"]:
            raise SourceError("forecast_artifact_unavailable")
        return json.loads(raw)
    except (OSError, ValueError, KeyError) as exc:
        raise SourceError("forecast_artifact_unavailable") from exc


def save_outcome(conn, job, experiment_id, state, summary, key, count):
    finish(conn, job, "succeeded", count=count, total=count or None,
           result={"experiment_id": experiment_id, "state": state})
    changed = conn.execute("""
        UPDATE commerce_experiments SET state = %s, result = %s, artifact_key = %s
        WHERE tenant_id = %s AND id = %s AND job_id = %s AND state = 'queued'
    """, (state, Jsonb(summary), key, job["tenant_id"], experiment_id, job["id"])).rowcount
    if changed != 1:
        raise SourceError("forecast_input_unavailable")


def check_final_reservation(conn, job, run):
    from .forecast_exposure import FAMILY, group_keys
    from datetime import date
    bundle = run["config"]["bundle"]
    if not bundle:
        raise SourceError("forecast_reservation_unavailable")
    products = [p for p, units in bundle["earliest_training_units"].items() if Decimal(units) > 0]
    keys = group_keys(products, date.fromisoformat(bundle["final_start"]), date.fromisoformat(bundle["final_end"]))
    found = conn.execute("""
        SELECT count(*) AS count FROM commerce_evaluation_exposures x
        JOIN commerce_holdouts h ON h.tenant_id = x.tenant_id AND h.id = %s
        WHERE x.tenant_id = %s AND x.job_id = %s AND x.source_family_key = %s AND x.exposure_kind = 'final'
          AND x.evaluation_bundle_sha256 = %s AND x.canonical_group_sha256 = ANY(%s::bpchar[])
          AND h.state = 'consumed' AND h.protocol_sha256 = x.evaluation_bundle_sha256
    """, (run["holdout_id"], job["tenant_id"], job["id"], FAMILY, forecast.checksum(bundle), keys)).fetchone()["count"]
    if not keys or found != len(keys):
        raise SourceError("forecast_reservation_unavailable")


def run_forecast(worker, job, checkpoint):
    start_time = perf_counter()
    tenant, experiment_id = job["tenant_id"], job["payload"]["resource_id"]
    with worker.transaction(job) as conn:
        run = conn.execute("""
            SELECT * FROM commerce_experiments
            WHERE tenant_id = %s AND id = %s AND job_id = %s AND state = 'queued' AND kind = 'forecast'
        """, (tenant, experiment_id, job["id"])).fetchone()
        if run is None:
            raise SourceError("forecast_input_unavailable")
        if run["evaluation_scope"] == "final":
            check_final_reservation(conn, job, run)
        version = find_version(conn, tenant, run["version_id"])
    config = ForecastConfig.model_validate(run["config"]["input"]["config"])
    if version["state"] != "ready" or not forecast.supports_revision(run["code_revision"], config.mode):
        raise SourceError("forecast_revision_unavailable")
    projection = config.mode == "forecast"
    frozen = run["config"].get("bundle")
    checkpoint("checking_observation_calendar")
    try:
        actuals, reasons, missing = forecast.observations(worker.storage, version, config, final=bool(frozen))
    except Problem as exc:
        raise SourceError(exc.code.lower()) from exc

    start, development_end, final_start, final_end = forecast.bounds(config.development_cutoffs)
    volumes = frozen["earliest_training_units"] if frozen else {}
    if not reasons and not frozen:
        volumes = {key: format(units, "f") for key, units in forecast.eligible_products(
            actuals, config.product_ids, start, config.development_cutoffs[0]).items()}
    products = [p for p in sorted(volumes) if not reasons and Decimal(volumes[p]) > 0]
    excluded = sorted(set(config.product_ids).difference(products)) if not reasons else []
    if not reasons and not products:
        reasons.append("No requested product has positive sold units in the first 28 training days.")

    warnings = ["Targets measure observed positive sold units. Inventory and stockout exposure are unknown."]
    if version["manifest"]["timezone_name"] is None:
        warnings.append("Timezone is unknown. The calendar uses source-local dates.")
    if frozen:
        warnings.append("Locked historical evaluation. Business-source aliases and external label access are unverified."
                        if run["evaluation_scope"] == "final" else
                        "Exploratory scoring of frozen dates. These scores carry no independent final claim.")
    if projection:
        warnings.append("Errors describe historical development windows. Future dates have no observed values.")
    outcome = {"eligibility_reasons": reasons, "missing_dates": missing, "warnings": warnings,
               "included_products": products, "excluded_products": excluded}
    if reasons:
        with worker.transaction(job) as conn:
            save_outcome(conn, job, experiment_id, "ineligible", outcome, None, 0)
        return

    checkpoint("evaluating_baselines")
    rows = forecast.points(actuals, products, [development_end] if frozen else config.development_cutoffs)
    metrics, diagnostics, selection = forecast.score(rows)
    bundle = frozen or {
        **forecast.versions(), "code_revision": run["code_revision"],
        "version_id": str(version["id"]), "canonical_manifest_sha256": version["manifest_sha256"],
        "pipeline_version": version["pipeline_version"], "metric_version": version["metric_version"],
        "source_sha256": version["manifest"]["source_sha256"], "source_alias_resolution": "unverified_tenant_date_fence",
        "config": config.model_dump(mode="json"), "earliest_training_units": volumes,
        "selected_method": selection, "final_start": final_start.isoformat(), "final_end": final_end.isoformat(),
        "activity_rule": "positive_units_in_first_28_days", "rounding": "half_even_10_decimal_places",
        "tie_break": forecast.METHODS[0], "target": "positive_observed_sold_units",
    }
    outcome.update(metrics=metrics, selected_method=bundle["selected_method"],
                   selection_manifest_sha256=None if projection else forecast.checksum(bundle))
    artifact = {
        "experiment_id": experiment_id, "bundle": bundle, "input": run["config"]["input"],
        "metrics": metrics, "diagnostics": diagnostics, "points": rows,
    }
    if projection:
        del bundle["final_start"], bundle["final_end"]
        bundle["projection_cutoff"] = final_end.isoformat()
        artifact["development_points"] = rows
        rows = forecast.projection_points(actuals, products, final_end, selection)
        artifact["points"] = rows
    payload = canonical_json(artifact).encode("ascii") + b"\n"
    if len(payload) > MAX_ARTIFACT_BYTES:
        raise SourceError("forecast_artifact_limit")
    digest = sha256(payload).hexdigest()
    outcome.update(predictions_sha256=digest, bundle=bundle, runtime_ms=round((perf_counter() - start_time) * 1000),
                   hardware={"system": platform.system(), "machine": platform.machine(),
                             "logical_cpu_count": os.cpu_count()})
    key = artifact_key(tenant, experiment_id)
    final = private_path(worker.storage, key)
    stage = private_path(worker.storage, f"commerce/{tenant}/staging/{job['id']}/{job['lease_token']}")
    try:
        stage.mkdir(parents=True)
        with (stage / PREDICTIONS).open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        checkpoint("saving_forecast", len(rows), len(rows))
        final.parent.mkdir(parents=True, exist_ok=True)
        with worker.transaction(job) as conn:
            save_outcome(conn, job, experiment_id, "ready", outcome, key, len(rows))
            if final.exists():
                read_artifact(worker.storage, {**run, "artifact_key": key, "result": outcome})
            else:
                stage.rename(final)
    finally:
        if stage.is_dir():
            shutil.rmtree(stage)
