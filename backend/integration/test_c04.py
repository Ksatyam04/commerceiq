"""Exercise C04 with synthetic API inputs, the real Worker and native PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import UUID, uuid4

import duckdb
from psycopg import OperationalError, errors

from backend.app.db import ROOT, publication_ready
from backend.app.import_jobs import LeaseLost, claim, finish, reap
from backend.app.import_worker import Worker, scoped
from backend.app.main import create_app
from backend.app.migrations import apply_ingestion, apply_publication
from backend.app.parquet_artifact import MANIFEST, PARQUET, digest_file
from backend.integration.test_c01 import AUTH, ORIGIN, TENANTS, NativeFixture
from backend.tests.synthetic_xlsx import book_parts, row, zip_parts

FIRST = b"""Ticket,Item,Date,Units,Price,Buyer,Currency
A01,P,2026-02-12,2,1.234567,,USD
A01,P,2026-02-12,2,1.234567,,USD
C02,P,2026-02-12,-1,0.100001,B2,USD
C03,P,2026-02-12,1,0.333333,B1,USD
A04,P,2026-02-12,broken,1.111111,B1,USD
"""
SECOND = b"Receipt,Product,Day,Count,Rate\nB01,Q,2026-02-12,3,2.100001\n"
WORKBOOK = zip_parts(book_parts({"Retail": [
    row(1, "Receipt", "Product", "Day", "Count", "Rate"),
    row(3, "W01", "Q", "2026-02-12", "4", "0.123456"),
]}))


class PublicationFixture(NativeFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        apply_ingestion(cls.configuration, cls.schema)
        apply_publication(cls.configuration, cls.schema)
        apply_publication(cls.configuration, cls.schema)

    def setUp(self):
        root = ROOT / "data" / "uploads"
        root.mkdir(parents=True, exist_ok=True)
        storage = TemporaryDirectory(dir=root)
        self.addCleanup(storage.cleanup)
        self.storage = Path(storage.name)
        self.app = create_app(self.settings, connect_db=self.runtime_connection, storage=self.storage,
                              require_ingestion=True, require_publication=True,
                              require_forecasting=getattr(self, "require_forecasting", False))
        # Expiry is injected explicitly in the recovery test. Leave enough time
        # for a heavily loaded local machine to run the other worker stages.
        self.enterContext(patch("backend.app.import_jobs.LEASE_SECONDS", 90))
        self.worker = Worker(self.runtime_connection, self.storage)
        self.owner, self.owner_user, self.owner_credentials = self.account()
        self.tenant_id = self.tenant(self.owner)
        self.dataset_id = self.dataset(self.owner, self.tenant_id)["id"]
        self.prefix = f"{TENANTS}/{self.tenant_id}"
        self.dataset_path = f"{self.prefix}/datasets/{self.dataset_id}"
        self.publications = f"{self.dataset_path}/publications"

    def post(self, client, path, payload=None, *, key=None, **kwargs):
        return client.post(path, json=payload, headers=self.headers(client, key or uuid4().hex), **kwargs)

    def run_job(self, worker=None):
        worker = worker or self.worker
        tenant = UUID(self.tenant_id)
        with scoped(self.runtime_connection, tenant) as conn:
            reap(conn, tenant)
        with scoped(self.runtime_connection, tenant) as conn:
            job = claim(conn, tenant, worker.id)
        if job:
            worker.process(job)
        return job is not None

    def job(self, job_id):
        return self.accepted(self.owner.get(f"{self.prefix}/jobs/{job_id}"), 200)

    def profile_and_map(self, data=SECOND, *, client=None, filename="test.csv", sheet="",
                        headers=("Receipt", "Product", "Day", "Count", "Rate")):
        client = client or self.owner
        upload = self.accepted(self.post(client, f"{self.dataset_path}/uploads", data={"encoding": "utf-8-sig"},
                                         files={"file": (filename, data)}), 202)
        self.assertTrue(self.run_job())
        self.assertEqual(self.job(upload["job_id"])["status"], "succeeded")
        fields = ("invoice_id", "product_id", "event_local", "quantity", "unit_price", "customer_id", "currency", "country")
        mapping = self.accepted(self.post(client, f"{self.prefix}/uploads/{upload['resource_id']}/mappings", {
            "sheet_name": sheet, "field_map": {field: header for field, header in zip(fields, headers) if header},
            "parse_options": {"date_format": "ISO8601", "decimal_separator": ".", "thousands_separator": None,
                              "encoding": "utf-8-sig", "delimiter": ",", "header_row": 1},
            "semantic_rules": {"cancellation_prefixes": ["C"], "transaction_type_values": {},
                               "duplicate_content_policy": "retain_and_flag", "contradictory_sign_policy": "quarantine",
                               "missing_customer_policy": "retain_for_sales", "non_merchandise_product_codes": []},
        }), 201)
        preview = self.accepted(self.post(client, f"{self.prefix}/mappings/{mapping['id']}/preview"), 200)
        self.assertTrue(preview["rows"])
        return mapping["id"]

    def queue(self, mapping, coverage=None):
        return self.accepted(self.post(self.owner, self.dataset_path + "/versions", {
            "mapping_ids": [mapping], "source_mode": "replacement", "base_version_id": None,
            "coverage": coverage or {"complete_from": "2026-02-12", "complete_to": "2026-02-13", "unknown_dates": [],
                         "missing_day_policy": "unknown", "assertion": "Synthetic fixture observed on February 12."},
        }), 202)

    def build(self, mapping, coverage=None):
        candidate = self.queue(mapping, coverage)
        self.assertTrue(self.run_job())
        job = self.job(candidate["job_id"])
        self.assertEqual(job["status"], "succeeded", str((job["stage"], job["error_code"])))
        self.assertEqual(self.version(candidate["resource_id"])["state"], "review")
        return candidate["resource_id"]

    def version_path(self, version):
        return f"{self.prefix}/versions/{version}"

    def version(self, version, client=None):
        return self.accepted((client or self.owner).get(self.version_path(version)), 200)

    def history(self):
        return self.accepted(self.owner.get(self.publications), 200)["items"]

    def artifact(self, version):
        return self.storage / "commerce" / self.tenant_id / "versions" / version

    def pointer(self):
        row = self.accepted(self.owner.get(self.dataset_path), 200)
        return row["current_version_id"], row["revision"]

    def publish(self, version, revision, *, client=None, key=None, reason="Verified synthetic revision"):
        return self.post(client or self.owner, self.publications, {
            "version_id": version, "expected_revision": revision, "reason": reason,
        }, key=key)

    def acknowledge(self, client, version, finding, key=None):
        return self.post(client, self.version_path(version) + "/reviews", {
            "finding_id": finding, "reason": "Reviewed against the synthetic input.",
        }, key=key)

    def findings(self, version, **params):
        return self.accepted(self.owner.get(self.version_path(version) + "/findings", params=params), 200)

    def acknowledge_all(self, version, client=None):
        for finding in self.findings(version, severity="warning")["items"]:
            self.accepted(self.acknowledge(client or self.owner, version, finding["id"]), 201)


class NativePublication(PublicationFixture):
    def test_exact_reconciliation_review_policy_and_authorization(self):
        self.accepted(self.owner.get("/health/ready"), 200)
        editor, editor_user, _ = self.account()
        viewer, viewer_user, _ = self.account()
        foreign, _, _ = self.account()
        foreign_tenant = self.tenant(foreign)
        self.add_member(self.owner, self.tenant_id, editor_user, "editor")
        self.add_member(self.owner, self.tenant_id, viewer_user, "viewer")
        headers = ("Ticket", "Item", "Date", "Units", "Price", "Buyer", "Currency")
        version = self.build(self.profile_and_map(FIRST, headers=headers, client=editor))
        blocked = self.build(self.profile_and_map(FIRST.replace(b",USD", b",EUR"), headers=headers))
        info = self.version(version, viewer)
        self.assertEqual(info["reconciliation"], {
            "sale_rows": 2, "return_rows": 1, "raw_signed_amount": "5.1716000000",
            "accepted_sales_amount": "4.9382680000", "accepted_returns_amount": "-0.1000010000",
            "excluded_parseable_amount": "0.3333330000",
        })
        self.assertEqual([info[key] for key in ("source_rows", "accepted_rows", "excluded_rows", "unparseable_rows")],
                         [5, 3, 1, 1])
        with duckdb.connect(":memory:", config={"threads": "2"}) as conn:
            self.assertEqual(conn.execute("""
                SELECT source_row_number, bucket, signed_amount::text FROM read_parquet(?) ORDER BY source_row_number
            """, [(self.artifact(version) / PARQUET).as_posix()]).fetchall(), [
                (2, "sale", "2.4691340000"), (3, "sale", "2.4691340000"), (4, "return", "-0.1000010000"),
                (5, "excluded", "0.3333330000"), (6, "unparseable", None),
            ])
        warnings = self.findings(version, severity="warning")["items"]
        self.assertEqual({item["rule_code"] for item in warnings},
                         {"missing_customer_id", "duplicate_content", "contradictory_sign", "invalid_quantity"})
        duplicate = next(item for item in warnings if item["rule_code"] == "duplicate_content")
        self.assertEqual(duplicate["examples"], [{"sheet_name": "", "source_row_number": 3}])
        info_findings = {item["rule_code"]: item for item in self.findings(version, severity="info")["items"]}
        self.assertEqual(set(info_findings), {"unknown_timezone", "coverage_gaps"})
        self.assertEqual((info_findings["coverage_gaps"]["affected_rows"], info_findings["coverage_gaps"]["affected_days"]),
                         (0, 1))
        required = warnings[0]["id"]
        self.denied(self.publish(version, 0), 409, "QUALITY_REVIEW_REQUIRED")
        self.denied(self.publish(version, 0, client=editor), 403, "ROLE_FORBIDDEN")
        self.assertEqual(self.publish(version, 0, client=foreign).status_code, 404)
        self.denied(self.acknowledge(viewer, version, required), 403, "ROLE_FORBIDDEN")
        self.assertEqual(foreign.get(self.version_path(version) + "/findings").status_code, 404)
        self.assertEqual(foreign.get(f"{TENANTS}/{foreign_tenant}/versions/{version}").status_code, 404)
        self.assertEqual(foreign.get(self.publications).status_code, 404)
        self.assertEqual(self.publish(str(uuid4()), 0).status_code, 404)
        self.assertEqual(self.acknowledge(editor, blocked, required).status_code, 404)
        csrf_less = self.owner.post(self.version_path(version) + "/reviews", headers={
            "Origin": ORIGIN, "Idempotency-Key": uuid4().hex,
        }, json={"finding_id": required, "reason": "Reason with missing CSRF."})
        self.denied(csrf_less, 403, "CSRF_INVALID")
        finding = self.findings(blocked, severity="error")["items"][0]
        self.assertEqual(finding["rule_code"], "currency_mismatch")
        self.denied(self.acknowledge(editor, blocked, finding["id"]), 409, "FINDING_NOT_REVIEWABLE")
        with self.assertRaises(errors.CheckViolation), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("UPDATE commerce_versions SET state='ready', ready_at=now() WHERE id=%s", (blocked,))
        self.acknowledge_all(blocked)
        self.denied(self.publish(blocked, 0), 409, "QUALITY_REVIEW_REQUIRED")
        key = uuid4().hex
        review = self.accepted(self.acknowledge(editor, version, required, key), 201)
        self.assertEqual(review["reviewed_by"], editor_user["id"])
        self.assertEqual(self.accepted(self.acknowledge(editor, version, required, key), 201), review)
        persisted = next(item for item in self.findings(version, severity="warning")["items"] if item["id"] == required)
        self.assertTrue(persisted["acknowledged"])
        self.assertEqual(persisted["review"]["id"], review["id"])
        self.assertEqual(persisted["review"]["reason"], "Reviewed against the synthetic input.")
        self.denied(self.acknowledge(editor, version, required), 409, "WARNING_ALREADY_REVIEWED")
        for item in warnings[1:]:
            self.accepted(self.acknowledge(editor, version, item["id"]), 201)
        self.assertEqual(self.version(version)["pending_warnings"], 0)
        self.accepted(self.publish(version, 0), 201)
        self.assertEqual(self.pointer(), (version, 1))
        with self.assertRaises(errors.CheckViolation), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("""
                INSERT INTO commerce_quality_reviews (tenant_id, version_id, finding_id, reason, reviewed_by)
                VALUES (%s, %s, %s, 'Review is already closed', %s)
            """, (self.tenant_id, version, required, editor_user["id"]))

    def test_concurrency_idempotency_history_and_rollback(self):
        first = self.build(self.profile_and_map())
        second = self.build(self.profile_and_map(WORKBOOK, filename="synthetic.xlsx", sheet="Retail"))
        self.acknowledge_all(first)
        self.acknowledge_all(second)
        self.assertEqual(self.version(first)["reconciliation"]["raw_signed_amount"], "6.3000030000")
        self.assertEqual(self.version(second)["reconciliation"]["raw_signed_amount"], "0.4938240000")
        self.assertTrue(self.version(first)["state"] == self.version(second)["state"] == "review")
        other_session = self.browser()
        self.accepted(self.post(other_session, AUTH + "/login", self.owner_credentials), 200)
        barrier = Barrier(2)

        def submit(client, version, key):
            headers = self.headers(client, key)
            barrier.wait(timeout=10)
            response = client.post(self.publications, headers=headers, json={
                "version_id": version, "expected_revision": 0, "reason": "Verified synthetic revision",
            })
            return response.status_code, response.json()

        key = uuid4().hex
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(submit, client, first, key) for client in (self.owner, other_session)]
            left, right = [job.result() for job in jobs]
        self.assertEqual(left, right)
        self.assertEqual(left[0], 201)
        self.assertEqual(len(self.history()), 1)
        self.denied(self.publish(second, 0, key=key), 409, "IDEMPOTENCY_CONFLICT")
        self.denied(self.publish(second, 0), 409, "REVISION_CONFLICT")
        third = self.build(self.profile_and_map(SECOND.replace(b"3,2.", b"2,2.")))
        self.acknowledge_all(third)
        barrier.reset()

        def competing(client, version):
            barrier.wait(timeout=10)
            return self.publish(version, 1, client=client)

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(competing, self.owner, second), pool.submit(competing, other_session, third)]
            responses = [job.result() for job in jobs]
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])
        winner = next(response.json()["version_id"] for response in responses if response.status_code == 201)
        self.denied(next(response for response in responses if response.status_code == 409), 409, "REVISION_CONFLICT")
        first_hash = digest_file(self.artifact(first) / PARQUET)
        rollback = self.accepted(self.publish(first, 2, reason="Return to the first verified snapshot"), 201)
        self.assertEqual(self.pointer(), (first, 3))
        self.assertEqual(digest_file(self.artifact(first) / PARQUET), first_hash)
        self.assertEqual([(item["version_id"], item["revision"]) for item in self.history()],
                         [(first, 3), (winner, 2), (first, 1)])
        after = self.accepted(self.owner.get(self.publications, params={"limit": 1, "cursor": rollback["id"]}), 200)
        self.assertEqual(after["items"][0]["version_id"], winner)
        with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            self.assertTrue(publication_ready(conn))
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM commerce_publications").fetchone()["n"], 3)
            updates = conn.execute("""
                SELECT payload FROM tenant_events
                WHERE tenant_id=%s AND topic='publication.updated' ORDER BY id
            """, (self.tenant_id,)).fetchall()
            self.assertEqual([(row["payload"]["version_id"], row["payload"]["revision"], row["payload"]["action"])
                              for row in updates],
                             [(first, 1, "version.publish"), (winner, 2, "version.publish"),
                              (first, 3, "version.rollback")])
        # Verify the audit receipts as the migration owner. The application login can only append them.
        with scoped(partial(self.scoped_connection, self.owner_url), UUID(self.tenant_id)) as conn:
            events = conn.execute("""
                SELECT action FROM audit_events WHERE tenant_id=%s AND resource_kind='publication' ORDER BY id
            """, (self.tenant_id,)).fetchall()
            self.assertCountEqual([event["action"] for event in events],
                                  ["version.publish", "version.publish", "version.rollback"])
        with self.assertRaises(errors.InsufficientPrivilege), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("DELETE FROM commerce_publications WHERE id=%s", (rollback["id"],))
        with self.assertRaises(errors.CheckViolation), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("UPDATE commerce_versions SET ready_at=now() WHERE id=%s", (first,))
        with self.assertRaises(errors.CheckViolation), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("UPDATE commerce_datasets SET current_version_id=%s, revision=revision+1 WHERE id=%s",
                         (winner, self.dataset_id))

    def test_file_failure_metadata_failure_and_recovery(self):
        first = self.build(self.profile_and_map())
        self.acknowledge_all(first)
        first_hash = digest_file(self.artifact(first) / PARQUET)
        self.accepted(self.publish(first, 0), 201)
        candidate = self.queue(self.profile_and_map(SECOND.replace(b"3,2.", b"4,2.")))
        failed_version = candidate["resource_id"]
        with patch.object(Path, "rename", side_effect=PermissionError("synthetic final rename failure")):
            self.assertTrue(self.run_job())
        self.assertFalse(self.artifact(failed_version).exists())
        self.assertEqual(self.version(failed_version)["state"], "failed")
        self.assertEqual(self.pointer(), (first, 1))
        self.denied(self.publish(failed_version, 1), 409, "VERSION_NOT_READY")

        retry = self.accepted(self.post(self.owner, f"{self.prefix}/jobs/{candidate['job_id']}/retry"), 202)
        version, job_id = retry["resource_id"], retry["job_id"]
        with patch.object(Worker, "save_version", side_effect=OperationalError("synthetic metadata disconnect")):
            with self.assertRaises(OperationalError):
                self.run_job()
        self.assertEqual(self.version(version)["state"], "building")
        self.assertEqual(self.findings(version)["items"], [])
        self.assertEqual(self.pointer(), (first, 1))
        self.assertEqual(len(self.history()), 1)
        manifest_hash = digest_file(self.artifact(version) / MANIFEST)
        parquet_hash = digest_file(self.artifact(version) / PARQUET)
        # Expire this isolated test lease deterministically so the real worker can reclaim it.
        with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            stale = conn.execute("""
                UPDATE job_runs SET lease_expires_at=clock_timestamp()-interval '1 second'
                WHERE tenant_id=%s AND id=%s RETURNING *
            """, (self.tenant_id, job_id)).fetchone()
        with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            reap(conn, UUID(self.tenant_id))
            conn.execute("UPDATE job_runs SET available_at=clock_timestamp() WHERE tenant_id=%s AND id=%s",
                         (self.tenant_id, job_id))
        self.assertTrue(self.run_job(Worker(self.runtime_connection, self.storage)))
        with self.assertRaises(LeaseLost), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            finish(conn, stale, "succeeded")
        self.assertEqual(self.version(version)["manifest_sha256"], manifest_hash)
        job = self.job(job_id)
        self.assertEqual((job["status"], job["attempt_count"]), ("succeeded", 2))
        self.acknowledge_all(version)

        parquet = self.artifact(version) / PARQUET
        original = parquet.read_bytes()
        parquet.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        self.denied(self.publish(version, 1), 503, "ARTIFACT_UNAVAILABLE")
        self.denied(self.owner.get(self.version_path(version)), 503, "ARTIFACT_UNAVAILABLE")
        self.assertEqual(self.pointer(), (first, 1))
        parquet.write_bytes(original)
        self.assertEqual(digest_file(parquet), parquet_hash)

        # Fail before commit, after the ready transition, history, pointer, audit and idempotency write.
        key = uuid4().hex
        with patch("backend.app.publication_routes.idempotent", wraps=self.fail_receipt):
            self.denied(self.publish(version, 1, key=key), 503, "DATABASE_UNAVAILABLE")
        self.assertEqual(self.version(version)["state"], "review")
        self.assertEqual(self.pointer(), (first, 1))
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(digest_file(self.artifact(first) / PARQUET), first_hash)
        with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            self.assertEqual(conn.execute("""
                SELECT count(*) AS n FROM tenant_events WHERE tenant_id=%s AND topic='publication.updated'
            """, (self.tenant_id,)).fetchone()["n"], 1)
        self.accepted(self.publish(version, 1, key=key), 201)
        self.assertEqual(self.pointer(), (version, 2))
        parquet.unlink()
        self.denied(self.owner.get(self.version_path(version)), 503, "ARTIFACT_UNAVAILABLE")
        self.assertEqual(self.pointer(), (version, 2))
        self.accepted(self.publish(first, 2, reason="Restore the verified prior publication."), 201)
        self.assertEqual(self.pointer(), (first, 3))

    @staticmethod
    def fail_receipt(conn, *args, **kwargs):
        from backend.app.tenants import idempotent

        idempotent(conn, *args, **kwargs)
        raise OperationalError("synthetic uncommitted publication metadata failure")
