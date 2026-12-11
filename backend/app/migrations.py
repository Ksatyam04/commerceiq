"""Ordered PostgreSQL 17 migrations using the configured native psql client."""

import hashlib
import os
import shutil
import subprocess
from urllib.parse import unquote

from psycopg import sql

from .db import ROOT, connect, local_settings, native_endpoint

BASELINE = ("shared/core.sql", "schema.sql")
GRANTS = "migrations/001_c01_runtime.sql"
INGESTION = "migrations/002_c03_ingestion.sql"
PUBLICATION = "migrations/003_c04_publication.sql"
DECISIONS = "migrations/004_c06_decisions.sql"
FORECASTING = "migrations/005_c07_forecasting.sql"


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def checksum(path):
    return hashlib.sha256(source(path).encode("utf-8")).hexdigest()


def body(path):
    content = source(path)
    start = content.index("\nBEGIN;\n")
    end = content.index("\nCOMMIT;", start)
    return content[start + len("\nBEGIN;\n"):end]


def target():
    settings = local_settings()
    owner_url = settings.get("MIGRATION_DATABASE_URL", "")
    owner = native_endpoint(owner_url)
    runtime = native_endpoint(settings.get("DATABASE_URL", ""))
    owner_role = unquote(owner.username)
    runtime_role = unquote(runtime.username)
    if owner_role == runtime_role:
        raise ValueError("Configure distinct migration and application roles.")
    executable = shutil.which(settings.get("PSQL", "psql"))
    if not executable:
        raise ValueError("Configure PSQL or put the native psql executable on PATH.")
    with connect(owner_url) as conn:
        result = conn.execute("""
            SELECT current_setting('server_version_num')::integer BETWEEN 170000 AND 179999 AS pg17,
                   NOT r.rolsuper AND NOT r.rolbypassrls AND NOT r.rolcreaterole
                     AND NOT pg_has_role(r.rolname, current_user, 'MEMBER') AS restricted
            FROM pg_roles r WHERE r.rolname = %s
        """, (runtime_role,)).fetchone()
    if not result or not all(result.values()):
        raise ValueError("The native PostgreSQL 17 server and restricted runtime role are required.")
    return owner_url, owner_role, runtime_role, executable


def psql_run(configuration, schema, statements):
    owner_url, owner_role, runtime_role, executable = configuration
    address = native_endpoint(owner_url, allow_test_database=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    if address.password is not None:
        env["PGPASSWORD"] = unquote(address.password)
    env["PGCLIENTENCODING"] = "UTF8"
    argv = [
        executable, "-X", "-w", "-q", "--single-transaction", "-h", address.hostname,
        "-p", str(address.port), "-U", owner_role, "-d", address.path[1:],
        "-v", "ON_ERROR_STOP=1", "-v", f"app_schema={schema}", "-v", f"runtime_role={runtime_role}",
        "-f", "-",
    ]
    prelude = """SET LOCAL search_path TO :"app_schema", pg_catalog;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';
SELECT pg_advisory_xact_lock(548370540003::bigint);
"""
    result = subprocess.run(argv, input=(prelude + "\n".join(statements)).encode("utf-8"),
                            capture_output=True, timeout=40, env=env, cwd=ROOT)
    if result.returncode:
        # PostgreSQL diagnostics may include input values. Do not emit raw subprocess output.
        raise RuntimeError(f"Native psql migration failed (exit {result.returncode}).")


EMPTY_SCHEMA = """
DO $guard$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema() AND c.relkind IN ('r','p','v','m','S','f')
    ) THEN
        RAISE EXCEPTION 'Baseline migration requires an empty project schema';
    END IF;
END;
$guard$;
"""


EMPTY_TEST_DATABASE = """
DO $guard$
BEGIN
    IF current_database() !~ '^commerceiq_c01_[a-z0-9_]{1,45}$'
       OR EXISTS (
           SELECT 1 FROM pg_namespace
           WHERE nspname NOT IN ('public', 'information_schema') AND nspname !~ '^pg_'
       )
       OR EXISTS (
           SELECT 1 FROM pg_depend
           WHERE refclassid = 'pg_namespace'::regclass
             AND refobjid = to_regnamespace('public')
       )
       OR EXISTS (SELECT 1 FROM pg_extension WHERE extname <> 'plpgsql')
    THEN
        RAISE EXCEPTION 'Expected a separate empty CommerceIQ C01 database';
    END IF;
END;
$guard$;
"""


def apply_baseline(configuration, schema, *, require_empty_database=False):
    hashes = tuple(map(checksum, BASELINE))
    history = f"""
        CREATE TABLE portfolio_schema_migrations (
            revision text PRIMARY KEY,
            shared_sha256 text NOT NULL,
            domain_sha256 text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        INSERT INTO portfolio_schema_migrations (revision, shared_sha256, domain_sha256)
        VALUES ('shared-domain-v1', '{hashes[0]}', '{hashes[1]}');
        REVOKE ALL ON portfolio_schema_migrations FROM PUBLIC;
    """
    statements = [EMPTY_SCHEMA, *map(body, BASELINE), history, body(GRANTS)]
    if schema != "public":
        statements.insert(0, 'CREATE SCHEMA :"app_schema";\n')
    if require_empty_database:
        statements.insert(0, EMPTY_TEST_DATABASE)
    psql_run(configuration, schema, statements)


def baseline_record(conn, schema):
    relation = sql.Identifier(schema, "portfolio_schema_migrations")
    return conn.execute(sql.SQL("""
        SELECT applied_at, shared_sha256, domain_sha256
        FROM {} WHERE revision = 'shared-domain-v1'
    """).format(relation)).fetchone()


def matches_baseline(record):
    return record and tuple(record[key] for key in ("shared_sha256", "domain_sha256")) == tuple(map(checksum, BASELINE))


def migrate():
    configuration = target()
    with connect(configuration[0]) as conn:
        existing = conn.execute("""
            SELECT to_regclass('public.portfolio_schema_migrations') IS NOT NULL AS exists
        """).fetchone()["exists"]
        if existing and not matches_baseline(baseline_record(conn, "public")):
            raise ValueError("Applied baseline checksums differ. Review the migration history.")
    if existing:
        psql_run(configuration, "public", [body(GRANTS)])
        print("Existing shared/domain checksums verified. C01 runtime grants applied.")
    else:
        apply_baseline(configuration, "public")
        print("Applied shared/core.sql, schema.sql and C01 runtime grants in order.")
    apply_ingestion(configuration, "public")
    print("C03 ingestion migration verified.")
    apply_publication(configuration, "public")
    print("C04 publication migration verified.")
    apply_decisions(configuration, "public")
    print("C06 decisions migration verified.")
    apply_forecasting(configuration, "public")
    print("C07 forecasting migration verified.")


def apply_ingestion(configuration, schema):
    apply_versioned(configuration, schema, "002-c03-ingestion", INGESTION)


def apply_publication(configuration, schema):
    apply_versioned(configuration, schema, "003-c04-publication", PUBLICATION)


def apply_decisions(configuration, schema):
    apply_versioned(configuration, schema, "004-c06-decisions", DECISIONS)


def apply_forecasting(configuration, schema):
    apply_versioned(configuration, schema, "005-c07-forecasting", FORECASTING)


def apply_versioned(configuration, schema, revision, path):
    # Reuse the baseline receipt table. psql checks and records the revision
    # under the same advisory lock as the DDL.
    digest = checksum(path)
    psql_run(configuration, schema, [fr"""
        DO $guard$
        BEGIN
            IF EXISTS (SELECT 1 FROM portfolio_schema_migrations
                       WHERE revision = '{revision}' AND domain_sha256 <> '{digest}') THEN
                RAISE EXCEPTION 'Versioned migration checksum differs';
            END IF;
        END;
        $guard$;
        SELECT NOT EXISTS (SELECT 1 FROM portfolio_schema_migrations
                           WHERE revision = '{revision}') AS apply_migration \gset
        \if :apply_migration
        {body(path)}
        INSERT INTO portfolio_schema_migrations (revision, shared_sha256, domain_sha256)
        VALUES ('{revision}', '{checksum(BASELINE[0])}', '{digest}');
        \endif
    """])
