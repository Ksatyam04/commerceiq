"""Calendar eligibility, time-bounded baseline inputs and reproducible scoring."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext
from functools import cache
from hashlib import sha256
from pathlib import Path

from .analytics import snapshot
from .db import ROOT
from .parquet_artifact import canonical_json

METHODS = ("seasonal_naive_7", "trailing_mean_7")
PROTOCOL = "observed-sales-baselines-v1"
# C08 leaves C07 backtest inputs, scoring and reservation semantics intact.
PREVIOUS_BACKTEST_REVISION = "cf2b21181066a6213599d9facefb70fc7839790b838bf2d985371b3a06b0631c"
WEEK = timedelta(days=7)
ZERO = Decimal(0)
DAILY_SQL = (Path(__file__).with_name("sql") / "forecast_daily.sql").read_text(encoding="utf-8")


def checksum(value):
    return sha256(canonical_json(value).encode("ascii")).hexdigest()


@cache
def versions():
    paths = ("forecast.py", "forecast_contract.py", "forecast_jobs.py", "forecast_routes.py",
             "forecast_exposure.py", "analytics.py", "sql/forecast_daily.sql")
    source = {path: sha256((ROOT / "backend/app" / path).read_bytes()).hexdigest() for path in paths}
    return {
        "protocol_version": PROTOCOL, "code_revision": checksum(source),
        "dependency_lock_sha256": sha256((ROOT / "backend/requirements.lock").read_bytes()).hexdigest(),
    }


def supports_revision(revision, mode):
    return revision == versions()["code_revision"] or (
        mode == "backtest" and revision == PREVIOUS_BACKTEST_REVISION
    )


def days(start, end):
    return [date.fromordinal(number) for number in range(start.toordinal(), end.toordinal() + 1)]


def bounds(cutoffs):
    return (cutoffs[0] - timedelta(days=27), cutoffs[-1] + WEEK,
            cutoffs[-1] + timedelta(days=8), cutoffs[-1] + 2 * WEEK)


def coverage_reasons(start, end, calendar, observed):
    if start < calendar.complete_from or end > calendar.complete_to:
        return ["At least 56 complete days are required around the three cutoffs and final horizon."], []
    missing = set(calendar.unknown_dates)
    if calendar.missing_day_policy == "unknown":
        missing.update(day for day in days(start, end) if day not in observed)
    missing = sorted(day.isoformat() for day in missing if start <= day <= end)
    return (["Observation windows contain unknown or partial days."] if missing else []), missing


def observations(storage, version, config, *, final=False):
    start, development_end, _, end = bounds(config.development_cutoffs)
    calendar = config.calendar
    if start < calendar.complete_from or end > calendar.complete_to:
        reasons, missing = coverage_reasons(start, end, calendar, set())
        return {}, reasons, missing
    with snapshot(storage, version) as (conn, path, _manifest):
        # Coverage is dataset-wide and can be supported by any dated source row.
        # This query sees presence only, including for the locked horizon.
        observed = set()
        if calendar.missing_day_policy == "unknown":
            observed = {day for (day,) in conn.execute("""
                SELECT DISTINCT CAST(event_local AS DATE) AS day FROM read_parquet($1)
                WHERE event_local >= $2::DATE AND CAST(event_local AS DATE) <= $3::DATE
            """, [path, start, end]).fetchall()}
        reasons, missing = coverage_reasons(start, end, calendar, observed)
        if reasons:
            return {}, reasons, missing
        query_start = development_end - timedelta(days=6) if final else start
        rows = conn.execute(DAILY_SQL, [path, query_start, end if final or config.mode == "forecast" else development_end,
                                       config.product_ids, config.country]).fetchall()
    return {(product, day): units for product, day, units in rows}, [], []


def eligible_products(actuals, products, start, cutoff):
    with localcontext() as ctx:
        ctx.prec = 60
        return {product: sum((actuals.get((product, day), ZERO) for day in days(start, cutoff)), ZERO)
                for product in sorted(products)}


def rounded_ratio(numerator, denominator):
    return (numerator / denominator).quantize(Decimal("0.0000000001"))


def signed_error(point):
    return Decimal(point["predicted_units"]) - Decimal(point["actual_units"])


def predict(training, horizon, method):
    """Only the seven cutoff observations enter either baseline."""
    if method == METHODS[0]:
        return [training[index % 7] for index in range(horizon)]
    with localcontext() as ctx:
        ctx.prec = 60
        return [rounded_ratio(sum(training), Decimal(7))] * horizon


def points(actuals, products, cutoffs):
    output = []
    for cutoff in cutoffs:
        for product in products:
            training = [actuals.get((product, day), ZERO) for day in days(cutoff - timedelta(days=6), cutoff)]
            for method in METHODS:
                for step, value in enumerate(predict(training, 7, method), start=1):
                    day = cutoff + timedelta(days=step)
                    output.append({
                        "product_id": product, "date": day.isoformat(), "cutoff": cutoff.isoformat(),
                        "method": method, "actual_units": format(actuals.get((product, day), ZERO), "f"),
                        "predicted_units": format(value, "f"), "horizon_step": step,
                    })
    return output


def projection_points(actuals, products, cutoff, method):
    output = []
    for product in products:
        training = [actuals.get((product, day), ZERO) for day in days(cutoff - timedelta(days=6), cutoff)]
        for step, value in enumerate(predict(training, 7, method), start=1):
            output.append({"product_id": product, "date": (cutoff + timedelta(days=step)).isoformat(),
                           "cutoff": cutoff.isoformat(), "method": method, "actual_units": None,
                           "predicted_units": format(value, "f"), "horizon_step": step})
    return output


def metrics(method, rows, suffix=""):
    with localcontext() as ctx:
        ctx.prec = 60
        actual = [Decimal(row["actual_units"]) for row in rows]
        errors = [signed_error(row) for row in rows]
        err, volume = sum(map(abs, errors)), sum(map(abs, actual))
        values = (
            ("mae", err, len(rows), None),
            ("wape", err, volume, "zero_actual_denominator"),
            ("bias", sum(errors), len(rows), None),
        )
        return [{"method": method, "metric": metric + suffix,
                 "value": format(rounded_ratio(Decimal(num), Decimal(denom)), "f") if denom else None,
                 "support": len(rows), "undefined_reason": reason if not denom else None}
                for metric, num, denom, reason in values]


def score(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["method"], row["product_id"])].append(row)
    summary, diagnostics, totals = [], {}, {}
    with localcontext() as ctx:
        ctx.prec = 60
        for method in METHODS:
            cohort = [row for row in rows if row["method"] == method]
            summary.extend(metrics(method, cohort))
            for key in sorted({row["cutoff"] for row in cohort}):
                summary.extend(metrics(method, [row for row in cohort if row["cutoff"] == key], f"/cutoff/{key}"))
            for step in range(1, 8):
                summary.extend(metrics(method, [row for row in cohort if row["horizon_step"] == step], f"/step/{step}"))
            product_rows = {product: records for (name, product), records in grouped.items() if name == method}
            per_product = {product: metrics(method, records) for product, records in product_rows.items()}
            unweighted = sum(sum(abs(signed_error(row)) for row in records) / len(records)
                             for records in product_rows.values())
            summary.append({"method": method, "metric": "unweighted_product_mae",
                            "value": format(rounded_ratio(unweighted, Decimal(len(per_product))), "f"),
                            "support": len(per_product), "undefined_reason": None})
            errors = sorted(((abs(signed_error(row)), index)
                             for index, row in enumerate(rows) if row["method"] == method), reverse=True)
            totals[method] = sum(err for err, _ in errors)
            diagnostics[method] = {"by_product": per_product, "largest_error_point_indexes": [i for _, i in errors[:3]]}
    # Both methods see the same labels and support. Their global WAPE/MAE rank
    # is the exact absolute-error rank, including when WAPE is undefined.
    return summary, diagnostics, min(METHODS, key=totals.__getitem__)
