"""Synthetic end-to-end C07 tests using published Parquet and the native job worker."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

from psycopg import errors

from backend.app.db import ROOT, Settings, forecasting_ready
from backend.app.forecast import METHODS, predict
from backend.app.import_worker import Worker, scoped
from backend.app.migrations import FORECASTING, apply_forecasting, checksum
from backend.integration import test_c04 as publication
from backend.integration.c03_runtime import connect_fixture

FIRST = date(2026, 3, 1)


def day(offset):
    return (FIRST + timedelta(days=offset)).isoformat()


def series(*, final_boost=0, zero_development=False, gap=None, renamed=False, length=56):
    product = "renamed" if renamed else "P"
    lines = ["Receipt,Product,Day,Count,Rate"]
    for offset in range(length):
        if offset == gap:
            continue
        units = 1 + offset % 7 + (final_boost if offset >= 49 else 0)
        if not zero_development or not 28 <= offset <= 48:
            lines.append(f"S{offset},{product},{day(offset)},{units},1")
        # A return proves dataset-wide coverage without adding positive sold units.
        lines.append(f"R{offset},{product},{day(offset)},-1,1")
        if offset >= 49:
            lines.append(f"L{offset},late,{day(offset)},1,1")
    return ("\n".join(lines) + "\n").encode()


def worker_once(schema, storage):
    connection = partial(connect_fixture, Settings.local().database_url, schema)
    if not Worker(connection, Path(storage)).run_once():
        raise SystemExit("No work was available in the disposable fixture schema.")


class NativeForecasting(publication.PublicationFixture):
    require_forecasting = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        apply_forecasting(cls.configuration, cls.schema)
        apply_forecasting(cls.configuration, cls.schema)

    def setUp(self):
        super().setUp()
        self.coverage = {"complete_from": day(0), "complete_to": day(55), "unknown_dates": [],
                         "missing_day_policy": "unknown", "assertion": "Complete synthetic source observation calendar."}

    def snapshot(self, data, revision=0, coverage=None):
        version = self.build(self.profile_and_map(data), coverage or self.coverage)
        self.acknowledge_all(version)
        self.accepted(self.publish(version, revision), 201)
        return version

    def body(self, coverage=None, product="P", **changes):
        return {"kind": "forecast", "evaluation_scope": "development", "holdout_id": None,
                "config": {"mode": "backtest", "product_ids": [product, "late"], "country": None, "horizon_days": 7,
                           "development_cutoffs": [day(i) for i in (27, 34, 41)], "methods": list(METHODS),
                           "calendar": coverage or self.coverage,
                           "selection_rule": "lowest_development_global_wape_then_mae", "random_seed": 0}, **changes}

    def run_path(self, run):
        return f"{self.prefix}/experiments/{run}"

    def submit(self, version, payload=None, *, client=None, key=None):
        return self.post(client or self.owner, self.version_path(version) + "/experiments", payload or self.body(), key=key)

    def complete(self, accepted, *, separate_worker=False):
        if separate_worker:
            process = get_context("spawn").Process(target=worker_once, args=(self.schema, self.storage))
            process.start()
            try:
                process.join(45)
                self.assertEqual(process.exitcode, 0)
            finally:
                if process.is_alive():
                    process.terminate()
                    process.join()
                process.close()
        else:
            self.assertTrue(self.run_job())
        job = self.job(accepted["job_id"])
        self.assertEqual(job["status"], "succeeded", (job["stage"], job["error_code"]))
        return self.accepted(self.owner.get(self.run_path(accepted["resource_id"])), 200)

    def development(self, version, payload=None):
        return self.complete(self.accepted(self.submit(version, payload), 202))

    def freeze(self, version, report, *, client=None, changes=None):
        return self.post(client or self.owner, self.version_path(version) + "/holdouts", {
            "kind": "forecast", "selection_manifest_sha256": report["selection_manifest_sha256"],
            "final_start": day(49), "final_end": day(55), "protocol_notes": "Reviewed synthetic temporal protocol.",
            **(changes or {}),
        })

    def prediction_artifact(self, report):
        return self.storage / "commerce" / self.tenant_id / "experiments" / report["id"] / "predictions.json"

    def verified_points(self, report):
        payload = self.prediction_artifact(report).read_bytes()
        self.assertEqual(sha256(payload).hexdigest(), report["predictions_sha256"])
        artifact = json.loads(payload)
        path = self.run_path(report["id"]) + "/predictions"
        points, cursor = [], None
        while True:
            response = self.accepted(self.owner.get(path, params={"limit": 11, **({"cursor": cursor} if cursor else {})}), 200)
            points.extend(response["items"])
            cursor = response["next_cursor"]
            if not cursor:
                break
        self.assertEqual(points, artifact["points"])
        self.assertEqual(report["metrics"], artifact["metrics"])
        for method in METHODS:
            actual = [Decimal(p["actual_units"]) for p in points if p["method"] == method]
            predicted = [Decimal(p["predicted_units"]) for p in points if p["method"] == method]
            errors = [p - a for p, a in zip(predicted, actual)]
            reported = {m["metric"]: m for m in report["metrics"] if m["method"] == method}
            self.assertEqual(reported["mae"]["support"], len(actual))
            self.assertAlmostEqual(Decimal(reported["mae"]["value"]), sum(map(abs, errors)) / len(actual), places=9)
            self.assertAlmostEqual(Decimal(reported["bias"]["value"]), sum(errors) / len(actual), places=9)
            if sum(actual):
                self.assertAlmostEqual(Decimal(reported["wape"]["value"]), sum(map(abs, errors)) / sum(actual), places=9)
            else:
                self.assertIsNone(reported["wape"]["value"])
                self.assertEqual(reported["wape"]["undefined_reason"], "zero_actual_denominator")
        return points

    def test_three_origins_frozen_selection_retry_and_alias_fence(self):
        # Confirm the disposable schema uses the versioned migration and restricted role.
        with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            self.assertTrue(forecasting_ready(conn))
        with self.scoped_connection(self.owner_url) as conn:
            receipt = conn.execute("""
                SELECT domain_sha256 FROM portfolio_schema_migrations WHERE revision = '005-c07-forecasting'
            """).fetchone()
            self.assertEqual(receipt["domain_sha256"], checksum(FORECASTING))
        older = self.snapshot(series(length=49), coverage={**self.coverage, "complete_to": day(48)})
        old_path = self.version_path(older)
        self.accepted(self.owner.get(old_path + "/analytics"), 200)
        self.accepted(self.owner.get(old_path + "/rows"), 200)
        version = self.snapshot(series(), revision=1)
        queued = self.accepted(self.submit(version), 202)
        dev = self.complete(queued)
        points = self.verified_points(dev)
        self.assertEqual(len(points), 42)
        self.assertEqual({p["cutoff"] for p in points}, {day(i) for i in (27, 34, 41)})
        self.assertEqual(max(p["date"] for p in points), day(48))
        self.assertEqual(dev["selected_method"], METHODS[0])
        self.assertEqual(dev["excluded_products"], ["late"])
        self.assertEqual([Decimal(p["predicted_units"]) for p in points[:7]], list(range(1, 8)))
        self.assertEqual([Decimal(p["predicted_units"]) for p in points[7:14]], [4] * 7)
        self.denied(self.freeze(version, dev, changes={"selection_manifest_sha256": "0" * 64}),
                    422, "DEVELOPMENT_SELECTION_REQUIRED")
        locked = self.accepted(self.freeze(version, dev), 201)
        self.assertEqual(locked["state"], "frozen")

        editor, editor_user, _ = self.account()
        viewer, viewer_user, _ = self.account()
        stranger, _, _ = self.account()
        for user, role in ((editor_user, "editor"), (viewer_user, "viewer")):
            self.add_member(self.owner, self.tenant_id, user, role)
        final_body = self.body(evaluation_scope="final", holdout_id=locked["id"],
                               external_exposure={"status": "none_declared", "notes": ""})
        self.denied(self.submit(version, final_body, client=editor), 403, "ROLE_FORBIDDEN")
        self.denied(self.submit(version, final_body, client=viewer), 403, "ROLE_FORBIDDEN")
        self.denied(stranger.get(self.run_path(dev["id"]) + "/predictions"), 404, "NOT_FOUND")
        self.denied(self.submit(version, {**final_body, "external_exposure": {"status": "uncertain",
                    "notes": "Possible prior viewing of labels."}}), 409, "HOLDOUT_EXPOSED")
        no_csrf = self.owner.post(self.version_path(version) + "/experiments", json=final_body,
                                  headers={"Origin": publication.ORIGIN, "Idempotency-Key": uuid4().hex})
        self.denied(no_csrf, 403, "CSRF_INVALID")
        barrier = Barrier(2)
        keys = [uuid4().hex, uuid4().hex]

        def submit(key):
            barrier.wait(timeout=10)
            return self.submit(version, final_body, key=key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(submit, keys))
        self.assertEqual(sorted(r.status_code for r in replies), [202, 409])
        index = next(i for i, response in enumerate(replies) if response.status_code == 202)
        accepted = self.accepted(replies[index], 202)
        self.assertTrue(self.accepted(self.submit(version, final_body, key=keys[index]), 202)["replayed"])
        locked_path = f"{self.prefix}/holdouts/{locked['id']}"
        self.assertEqual(self.accepted(viewer.get(locked_path), 200)["state"], "consumed")

        # A cancelled attempt leaves the reservation in place. Retry preserves the logical run.
        self.accepted(self.post(self.owner, f"{self.prefix}/jobs/{accepted['job_id']}/cancel"), 200)
        self.assertEqual(self.accepted(self.owner.get(self.run_path(accepted["resource_id"])), 200)["state"], "cancelled")
        replay = self.accepted(self.post(self.owner, f"{self.prefix}/jobs/{accepted['job_id']}/retry"), 202)
        self.assertEqual(replay, accepted)
        final = self.complete(replay, separate_worker=True)
        final_points = self.verified_points(final)
        self.assertEqual(len(final_points), 14)
        self.assertEqual({p["cutoff"] for p in final_points}, {day(48)})
        self.assertEqual(final["selection_manifest_sha256"], dev["selection_manifest_sha256"])
        self.assertEqual(final["selected_method"], dev["selected_method"])
        if os.environ.get("COMMERCEIQ_C07_CAPTURE") == "1":
            capture = ROOT / "data" / "derived" / "c07-checks" / self.schema
            capture.mkdir(parents=True)
            for name, report in (("development", dev), ("final", final)):
                (capture / f"{name}.json").write_bytes(self.prediction_artifact(report).read_bytes())
            print(f"C07 code SHA-256 {dev['code_revision']}, development and final selection "
                  f"SHA-256 {dev['selection_manifest_sha256']}")
            print(f"C07 private capture {capture.relative_to(ROOT)}. Prediction SHA-256 "
                  f"{dev['predictions_sha256']} (development), {final['predictions_sha256']} (final).")

        # Reformat, rename and place in a different dataset. Earlier reservations still apply.
        self.dataset_id = self.dataset(self.owner, self.tenant_id)["id"]
        self.dataset_path = f"{self.prefix}/datasets/{self.dataset_id}"
        self.publications = self.dataset_path + "/publications"
        changed = self.snapshot(series(renamed=True).replace(b"\n", b"\r\n"))
        changed_body = self.body(product="renamed")
        changed_dev = self.development(changed, changed_body)
        changed_holdout = self.accepted(self.freeze(changed, changed_dev), 201)
        self.denied(self.submit(changed, {**changed_body, "evaluation_scope": "final", "holdout_id": changed_holdout["id"],
                    "external_exposure": final_body["external_exposure"]}), 409, "HOLDOUT_EXPOSED")
        exploratory = self.complete(self.accepted(self.submit(changed, {
            **changed_body, "evaluation_scope": "exploratory", "holdout_id": changed_holdout["id"],
        }), 202))
        self.assertEqual(len(self.verified_points(exploratory)), 14)
        self.assertEqual(self.accepted(self.owner.get(f"{self.prefix}/holdouts/{changed_holdout['id']}"), 200)["state"],
                         "frozen")
        with self.runtime_connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS count FROM commerce_experiments").fetchone()["count"], 0)
        with self.assertRaises(errors.CheckViolation), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("UPDATE commerce_experiments SET state = 'failed' WHERE id = %s", (final["id"],))
        artifact = self.prediction_artifact(final)
        artifact.write_bytes(artifact.read_bytes() + b" ")
        self.denied(self.owner.get(self.run_path(final["id"]) + "/predictions"), 503, "FORECAST_ARTIFACT_UNAVAILABLE")
        print(f"C07 synthetic fixture SHA-256 {sha256(series()).hexdigest()}")

    def test_future_perturbation_and_zero_denominator(self):
        version = self.snapshot(series(zero_development=True))
        baseline = self.development(version)
        original = self.verified_points(baseline)
        self.assertEqual({m["undefined_reason"] for m in baseline["metrics"] if m["metric"] == "wape"},
                         {"zero_actual_denominator"})
        changed = self.snapshot(series(final_boost=100, zero_development=True), revision=1)
        changed_report = self.development(changed)
        self.assertEqual(original, self.verified_points(changed_report))
        self.assertEqual(baseline["selected_method"], changed_report["selected_method"])
        self.assertEqual(baseline["metrics"], changed_report["metrics"])
        training = [Decimal(i) for i in range(1, 8)]
        self.assertEqual(predict(training, 14, METHODS[0]), training * 2)

    def test_short_unknown_and_declared_zero_calendars(self):
        short = {**self.coverage, "complete_to": day(54)}
        version = self.snapshot(series(), coverage=short)
        result = self.development(version, self.body(short))
        self.assertEqual(result["state"], "ineligible")
        self.assertIn("56 complete days", result["eligibility_reasons"][0])
        self.assertIsNone(result["predictions_sha256"])
        self.denied(self.submit(version), 422, "CALENDAR_MISMATCH")
        self.denied(self.owner.get(self.run_path(result["id"]) + "/predictions"), 409, "PREDICTIONS_NOT_READY")

        unknown = {**self.coverage, "unknown_dates": [day(35)]}
        version = self.snapshot(series(gap=31), revision=1, coverage=unknown)
        result = self.development(version, self.body(unknown))
        self.assertEqual(result["state"], "ineligible")
        self.assertEqual(result["missing_dates"], [day(31), day(35)])
        declared = {**self.coverage, "missing_day_policy": "observed_zero"}
        version = self.snapshot(series(gap=32), revision=2, coverage=declared)
        result = self.development(version, self.body(declared))
        points = self.verified_points(result)
        self.assertEqual([row["actual_units"] for row in points if row["date"] == day(32)], ["0", "0"])
        self.assertEqual(result["state"], "ready")

    def test_prior_source_row_inspection_blocks_final(self):
        # Source rows remain visible outside a declared complete interval.
        older = self.snapshot(series(length=51), coverage={**self.coverage, "complete_to": day(48)})
        self.accepted(self.owner.get(self.version_path(older) + "/rows",
                                      params={"date_from": day(50), "date_to": day(50)}), 200)
        version = self.snapshot(series(), revision=1)
        report = self.development(version)
        holdout = self.accepted(self.freeze(version, report), 201)
        body = self.body(evaluation_scope="final", holdout_id=holdout["id"],
                         external_exposure={"status": "none_declared", "notes": ""})
        self.denied(self.submit(version, body), 409, "HOLDOUT_EXPOSED")
