"""Start the actual C03 API and worker against a disposable native schema."""

import argparse
import json
import re
import shutil
import socket
from functools import partial
from uuid import UUID

import uvicorn
from psycopg import sql

from backend.app.db import Settings, connect, decisions_ready, forecasting_ready, ingestion_ready, publication_ready, runtime_ready
from backend.app.import_files import PRIVATE_ROOT, private_path
from backend.app.import_worker import Worker, scoped
from backend.app.main import create_app
from backend.app.migrations import apply_baseline, apply_decisions, apply_forecasting, apply_ingestion, apply_publication, target
from backend.app.parquet_artifact import MANIFEST, PARQUET, digest_file


def connect_fixture(url, schema):
    conn = connect(url)
    conn.execute("SELECT set_config('search_path', %s, false)", (schema + ", pg_catalog",))
    conn.commit()
    return conn


def inspect_fixture(connect_db, storage, args):
    import duckdb
    with scoped(connect_db, args.tenant) as conn:
        raw = conn.execute("""
            SELECT u.id, f.sha256, f.storage_key, f.size_bytes FROM commerce_uploads u
            JOIN stored_files f ON (f.tenant_id,f.id) = (u.tenant_id,u.stored_file_id)
            WHERE u.tenant_id = %s AND u.id = %s
        """, (args.tenant, args.upload)).fetchone()
        version = conn.execute("""
            SELECT id, state, manifest, manifest_sha256, artifact_key, build_job_id, contract
            FROM commerce_versions WHERE tenant_id = %s AND id = %s
        """, (args.tenant, args.version)).fetchone()
        attempts = conn.execute("""
            SELECT outcome FROM job_attempts WHERE tenant_id = %s AND job_id = %s ORDER BY attempt_no
        """, (args.tenant, version["build_job_id"])).fetchall()
        mappings = conn.execute("""
            SELECT revision, mapping_sha256 FROM commerce_mappings
            WHERE tenant_id = %s AND upload_id = %s ORDER BY revision
        """, (args.tenant, args.upload)).fetchall()
        current = conn.execute("""
            SELECT current_version_id FROM commerce_datasets WHERE tenant_id = %s AND id = (
                SELECT dataset_id FROM commerce_versions WHERE tenant_id = %s AND id = %s)
        """, (args.tenant, args.tenant, args.version)).fetchone()["current_version_id"]
        findings = [row["rule_code"] for row in conn.execute("""
            SELECT rule_code FROM commerce_quality_findings WHERE tenant_id = %s AND version_id = %s ORDER BY rule_code
        """, (args.tenant, args.version))]
    artifact = private_path(storage, version["artifact_key"])
    parquet = artifact / PARQUET
    path = private_path(storage, raw["storage_key"])
    with duckdb.connect(":memory:", config={"threads": "2"}) as db:
        row_count, amount, sources = db.execute("""
            SELECT count(*), sum(signed_amount)::VARCHAR, count(DISTINCT (upload_id, sheet_name, source_row_number))
            FROM read_parquet(?)
        """, [str(parquet)]).fetchone()
        types = db.execute("""
            SELECT typeof(quantity), typeof(unit_price), typeof(signed_amount), typeof(event_local)
            FROM read_parquet(?) LIMIT 1
        """, [str(parquet)]).fetchone()
        first = db.execute("""
            SELECT source_row_number, invoice_id, event_local::VARCHAR, event_utc_offset_minutes,
                   signed_amount::VARCHAR FROM read_parquet(?) ORDER BY sheet_name, source_row_number LIMIT 1
        """, [str(parquet)]).fetchone()
    print(json.dumps({
        "original_integrity": digest_file(path) == raw["sha256"] and path.stat().st_size == raw["size_bytes"],
        "source_sha256": version["manifest"]["source_sha256"], "mappings": mappings,
        "manifest_integrity": digest_file(artifact / MANIFEST) == version["manifest_sha256"] and
                              digest_file(parquet) == version["manifest"]["files"][PARQUET]["sha256"],
        "row_count": row_count, "distinct_sources": sources, "amount": amount, "types": types, "first": first,
        "attempts": [row["outcome"] for row in attempts], "state": version["state"], "findings": findings,
        "current_version_id": current, "missing_day_policy": version["contract"]["coverage"]["missing_day_policy"],
    }), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prepare", "serve", "worker", "inspect", "cleanup"])
    parser.add_argument("token")
    for name in ("tenant", "upload", "version"):
        parser.add_argument(f"--{name}", type=UUID)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{32}", args.token):
        raise SystemExit("Invalid disposable test token.")
    schema = "c03_check_" + args.token
    storage = private_path(PRIVATE_ROOT, f"_c03_checks/{args.token}")
    config = target()
    settings = Settings.local()
    connect_db = partial(connect_fixture, settings.database_url, schema)
    if args.command == "prepare":
        apply_baseline(config, schema)
        apply_ingestion(config, schema)
        apply_ingestion(config, schema)
        apply_publication(config, schema)
        apply_decisions(config, schema)
        apply_forecasting(config, schema)
        with connect_db() as conn:
            if not (runtime_ready(conn, publication=True) and ingestion_ready(conn) and publication_ready(conn)
                    and decisions_ready(conn) and forecasting_ready(conn)):
                raise SystemExit("Fixture grants failed the restricted role readiness check.")
    elif args.command == "cleanup":
        with connect(config[0]) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
        if storage.is_dir():
            shutil.rmtree(storage)
    elif args.command == "inspect":
        inspect_fixture(connect_db, storage, args)
    elif args.command == "worker":
        Worker(connect_db, storage).run_forever()
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            origin = f"http://127.0.0.1:{port}"
            app = create_app(Settings(settings.database_url, origin, port), connect_db=connect_db,
                             storage=storage, require_ingestion=True, require_publication=True, require_decisions=True,
                             require_forecasting=True)
            print(origin, flush=True)
            config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="warning")
            uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
