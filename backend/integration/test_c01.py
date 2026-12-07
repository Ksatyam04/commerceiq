"""C01 integration checks against native PostgreSQL with the configured application login."""

import json
import os
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from psycopg import Error, errors, sql

from backend.app.auth import PREAUTH_COOKIE, SESSION_COOKIE, digest
from backend.app.db import ROOT, Settings, bind_tenant, connect, native_endpoint
from backend.app.http_contract import Dataset
from backend.app.main import create_app
from backend.app.migrations import apply_baseline, baseline_record, matches_baseline, target

ORIGIN = "http://127.0.0.1:8102"
TENANTS = "/api/v1/tenants"
AUTH = "/api/v1/auth"
DATASET = {"name": "Synthetic season", "currency": "USD", "timezone_basis": "unknown", "timezone_name": None}


class NativeFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.configuration = target()
        cls.owner_url, cls.owner_role, cls.runtime_role, _ = cls.configuration
        cls.settings = Settings(Settings.local().database_url, ORIGIN, 8102)
        cls.schema = "c01_check_" + uuid4().hex
        apply_baseline(cls.configuration, cls.schema)
        cls.addClassCleanup(cls.drop_schema, cls.owner_url, cls.schema)

    @staticmethod
    def drop_schema(owner_url, schema):
        with connect(owner_url) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    @classmethod
    def scoped_connection(cls, url):
        conn = connect(url)
        conn.execute("SELECT set_config('search_path', %s, false)", (cls.schema + ", pg_catalog",))
        conn.commit()
        return conn

    @classmethod
    def runtime_connection(cls):
        return cls.scoped_connection(cls.settings.database_url)

    def setUp(self):
        self.app = create_app(self.settings, connect_db=self.runtime_connection)

    def browser(self):
        client = TestClient(self.app, base_url=ORIGIN)
        self.addCleanup(client.close)
        return client

    def accepted(self, response, status):
        self.assertEqual(response.status_code, status, response.json().get("code", "") if response.status_code >= 400 else "")
        return response.json() if status != 204 else None

    def denied(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["code"], code)
        self.assertEqual(response.headers["content-type"], "application/problem+json")
        UUID(response.json()["trace_id"])

    def csrf(self, client):
        return self.accepted(client.get(AUTH + "/csrf"), 200)["csrf_token"]

    def headers(self, client, key=None):
        headers = {"Origin": ORIGIN, "X-CSRF-Token": self.csrf(client)}
        if key:
            headers["Idempotency-Key"] = key
        return headers

    def account(self):
        client = self.browser()
        credentials = {"email": f"c01-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
        user = self.accepted(client.post(AUTH + "/register", headers=self.headers(client), json=credentials), 201)["user"]
        return client, user, credentials

    def tenant(self, client):
        return self.accepted(client.post(TENANTS, headers=self.headers(client), json={"name": "Synthetic tenant"}), 201)["id"]

    def add_member(self, client, tenant, user, role):
        return self.accepted(client.post(f"{TENANTS}/{tenant}/memberships", headers=self.headers(client, uuid4().hex),
                                         json={"email": user["email"].upper(), "role": role}), 201)

    def dataset(self, client, tenant, key=None):
        return self.accepted(client.post(f"{TENANTS}/{tenant}/datasets", headers=self.headers(client, key or uuid4().hex),
                                         json=DATASET), 201)


class NativeFoundation(NativeFixture):
    def test_migration_receipt_and_clean_schema_replay(self):
        with connect(self.owner_url) as conn:
            original = baseline_record(conn, "public")
            self.assertTrue(matches_baseline(original))
            version = conn.execute("SHOW server_version").fetchone()["server_version"]
            self.assertTrue(version.startswith("17."))
            self.assertTrue(matches_baseline(baseline_record(conn, self.schema)))
            self.assertLess(original["applied_at"], baseline_record(conn, self.schema)["applied_at"])
            self.assert_migrated_catalog(conn, self.schema)
        self.assert_runtime_grants(self.settings.database_url, "public")
        self.assert_runtime_grants(self.settings.database_url, self.schema)
        client = self.browser()
        self.assertEqual(self.accepted(client.get("/health/live"), 200), {"status": "ok"})
        self.assertEqual(self.accepted(client.get("/health/ready"), 200), {"status": "ok"})
        print(f"PostgreSQL {version}. Baseline receipt {original['applied_at'].isoformat()}. "
              "Disposable schema replay created 26 application tables, 21 with forced RLS.")

    def test_separate_empty_database_replay(self):
        database = os.environ.get("COMMERCEIQ_C01_TEST_DATABASE", "commerceiq_c01_verify")
        self.assertTrue(database, "Set COMMERCEIQ_C01_TEST_DATABASE to a provisioned empty C01 test database.")
        owner_url = urlsplit(self.owner_url)._replace(path="/" + database).geturl()
        runtime_url = urlsplit(self.settings.database_url)._replace(path="/" + database).geturl()
        try:
            address = native_endpoint(owner_url, allow_test_database=True)
        except ValueError:
            raise self.failureException(
                "COMMERCEIQ_C01_TEST_DATABASE must name a separate commerceiq_c01_* database."
            ) from None
        self.assertNotEqual(address.path, "/commerceiq_dev",
                            "COMMERCEIQ_C01_TEST_DATABASE must name a separate commerceiq_c01_* database.")
        try:
            with connect(owner_url) as conn:
                self.assertEqual(conn.execute("SELECT current_database() AS db").fetchone()["db"], database)
            with connect(runtime_url):
                pass
        except Error:
            raise self.failureException(
                "The configured C01 test database is unavailable to one or both existing roles."
            ) from None

        schema = "c01_check_" + uuid4().hex
        configuration = (owner_url, *self.configuration[1:])
        apply_baseline(configuration, schema, require_empty_database=True)
        self.addCleanup(self.drop_schema, owner_url, schema)
        with connect(owner_url) as conn:
            self.assertTrue(matches_baseline(baseline_record(conn, schema)))
            self.assert_migrated_catalog(conn, schema)
        self.assert_runtime_grants(runtime_url, schema)
        print("Separate empty PostgreSQL 17 database replay applied shared/core.sql, schema.sql and "
              "migrations/001_c01_runtime.sql. Verified 26 application tables, 21 with forced RLS, "
              "and restricted runtime grants.")

    def assert_runtime_grants(self, url, schema):
        with connect(url) as conn:
            dataset = sql.Identifier(schema, "commerce_datasets").as_string(conn)
            privileges = conn.execute("""
                SELECT row_security_active(%s) AS rls,
                       has_column_privilege(%s, 'tenant_id', 'INSERT') AS dataset_write,
                       has_column_privilege(%s, 'current_version_id', 'UPDATE') AS publish,
                       has_schema_privilege(%s, 'CREATE') AS schema_create
            """, (dataset, dataset, dataset, schema)).fetchone()
            self.assertEqual(privileges, {"rls": True, "dataset_write": True, "publish": False, "schema_create": False})

    def assert_migrated_catalog(self, conn, schema):
        catalog = conn.execute("""
            SELECT count(*) AS tables,
                   count(*) FILTER (WHERE c.relrowsecurity AND c.relforcerowsecurity) AS forced_rls,
                   count(*) FILTER (WHERE pg_get_userbyid(c.relowner) = current_user) AS migration_owned
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind = 'r'
            AND c.relname <> 'portfolio_schema_migrations'
        """, (schema,)).fetchone()
        self.assertEqual(catalog, {"tables": 26, "forced_rls": 21, "migration_owned": 26})

    def test_readiness_rejects_the_migration_owner(self):
        owner_app = create_app(self.settings, connect_db=partial(self.scoped_connection, self.owner_url))
        with TestClient(owner_app, base_url=ORIGIN) as client:
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(client.get("/health/ready").status_code, 503)

    def test_readiness_requires_audit_inserts(self):
        client, _, _ = self.account()
        self.assertEqual(client.get("/health/ready").status_code, 200)
        runtime_role = sql.Identifier(self.runtime_role)
        tenant_name = f"Synthetic {uuid4().hex}"
        with self.scoped_connection(self.owner_url) as conn:
            conn.execute(sql.SQL("REVOKE INSERT ON audit_events FROM {}").format(runtime_role))
        try:
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.denied(client.post(TENANTS, headers=self.headers(client), json={"name": tenant_name}),
                        500, "DATABASE_ERROR")
            self.assertEqual(self.accepted(client.get("/api/v1/me"), 200)["memberships"], [])
            with self.runtime_connection() as conn:
                self.assertIsNone(conn.execute("SELECT id FROM tenants WHERE name = %s", (tenant_name,)).fetchone())
            self.assertEqual(client.get("/health/ready").status_code, 503)
        finally:
            with self.scoped_connection(self.owner_url) as conn:
                conn.execute(sql.SQL("GRANT INSERT ON audit_events TO {}").format(runtime_role))
        self.assertEqual(client.get("/health/ready").status_code, 200)
        self.tenant(client)

    def test_readiness_requires_session_revocation_and_preauth_consumption(self):
        client, _, _ = self.account()
        logout_headers = self.headers(client)
        anonymous = self.browser()
        register_headers = self.headers(anonymous)
        credentials = {"email": f"c01-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
        cases = (
            ("auth_sessions", "revoked_at", client, AUTH + "/logout", logout_headers, None, 204),
            ("preauth_csrf", "consumed_at", anonymous, AUTH + "/register", register_headers, credentials, 201),
        )
        for table, column, browser, path, headers, payload, success in cases:
            with self.subTest(table=table):
                identifiers = tuple(map(sql.Identifier, (column, table, self.runtime_role)))
                with self.scoped_connection(self.owner_url) as conn:
                    conn.execute(sql.SQL("REVOKE UPDATE ({}) ON {} FROM {}").format(*identifiers))
                try:
                    self.denied(browser.post(path, headers=headers, json=payload), 500, "DATABASE_ERROR")
                    self.assertEqual(browser.get("/health/live").status_code, 200)
                    self.assertEqual(browser.get("/health/ready").status_code, 503)
                finally:
                    with self.scoped_connection(self.owner_url) as conn:
                        conn.execute(sql.SQL("GRANT UPDATE ({}) ON {} TO {}").format(*identifiers))
                self.assertEqual(browser.get("/health/ready").status_code, 200)
                self.accepted(browser.post(path, headers=headers, json=payload), success)

    def test_readiness_requires_registration_inserts(self):
        role = sql.Identifier(self.runtime_role)
        for table in ("users", "auth_sessions"):
            with self.subTest(table=table):
                client = self.browser()
                headers = self.headers(client)
                credentials = {
                    "email": f"c01-{uuid4().hex}@example.com",
                    "password": secrets.token_urlsafe(24),
                }
                with self.scoped_connection(self.owner_url) as conn:
                    conn.execute(sql.SQL("REVOKE INSERT ON {} FROM {}").format(sql.Identifier(table), role))
                try:
                    self.denied(client.post(AUTH + "/register", headers=headers, json=credentials),
                                500, "DATABASE_ERROR")
                    self.assertEqual(client.get("/health/live").status_code, 200)
                    self.assertEqual(client.get("/health/ready").status_code, 503)
                finally:
                    with self.scoped_connection(self.owner_url) as conn:
                        conn.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(sql.Identifier(table), role))
                self.assertEqual(client.get("/health/ready").status_code, 200)
                # Retrying the same email verifies that failure to insert the session rolled back the user.
                self.accepted(client.post(AUTH + "/register", headers=self.headers(client), json=credentials), 201)

    def test_readiness_checks_dataset_write_permissions(self):
        cases = (
            ("REVOKE INSERT (created_by) ON commerce_datasets FROM {}",
             "GRANT INSERT (created_by) ON commerce_datasets TO {}"),
            ("REVOKE UPDATE (revision) ON commerce_datasets FROM {}",
             "GRANT UPDATE (revision) ON commerce_datasets TO {}"),
            ("GRANT INSERT (current_version_id) ON commerce_datasets TO {}",
             "REVOKE INSERT (current_version_id) ON commerce_datasets FROM {}"),
            ("GRANT UPDATE (current_version_id) ON commerce_datasets TO {}",
             "REVOKE UPDATE (current_version_id) ON commerce_datasets FROM {}"),
        )
        client = self.browser()
        self.assertEqual(client.get("/health/ready").status_code, 200)
        role = sql.Identifier(self.runtime_role)
        for change, restore in cases:
            with self.subTest(change=change):
                with self.scoped_connection(self.owner_url) as conn:
                    conn.execute(sql.SQL(change).format(role))
                try:
                    self.assertEqual(client.get("/health/live").status_code, 200)
                    self.assertEqual(client.get("/health/ready").status_code, 503)
                finally:
                    with self.scoped_connection(self.owner_url) as conn:
                        conn.execute(sql.SQL(restore).format(role))
                self.assertEqual(client.get("/health/ready").status_code, 200)

    def test_readiness_rejects_runtime_schema_create_privilege(self):
        client = self.browser()
        self.assertEqual(client.get("/health/ready").status_code, 200)
        grant = sql.SQL("GRANT CREATE ON SCHEMA {} TO {}").format(
            sql.Identifier(self.schema), sql.Identifier(self.runtime_role),
        )
        revoke = sql.SQL("REVOKE CREATE ON SCHEMA {} FROM {}").format(
            sql.Identifier(self.schema), sql.Identifier(self.runtime_role),
        )
        with connect(self.owner_url) as conn:
            conn.execute(grant)
        try:
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(client.get("/health/ready").status_code, 503)
        finally:
            with connect(self.owner_url) as conn:
                conn.execute(revoke)
        self.assertEqual(client.get("/health/ready").status_code, 200)

    def test_readiness_rejects_tenant_table_without_forced_rls(self):
        cases = (
            ("audit_events", "DISABLE ROW LEVEL SECURITY", "ENABLE ROW LEVEL SECURITY"),
            ("commerce_versions", "NO FORCE ROW LEVEL SECURITY", "FORCE ROW LEVEL SECURITY"),
        )
        client = self.browser()
        self.assertEqual(client.get("/health/ready").status_code, 200)
        for table, change, restore in cases:
            with self.subTest(table=table):
                self.alter_fixture_table(table, change)
                try:
                    self.assertEqual(client.get("/health/live").status_code, 200)
                    self.assertEqual(client.get("/health/ready").status_code, 503)
                finally:
                    self.alter_fixture_table(table, restore)
                self.assertEqual(client.get("/health/ready").status_code, 200)

    def test_readiness_rejects_tenant_policy_drift(self):
        table = "commerce_datasets"
        tenant_policy = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
        restore_policy = (
            f"CREATE POLICY tenant_isolation ON {table} USING ({tenant_policy}) WITH CHECK ({tenant_policy})"
        )
        cases = (
            (f"DROP POLICY tenant_isolation ON {table}", restore_policy),
            (f"ALTER POLICY tenant_isolation ON {table} WITH CHECK (true)",
             f"ALTER POLICY tenant_isolation ON {table} WITH CHECK ({tenant_policy})"),
            (f"CREATE POLICY fixture_permissive ON {table} FOR SELECT USING (true)",
             f"DROP POLICY fixture_permissive ON {table}"),
        )
        client = self.browser()
        for change, restore in cases:
            with self.subTest(change=change):
                self.change_fixture_policy(change)
                try:
                    self.assertEqual(client.get("/health/live").status_code, 200)
                    self.assertEqual(client.get("/health/ready").status_code, 503)
                finally:
                    self.change_fixture_policy(restore)
                self.assertEqual(client.get("/health/ready").status_code, 200)

        self.change_fixture_policy(f"CREATE POLICY fixture_restrictive ON {table} AS RESTRICTIVE USING (true)")
        try:
            self.assertEqual(client.get("/health/ready").status_code, 200)
        finally:
            self.change_fixture_policy(f"DROP POLICY fixture_restrictive ON {table}")

    def change_fixture_policy(self, statement):
        with self.scoped_connection(self.owner_url) as conn:
            conn.execute(statement)

    def alter_fixture_table(self, table, action):
        with connect(self.owner_url) as conn:
            conn.execute(sql.SQL("ALTER TABLE {} {}").format(
                sql.Identifier(self.schema, table), sql.SQL(action),
            ))

    def test_openapi_matches_shared_identity_operations(self):
        common = json.loads((ROOT / "shared/COMMON_API.yaml").read_text(encoding="utf-8"))
        actual = self.accepted(self.browser().get("/openapi.json"), 200)
        parameters = common["components"]["parameters"]
        for name in ("User", "Membership", "Identity", "CsrfToken", "Tenant", "Problem"):
            with self.subTest(schema=name):
                expected = common["components"]["schemas"][name]
                declared = actual["components"]["schemas"][name]
                self.assertEqual(declared["additionalProperties"], expected["additionalProperties"])
                self.assertEqual(set(declared["required"]), set(expected["required"]))
                self.assertEqual(set(declared["properties"]), set(expected["properties"]))
                for field, constraints in expected["properties"].items():
                    for key, value in constraints.items():
                        self.assertEqual(declared["properties"][field][key], value)
        for path, operations in common["paths"].items():
            if path not in ("/api/v1/me", TENANTS) and not path.startswith(AUTH + "/") and "/memberships" not in path:
                continue
            for verb, expected in operations.items():
                if verb == "parameters":
                    continue
                with self.subTest(path=path, verb=verb):
                    operation = actual["paths"][path][verb]
                    self.assertEqual(operation["operationId"], expected["operationId"])
                    self.assertEqual(operation.get("x-roles"), expected.get("x-roles"))
                    self.assertTrue(set(expected["responses"]).issubset(operation["responses"]))
                    problem = operation["responses"]["default"]["content"]["application/problem+json"]
                    self.assertEqual(problem["schema"], {"$ref": "#/components/schemas/Problem"})
                    declared = {(p["name"], p["in"]): p for p in operation.get("parameters", [])}
                    for item in expected.get("parameters", []):
                        parameter = parameters[item["$ref"].rsplit("/", 1)[1]]
                        self.assertEqual(declared[parameter["name"], parameter["in"]]["required"], parameter["required"])

    def test_browser_csrf_session_rotation_expiry_and_revocation(self):
        client = self.browser()
        anonymous = self.browser()
        credentials = {"email": f"c01-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
        self.denied(client.get(AUTH + "/csrf", headers={"Origin": ORIGIN.replace("8102", "9999")}), 403, "CSRF_INVALID")
        self.denied(client.get(AUTH + "/csrf", headers={"Sec-Fetch-Site": "same-site"}), 403, "CSRF_INVALID")
        csrf_response = client.get(AUTH + "/csrf", headers={"Sec-Fetch-Site": "same-origin"})
        preauth = self.accepted(csrf_response, 200)["csrf_token"]
        self.assertIn("HttpOnly", csrf_response.headers["set-cookie"])
        self.denied(client.post(AUTH + "/register", json=credentials), 403, "CSRF_INVALID")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": preauth}
        self.denied(anonymous.post(AUTH + "/register", headers=headers, json=credentials), 403, "CSRF_INVALID")
        anonymous.cookies.set(PREAUTH_COOKIE, client.cookies.get(PREAUTH_COOKIE))
        registration = client.post(AUTH + "/register", headers=headers, json=credentials)
        user = self.accepted(registration, 201)["user"]
        self.assertEqual(set(user), {"id", "email"})
        cookie_header = next(entry for entry in registration.headers.get_list("set-cookie") if entry.startswith(SESSION_COOKIE))
        self.assertIn("HttpOnly", cookie_header)
        self.assertIn("SameSite=lax", cookie_header)
        self.denied(anonymous.post(AUTH + "/login", headers=headers, json=credentials), 403, "CSRF_INVALID")

        old_session = client.cookies.get(SESSION_COOKIE)
        old_headers = self.headers(client)
        self.assertFalse(preauth == old_headers["X-CSRF-Token"])
        with self.scoped_connection(self.owner_url) as conn:
            stored = conn.execute("""
                SELECT s.csrf_hash, u.password_hash FROM auth_sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = %s
            """, (digest(old_session),)).fetchone()
            self.assertTrue(stored["password_hash"].startswith("$argon2id$"))
            self.assertTrue(stored["csrf_hash"] == digest(old_headers["X-CSRF-Token"]))

        bad_origin = {**old_headers, "Origin": ORIGIN.replace("8102", "9999")}
        self.denied(client.post(TENANTS, headers=bad_origin, json={"name": "Synthetic"}), 403, "CSRF_INVALID")
        self.denied(client.post(TENANTS, headers={"Origin": ORIGIN}, json={"name": "Synthetic"}), 403, "CSRF_INVALID")
        self.assertEqual(self.accepted(client.post(AUTH + "/login", headers=old_headers, json=credentials), 200)["user"],
                         user)
        self.assertFalse(old_session == client.cookies.get(SESSION_COOKIE))
        anonymous.cookies.set(SESSION_COOKIE, old_session)
        self.denied(anonymous.get("/api/v1/me"), 401, "AUTH_REQUIRED")
        self.denied(client.post(TENANTS, headers=old_headers, json={"name": "Synthetic"}), 403, "CSRF_INVALID")
        self.assertEqual(self.accepted(client.get("/api/v1/me"), 200)["user"]["id"], user["id"])
        session = client.cookies.get(SESSION_COOKIE)
        self.accepted(client.post(AUTH + "/logout", headers=self.headers(client)), 204)
        anonymous.cookies.set(SESSION_COOKIE, session)
        self.denied(anonymous.get("/api/v1/me"), 401, "AUTH_REQUIRED")

        self.accepted(client.post(AUTH + "/login", headers=self.headers(client), json=credentials), 200)
        with self.scoped_connection(self.owner_url) as conn:
            conn.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 second' WHERE token_hash = %s",
                         (digest(client.cookies.get(SESSION_COOKIE)),))
        self.denied(client.get("/api/v1/me"), 401, "AUTH_REQUIRED")

    def test_two_tenants_roles_foreign_ids_rls_and_fk(self):
        owner, owner_user, _ = self.account()
        outsider, foreign_user, _ = self.account()
        editor, editor_user, _ = self.account()
        viewer, viewer_user, _ = self.account()
        tenant_a = self.tenant(owner)
        tenant_b = self.tenant(outsider)
        self.add_member(owner, tenant_a, editor_user, "editor")
        self.add_member(owner, tenant_a, viewer_user, "viewer")
        path_a, path_b = f"{TENANTS}/{tenant_a}", f"{TENANTS}/{tenant_b}"
        self.assertEqual(self.accepted(viewer.get("/api/v1/me"), 200)["memberships"][0]["role"], "viewer")
        self.assertEqual(self.accepted(owner.get("/api/v1/me"), 200)["memberships"][0]["role"], "owner")
        self.assertEqual(self.accepted(editor.get("/api/v1/me"), 200)["memberships"][0]["role"], "editor")
        key = uuid4().hex
        dataset_a = self.dataset(editor, tenant_a, key)
        self.assertEqual(self.dataset(editor, tenant_a, key)["id"], dataset_a["id"])
        self.denied(editor.post(path_a + "/datasets", headers=self.headers(editor, key),
                                json={**DATASET, "name": "Different"}), 409, "IDEMPOTENCY_CONFLICT")
        dataset_b = self.dataset(outsider, tenant_b)
        detail_a, detail_b = "/datasets/" + dataset_a["id"], "/datasets/" + dataset_b["id"]
        self.accepted(viewer.get(path_a + detail_a), 200)
        self.denied(viewer.post(path_a + "/datasets", headers=self.headers(viewer, uuid4().hex), json=DATASET),
                    403, "ROLE_FORBIDDEN")
        self.denied(editor.post(path_a + "/memberships", headers=self.headers(editor, uuid4().hex),
                                json={"email": foreign_user["email"], "role": "viewer"}), 403, "ROLE_FORBIDDEN")
        self.denied(owner.get(path_b + detail_b), 404, "NOT_FOUND")
        self.denied(owner.get(path_a + detail_b), 404, "NOT_FOUND")
        self.denied(owner.patch(path_a + detail_b, headers=self.headers(owner),
                                json={"expected_revision": 0, "archived": True}), 404, "NOT_FOUND")
        self.denied(owner.patch(path_a + "/memberships/" + foreign_user["id"], headers=self.headers(owner, uuid4().hex),
                                json={"role": "viewer", "active": False}), 404, "NOT_FOUND")
        self.assertEqual([r["id"] for r in self.accepted(editor.get(path_a + "/datasets"), 200)["items"]], [dataset_a["id"]])
        changed = self.accepted(editor.patch(path_a + detail_a, headers=self.headers(editor),
                                            json={"expected_revision": 0, "name": "Revised"}), 200)
        self.assertEqual(changed["revision"], 1)
        self.denied(owner.patch(path_a + detail_a, headers=self.headers(owner), json={"expected_revision": 0, "archived": True}),
                    409, "REVISION_CONFLICT")
        self.accepted(owner.patch(path_a + "/memberships/" + viewer_user["id"], headers=self.headers(owner, uuid4().hex),
                                  json={"role": "viewer", "active": False}), 200)
        self.denied(viewer.get(path_a + detail_a), 404, "NOT_FOUND")
        self.assertEqual(self.accepted(viewer.get("/api/v1/me"), 200)["memberships"], [])
        self.denied(owner.patch(path_a + "/memberships/" + owner_user["id"], headers=self.headers(owner, uuid4().hex),
                                json={"role": "viewer", "active": False}), 409, "LAST_OWNER")

        with self.runtime_connection() as conn:
            role = conn.execute("""
                SELECT current_user AS name, rolsuper, rolbypassrls, row_security_active('commerce_datasets') AS rls,
                       pg_has_role(current_user, %s, 'MEMBER') AS can_assume_owner
                FROM pg_roles WHERE rolname = current_user
            """, (self.owner_role,)).fetchone()
            self.assertEqual(role, {"name": self.runtime_role, "rolsuper": False, "rolbypassrls": False,
                                    "rls": True, "can_assume_owner": False})
            self.assertEqual(conn.execute("SELECT id FROM commerce_datasets").fetchall(), [])
            bind_tenant(conn, UUID(tenant_a))
            self.assertEqual(conn.execute("SELECT id FROM commerce_datasets").fetchall(), [{"id": UUID(dataset_a["id"])}])
            conn.commit()
            self.assertEqual(conn.execute("SELECT id FROM commerce_datasets").fetchall(), [])
            bind_tenant(conn, UUID(tenant_b))
            self.assertEqual(conn.execute("SELECT id FROM commerce_datasets").fetchall(), [{"id": UUID(dataset_b["id"])}])
            self.assertEqual(conn.execute("UPDATE commerce_datasets SET archived = true WHERE id = %s",
                                          (dataset_a["id"],)).rowcount, 0)
            insert = """
                INSERT INTO commerce_datasets (tenant_id, name, currency, timezone_basis, created_by)
                VALUES (%s, 'Synthetic denied insert', 'USD', 'unknown', %s)
            """
            with self.assertRaises(errors.InsufficientPrivilege), conn.transaction():
                conn.execute(insert, (tenant_a, owner_user["id"]))
            with self.assertRaises(errors.ForeignKeyViolation), conn.transaction():
                conn.execute(insert, (tenant_b, owner_user["id"]))
            with self.assertRaises(errors.InsufficientPrivilege), conn.transaction():
                conn.execute("DELETE FROM commerce_datasets")

    def test_concurrent_owner_removal_keeps_one_active_owner(self):
        owner, user, _ = self.account()
        second, second_user, _ = self.account()
        tenant = self.tenant(owner)
        self.add_member(owner, tenant, second_user, "owner")
        path = f"{TENANTS}/{tenant}/memberships"
        barrier = Barrier(2, timeout=5)

        def deactivate(client, member_id):
            headers = self.headers(client, uuid4().hex)
            barrier.wait()
            return client.patch(f"{path}/{member_id}", headers=headers, json={"role": "owner", "active": False})

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(deactivate, owner, user["id"])
            other = pool.submit(deactivate, second, second_user["id"])
            responses = [first.result(timeout=10), other.result(timeout=10)]
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
        self.denied(next(r for r in responses if r.status_code == 409), 409, "LAST_OWNER")
        with self.runtime_connection() as conn:
            owners = conn.execute("""
                SELECT count(*) AS active_owners FROM memberships
                WHERE tenant_id = %s AND active AND role = 'owner'
            """, (tenant,)).fetchone()
        self.assertEqual(owners["active_owners"], 1)

    def test_concurrent_dataset_retry_stores_one_mutation(self):
        owner, user, credentials = self.account()
        second_session = self.browser()
        self.accepted(second_session.post(AUTH + "/login", headers=self.headers(second_session),
                                          json=credentials), 200)
        tenant = self.tenant(owner)
        path = f"{TENANTS}/{tenant}/datasets"
        key = uuid4().hex
        barrier = Barrier(2, timeout=5)

        def submit(client):
            headers = self.headers(client, key)
            barrier.wait()
            return client.post(path, headers=headers, json=DATASET)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, owner)
            second = pool.submit(submit, second_session)
            dataset = self.accepted(first.result(timeout=10), 201)
            self.assertEqual(self.accepted(second.result(timeout=10), 201), dataset)

        with self.scoped_connection(self.owner_url) as conn:
            bind_tenant(conn, UUID(tenant))
            self.assertEqual(conn.execute("SELECT id FROM commerce_datasets").fetchall(),
                             [{"id": UUID(dataset["id"])}])
            receipts = conn.execute("""
                SELECT principal_id, response_status, response_body
                FROM idempotency_records WHERE operation = 'dataset.create' AND key = %s
            """, (key,)).fetchall()
            self.assertEqual(len(receipts), 1)
            receipt = receipts[0]
            self.assertEqual(receipt["principal_id"], UUID(user["id"]))
            self.assertEqual(receipt["response_status"], 201)
            self.assertEqual(Dataset.model_validate(receipt["response_body"]).model_dump(mode="json"), dataset)
            events = conn.execute("SELECT resource_id FROM audit_events WHERE action = 'dataset.create'").fetchall()
            self.assertEqual(events, [{"resource_id": UUID(dataset["id"])}])
