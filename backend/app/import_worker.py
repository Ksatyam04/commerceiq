"""Separate-process worker. PostgreSQL owns dispatch and recovery state."""

import shutil
import sys
import time
from contextlib import contextmanager
from datetime import date
from threading import Event, Thread
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from .csv_source import SourceError
from .db import bind_tenant
from .import_files import PRIVATE_ROOT, private_path, profile_source, verified_bytes
from .import_jobs import JobCancelled, LeaseLost, advance, claim, finish, reap, renew
from .ingest_contract import MappingCreate
from .ingestion import ingest_upload
from .parquet_artifact import recover_artifact, staged_artifact

UPLOAD_SOURCE = """
    SELECT u.*, f.storage_key, f.sha256, f.size_bytes, d.currency, d.timezone_name
    FROM commerce_uploads u
    JOIN stored_files f ON (f.tenant_id, f.id) = (u.tenant_id, u.stored_file_id)
    JOIN commerce_datasets d ON (d.tenant_id, d.id) = (u.tenant_id, u.dataset_id)
"""
MAPPING_FIELDS = "sheet_name, field_map, parse_options, semantic_rules"


@contextmanager
def scoped(connect_db, tenant):
    with connect_db() as conn:
        bind_tenant(conn, tenant)
        yield conn


class Worker:
    def __init__(self, connect_db, storage=PRIVATE_ROOT):
        self.connect = connect_db
        self.storage = storage
        self.id = f"commerceiq-{uuid4().hex}"
        self.previous_tenant = None

    def transaction(self, job):
        return scoped(self.connect, job["tenant_id"])

    def run_once(self):
        # The dispatcher reads only tenant IDs through the shared identity table.
        with self.connect() as conn:
            tenants = [row["id"] for row in conn.execute("SELECT id FROM tenants ORDER BY id")]
        if self.previous_tenant in tenants:
            index = tenants.index(self.previous_tenant) + 1
            tenants = tenants[index:] + tenants[:index]
        for tenant in tenants:
            with scoped(self.connect, tenant) as conn:
                reap(conn, tenant)
            with scoped(self.connect, tenant) as conn:
                job = claim(conn, tenant, self.id)
            if job:
                self.previous_tenant = tenant
                self.process(job)
                return True
        return False

    def run_forever(self):
        while True:
            try:
                if not self.run_once():
                    time.sleep(0.5)
            except psycopg.OperationalError:
                print("Worker database temporarily unavailable.", file=sys.stderr)
                time.sleep(2)

    def process(self, job):
        stop = Event()
        cancelled = Event()
        lost = Event()

        def heartbeat():
            while not stop.wait(3):
                try:
                    with self.transaction(job) as conn:
                        if renew(conn, job):
                            cancelled.set()
                except (LeaseLost, psycopg.Error):
                    lost.set()
                    return

        def checkpoint(stage, processed=None, total=None):
            if cancelled.is_set():
                raise JobCancelled
            if lost.is_set():
                raise LeaseLost
            with self.transaction(job) as conn:
                advance(conn, job, stage, processed, total)

        thread = Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            if job["kind"] == "profile_upload":
                self.profile(job, checkpoint)
            elif job["kind"] == "forecast_baselines":
                from .forecast_jobs import run_forecast
                run_forecast(self, job, checkpoint)
            else:
                self.build(job, checkpoint)
        except LeaseLost:
            # A competing attempt may have claimed the job. It owns all subsequent writes.
            if not lost.is_set():
                self.finish_failure(job, "cancelled", None, only_if_cancelled=True)
        except JobCancelled:
            self.finish_failure(job, "cancelled", None)
        except SourceError as exc:
            self.finish_failure(job, "failed", str(exc).upper())
        except OSError:
            self.finish_failure(job, "failed", "PRIVATE_STORAGE_ERROR")
        except psycopg.OperationalError:
            raise
        except Exception as exc:
            # Keep parser, database and artifact exception payloads private.
            print(f"Worker job {job['id']} failed ({type(exc).__name__}).", file=sys.stderr)
            code = "FORECAST_FAILED" if job["kind"] == "forecast_baselines" else "INGESTION_FAILED"
            self.finish_failure(job, "failed", code)
        finally:
            stop.set()
            thread.join()

    def finish_failure(self, job, state, code, *, only_if_cancelled=False):
        try:
            with self.transaction(job) as conn:
                cancellation_pending = renew(conn, job)
                if cancellation_pending:
                    state, code = "cancelled", None
                elif only_if_cancelled:
                    return
                finish(conn, job, state, code)
        except LeaseLost:
            pass

    def profile(self, job, checkpoint):
        tenant, upload_id = job["tenant_id"], job["payload"]["resource_id"]
        with self.transaction(job) as conn:
            upload = conn.execute(UPLOAD_SOURCE + """
                WHERE u.tenant_id = %s AND u.id = %s AND u.profile_job_id = %s AND u.status = 'profiling'
            """, (tenant, upload_id, job["id"])).fetchone()
        if upload is None:
            raise SourceError("upload_input_unavailable")
        data = verified_bytes(self.storage, upload)
        checkpoint("profiling")
        profile = profile_source(data, upload["original_name"], upload["encoding"])
        count = sum(sheet["sampled_rows"] for sheet in profile["sheets"])
        checkpoint("saving_profile", count)
        with self.transaction(job) as conn:
            finish(conn, job, "succeeded", count=count, result={"upload_id": upload_id})
            conn.execute("""
                UPDATE commerce_uploads SET status = 'profiled', profile = %s
                WHERE tenant_id = %s AND id = %s AND profile_job_id = %s
            """, (Jsonb(profile), tenant, upload_id, job["id"]))

    def build(self, job, checkpoint):
        tenant, version_id = job["tenant_id"], job["payload"]["resource_id"]
        with self.transaction(job) as conn:
            version = conn.execute("""
                SELECT * FROM commerce_versions WHERE tenant_id = %s AND id = %s
                  AND build_job_id = %s AND state = 'building'
            """, (tenant, version_id, job["id"])).fetchone()
            sources = conn.execute(f"""
                SELECT s.upload_id, m.id, m.mapping_sha256, {MAPPING_FIELDS}
                FROM commerce_version_sources s
                JOIN commerce_mappings m ON (m.tenant_id, m.dataset_id, m.upload_id, m.id) =
                                           (s.tenant_id, s.dataset_id, s.upload_id, s.mapping_id)
                WHERE s.tenant_id = %s AND s.version_id = %s ORDER BY s.ordinal
            """, (tenant, version_id)).fetchall()
            if not version or not sources:
                raise SourceError("version_inputs_unavailable")
            upload = conn.execute(UPLOAD_SOURCE + """
                WHERE u.tenant_id = %s AND u.id = %s AND u.status = 'profiled'
            """, (tenant, sources[0]["upload_id"])).fetchone()
        if upload is None or any(row["upload_id"] != upload["id"] for row in sources):
            raise SourceError("version_inputs_unavailable")
        data = verified_bytes(self.storage, upload)
        checkpoint("canonicalizing")
        mappings = [MappingCreate.model_validate({key: source[key] for key in MAPPING_FIELDS.split(", ")}).source_mapping()
                    for source in sources]
        result = ingest_upload(data, original_name=upload["original_name"], upload_id=str(upload["id"]),
                               mappings=mappings, currency=upload["currency"], timezone_name=upload["timezone_name"])
        del data
        artifact_key = f"commerce/{tenant}/versions/{version_id}"
        final = private_path(self.storage, artifact_key)
        stage = private_path(self.storage, f"commerce/{tenant}/staging/{job['id']}/{job['lease_token']}")
        metadata = {
            "version_id": version_id, "upload_id": str(upload["id"]),
            "mappings": [dict(id=str(source["id"]), sheet_name=source["sheet_name"], sha256=source["mapping_sha256"])
                         for source in sources],
            "contract": version["contract"], "pipeline_version": version["pipeline_version"],
            "metric_version": version["metric_version"],
        }
        count = len(result.rows)
        findings = self.version_findings(result, metadata["contract"]["coverage"])
        try:
            manifest, digest = staged_artifact(stage, result, metadata, checkpoint)
            if final.exists():
                manifest, digest = recover_artifact(final, manifest)
            checkpoint("finalizing_artifact", count, count)
            final.parent.mkdir(parents=True, exist_ok=True)
            with self.transaction(job) as conn:
                # Finish acquires the lease-guarded row lock. Its update and
                # the artifact pointer become visible only when this transaction commits.
                finish(conn, job, "succeeded", count=count, total=count, result={"version_id": version_id})
                if not final.exists():
                    stage.rename(final)
                self.save_version(conn, tenant, version_id, artifact_key, manifest, digest, result.reconciliation, findings)
        finally:
            if stage.is_dir():
                shutil.rmtree(stage)

    @staticmethod
    def version_findings(result, coverage):
        examples = {}
        for row in result.rows:
            for code in row.rule_codes:
                sample = examples.setdefault(code, [])
                if len(sample) < 3:
                    sample.append({"sheet_name": row.sheet_name, "source_row_number": row.source_row_number})
        findings = []
        for finding in result.findings:
            code = finding.rule_code
            severity = "error" if code in result.blocking_rule_codes else "warning"
            findings.append((code, severity, finding.affected_rows, finding.parseable_amount,
                             {"examples": examples.get(code, [])}))
        if result.timezone_name is None:
            findings.append(("unknown_timezone", "info", len(result.rows), None, {}))
        start, end = date.fromisoformat(coverage["complete_from"]), date.fromisoformat(coverage["complete_to"])
        unknown = {date.fromisoformat(day) for day in coverage["unknown_dates"]}
        unknown_count = len(unknown)
        if coverage["missing_day_policy"] == "unknown":
            observed = {row.event_local.date() for row in result.rows if row.event_local is not None}
            known = sum(start <= day <= end and day not in unknown for day in observed)
            unknown_count = (end - start).days + 1 - known
        if unknown_count:
            findings.append(("coverage_gaps", "info", 0, None, {"affected_days": unknown_count}))
        return findings

    @staticmethod
    def save_version(conn, tenant, version_id, key, manifest, digest, counts, findings):
        for code, severity, count, amount, details in findings:
            conn.execute("""
                INSERT INTO commerce_quality_findings
                    (tenant_id, version_id, rule_code, severity, affected_rows, parseable_amount, details)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (tenant, version_id, code, severity, count, amount, Jsonb(details)))
        changed = conn.execute("""
            UPDATE commerce_versions SET state = 'review', artifact_key = %s, manifest = %s,
                manifest_sha256 = %s, source_rows = %s, accepted_rows = %s, excluded_rows = %s,
                unparseable_rows = %s, reconciliation_difference = 0
            WHERE tenant_id = %s AND id = %s AND state = 'building'
        """, (key, Jsonb(manifest), digest, counts.input_rows, counts.sale_rows + counts.return_rows,
              counts.excluded_rows, counts.unparseable_rows, tenant, version_id)).rowcount
        if changed != 1:
            raise SourceError("version_inputs_unavailable")
