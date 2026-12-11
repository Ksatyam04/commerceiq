"""Application database connections and verified tenant transactions."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]

# PostgreSQL 17's pg_get_expr rendition of the shared and domain RLS predicate.
TENANT_POLICY_EXPRESSION = "(tenant_id = (NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid)"


def local_settings() -> dict[str, str]:
    path = ROOT / ".env.local"
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    return {**values, **os.environ}


def native_endpoint(url: str, *, allow_test_database: bool = False):
    address = urlsplit(url)
    test_database = allow_test_database and re.fullmatch(r"/commerceiq_c01_[a-z0-9_]{1,45}", address.path)
    if (address.scheme not in {"postgresql", "postgres"} or address.hostname != "127.0.0.1"
            or address.port != 5433 or (address.path != "/commerceiq_dev" and not test_database)
            or not address.username or address.query or address.fragment):
        raise ValueError("Configure the native CommerceIQ database at 127.0.0.1:5433.")
    return address


@dataclass(frozen=True)
class Settings:
    database_url: str
    origin: str
    port: int

    @classmethod
    def local(cls):
        values = local_settings()
        url = values.get("DATABASE_URL", "")
        native_endpoint(url)
        port = int(values.get("API_PORT", "8102"))
        origin = values.get("APP_ORIGIN", f"http://127.0.0.1:{port}")
        address = urlsplit(origin)
        if address.scheme == "http" and address.hostname == "127.0.0.1":
            if origin == f"http://127.0.0.1:{address.port}":
                return cls(url, origin, port)
        if address.scheme == "https" and address.hostname and origin == f"https://{address.netloc}":
            if not address.username:
                return cls(url, origin, port)
        raise ValueError("Configure an exact application origin. HTTP requires a loopback port.")


def connect(database_url: str):
    return psycopg.connect(database_url, connect_timeout=3, row_factory=dict_row,
                           options="-c search_path=public,pg_catalog -c timezone=UTC -c statement_timeout=5000")


def runtime_ready(conn, *, publication=False) -> bool:
    # Membership lookup is an identity gateway that runs before tenant binding.
    return conn.execute("""
        SELECT coalesce(
            current_setting('server_version_num')::integer BETWEEN 170000 AND 179999
            AND NOT has_schema_privilege(current_schema(), 'CREATE')
            AND NOT EXISTS (
                -- Effective table grants used by the API and its dataset pointer trigger.
                SELECT 1 FROM (VALUES
                    ('tenants', 'SELECT'), ('tenants', 'INSERT'),
                    ('users', 'SELECT'), ('users', 'INSERT'),
                    ('memberships', 'SELECT'), ('memberships', 'INSERT'),
                    ('auth_sessions', 'SELECT'), ('auth_sessions', 'INSERT'),
                    ('preauth_csrf', 'SELECT'), ('preauth_csrf', 'INSERT'), ('preauth_csrf', 'DELETE'),
                    ('idempotency_records', 'SELECT'), ('idempotency_records', 'INSERT'),
                    ('idempotency_records', 'DELETE'), ('audit_events', 'INSERT'),
                    ('commerce_datasets', 'SELECT'), ('commerce_versions', 'SELECT'),
                    ('commerce_quality_findings', 'SELECT'), ('commerce_quality_reviews', 'SELECT')
                ) AS required(relation_name, privilege)
                WHERE has_table_privilege(to_regclass(relation_name), privilege) IS DISTINCT FROM true
            )
            AND has_column_privilege(to_regclass('auth_sessions'), 'revoked_at', 'UPDATE')
            AND has_column_privilege(to_regclass('preauth_csrf'), 'consumed_at', 'UPDATE')
            AND has_column_privilege(to_regclass('memberships'), 'role', 'UPDATE')
            AND has_column_privilege(to_regclass('memberships'), 'active', 'UPDATE')
            AND NOT EXISTS (
                -- Match the dataset metadata write boundary in migration 001.
                SELECT 1 FROM (VALUES
                    ('tenant_id', 'INSERT', true), ('name', 'INSERT', true),
                    ('currency', 'INSERT', true), ('timezone_basis', 'INSERT', true),
                    ('timezone_name', 'INSERT', true), ('created_by', 'INSERT', true),
                    ('name', 'UPDATE', true), ('revision', 'UPDATE', true),
                    ('archived', 'UPDATE', true),
                    ('current_version_id', 'INSERT', false), ('current_version_id', 'UPDATE', %s)
                ) AS required(column_name, privilege, allowed)
                WHERE has_column_privilege(to_regclass('commerce_datasets'), column_name, privilege)
                      IS DISTINCT FROM allowed
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_class c
                JOIN pg_attribute a ON a.attrelid = c.oid
                WHERE c.relnamespace = to_regnamespace(current_schema())
                  AND c.relkind IN ('r', 'p') AND c.relname <> 'memberships'
                  AND a.attname = 'tenant_id' AND NOT a.attisdropped
                  AND (
                    NOT c.relforcerowsecurity OR NOT row_security_active(c.oid)
                    OR EXISTS (
                        SELECT 1 FROM pg_policy p
                        WHERE p.polrelid = c.oid AND p.polpermissive
                          AND EXISTS (
                              SELECT 1 FROM unnest(p.polroles) AS roles(role_oid)
                              WHERE role_oid = 0 OR pg_has_role(NULLIF(role_oid, 0), 'USAGE')
                          )
                        -- Applicable permissive policies combine with OR.
                        HAVING count(*) <> 1 OR count(*) FILTER (
                            WHERE p.polname = 'tenant_isolation' AND p.polcmd = '*'
                              AND pg_get_expr(p.polqual, p.polrelid) = %s
                              AND pg_get_expr(p.polwithcheck, p.polrelid) = %s
                        ) <> 1
                    )
                  )
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_roles
                WHERE (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)
                  AND pg_has_role(oid, 'MEMBER')
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_class
                WHERE relnamespace = to_regnamespace(current_schema())
                  AND relkind IN ('r', 'p')
                  AND pg_has_role(relowner, 'MEMBER')
            ), false
        ) AS ready
    """, (publication, TENANT_POLICY_EXPRESSION, TENANT_POLICY_EXPRESSION)).fetchone()["ready"]


def bind_tenant(conn, tenant_id: UUID) -> None:
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def ingestion_ready(conn) -> bool:
    return conn.execute("""
        SELECT NOT EXISTS (
            SELECT 1 FROM (VALUES
                ('stored_files', 'SELECT'), ('stored_files', 'INSERT'),
                ('commerce_uploads', 'SELECT'), ('commerce_uploads', 'INSERT'),
                ('commerce_mappings', 'SELECT'), ('commerce_mappings', 'INSERT'),
                ('commerce_versions', 'INSERT'), ('commerce_version_sources', 'INSERT'),
                ('commerce_version_sources', 'SELECT'), ('commerce_quality_findings', 'INSERT'),
                ('job_runs', 'SELECT'), ('job_runs', 'INSERT'), ('job_attempts', 'SELECT'),
                ('job_attempts', 'INSERT'), ('tenant_events', 'SELECT'), ('tenant_events', 'INSERT')
            ) AS needed(relation_name, privilege)
            WHERE has_table_privilege(to_regclass(relation_name), privilege) IS DISTINCT FROM true
        ) AND EXISTS (
            SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('commerce_uploads')
                AND attname = 'encoding' AND NOT attisdropped
        ) AND has_sequence_privilege(to_regclass('tenant_events_id_seq'), 'USAGE') AS ready
    """).fetchone()["ready"]


def publication_ready(conn) -> bool:
    return conn.execute("""
        SELECT coalesce(
            has_table_privilege(to_regclass('commerce_quality_reviews'), 'INSERT')
            AND has_table_privilege(to_regclass('commerce_publications'), 'SELECT')
            AND has_table_privilege(to_regclass('commerce_publications'), 'INSERT')
            AND has_column_privilege(to_regclass('commerce_versions'), 'ready_at', 'UPDATE')
            AND (SELECT count(*) = 4 FROM pg_trigger
                 WHERE (tgrelid, tgname::text) IN (
                    (to_regclass('commerce_quality_reviews'), 'commerce_warning_review'),
                    (to_regclass('commerce_versions'), 'commerce_ready_quality_gate'),
                    (to_regclass('commerce_versions'), 'commerce_ready_insert_gate'),
                    (to_regclass('commerce_datasets'), 'commerce_pointer_history')
                 ) AND tgenabled IN ('O', 'A')), false) AS ready
    """).fetchone()["ready"]


def decisions_ready(conn) -> bool:
    return conn.execute("""
        SELECT coalesce(
            has_table_privilege(to_regclass('commerce_scenarios'), 'SELECT')
            AND has_table_privilege(to_regclass('commerce_tasks'), 'SELECT')
            AND has_column_privilege(to_regclass('commerce_scenarios'), 'created_by', 'INSERT')
            AND has_column_privilege(to_regclass('commerce_tasks'), 'created_by', 'INSERT')
            AND has_column_privilege(to_regclass('commerce_scenarios'), 'revision', 'UPDATE')
            AND has_column_privilege(to_regclass('commerce_tasks'), 'revision', 'UPDATE')
            AND has_column_privilege(to_regclass('commerce_experiments'), 'config', 'SELECT')
            AND EXISTS (
                SELECT 1 FROM pg_trigger WHERE tgrelid = to_regclass('commerce_tasks')
                AND tgname = 'commerce_task_active_assignee' AND tgenabled IN ('O', 'A')
            ) AND EXISTS (
                SELECT 1 FROM pg_constraint WHERE conrelid = to_regclass('commerce_tasks')
                AND conname = 'commerce_task_done_outcome' AND convalidated
            ), false) AS ready
    """).fetchone()["ready"]


def forecasting_ready(conn) -> bool:
    return conn.execute("""
        SELECT coalesce(
            has_column_privilege(to_regclass('commerce_experiments'), 'result', 'SELECT')
            AND has_column_privilege(to_regclass('commerce_experiments'), 'state', 'UPDATE')
            AND has_column_privilege(to_regclass('commerce_holdouts'), 'consumed_at', 'UPDATE')
            AND has_table_privilege(to_regclass('commerce_evaluation_exposures'), 'INSERT')
            AND has_table_privilege(to_regclass('commerce_forecast_inspections'), 'INSERT')
            AND NOT has_table_privilege(to_regclass('commerce_evaluation_exposures'), 'UPDATE, DELETE')
            AND (SELECT count(*) = 4 FROM pg_class WHERE relrowsecurity AND relforcerowsecurity AND oid IN (
                to_regclass('commerce_experiments'), to_regclass('commerce_holdouts'),
                to_regclass('commerce_evaluation_exposures'), to_regclass('commerce_forecast_inspections')
            )), false) AS ready
    """).fetchone()["ready"]
