"""Persisted decision records through the API and restricted native PostgreSQL role."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from uuid import UUID, uuid4

from psycopg import errors

from backend.app.db import bind_tenant, decisions_ready
from backend.app.import_worker import scoped
from backend.app.migrations import DECISIONS, apply_decisions, checksum
from backend.integration import test_c04 as publication
from backend.integration.test_c01 import TENANTS


class NativeDecisions(publication.PublicationFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        apply_decisions(cls.configuration, cls.schema)
        apply_decisions(cls.configuration, cls.schema)

    def setUp(self):
        super().setUp()
        self.scenarios = self.dataset_path + "/scenarios"

    def release(self, version, revision):
        self.acknowledge_all(version)
        self.accepted(self.publish(version, revision), 201)

    def payload(self, version, **changes):
        return {"version_id": version, "experiment_id": None, "title": "Check assortment coverage",
                "assumptions": "Source covers the declared dates.", "observations": "One synthetic order.",
                "limitations": "Stockouts are unknown.", "adjustment_pct": None, **changes}

    def scenario_path(self, record):
        return f"{self.prefix}/scenarios/{record['id']}"

    def revise(self, client, path, revision, **changes):
        return client.patch(path, headers=self.headers(client), json={"expected_revision": revision, **changes})

    def test_scenario_snapshot_revision_and_concurrent_updates(self):
        version = self.build(self.profile_and_map())
        payload = self.payload(version)
        self.denied(self.post(self.owner, self.scenarios, payload), 404, "NOT_FOUND")
        self.release(version, 0)
        different_dataset = self.dataset(self.owner, self.tenant_id)["id"]
        self.denied(self.post(self.owner, f"{self.prefix}/datasets/{different_dataset}/scenarios", payload), 404, "NOT_FOUND")

        key = uuid4().hex
        created = self.accepted(self.post(self.owner, self.scenarios, payload, key=key), 201)
        self.assertEqual((created["revision"], created["status"], created["version_id"], created["assumptions"]),
                         (0, "draft", version, payload["assumptions"]))
        self.assertEqual(self.accepted(self.post(self.owner, self.scenarios, payload, key=key), 201), created)
        self.denied(self.post(self.owner, self.scenarios, {**payload, "title": "Other title"}, key=key),
                    409, "IDEMPOTENCY_CONFLICT")
        path = self.scenario_path(created)
        editor, user, _ = self.account()
        self.add_member(self.owner, self.tenant_id, user, "editor")
        self.denied(editor.patch(path, headers=self.headers(editor), json={"title": "Need a revision"}),
                    422, "VALIDATION_ERROR")
        self.denied(self.revise(editor, path, 0, version_id=str(uuid4())), 422, "VALIDATION_ERROR")
        self.denied(self.revise(editor, path, 0, assumptions=None), 422, "VALIDATION_ERROR")
        self.denied(self.revise(editor, path, 0, adjustment_pct=2), 422, "FORECAST_REQUIRED")

        barrier = Barrier(2)

        def compete(client, assumptions):
            headers = self.headers(client)
            barrier.wait(timeout=10)
            return client.patch(path, headers=headers, json={"expected_revision": 0, "status": "reviewed",
                                                            "assumptions": assumptions})

        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(compete, client, f"Audit assumption {index}")
                        for index, client in enumerate((editor, self.owner))]
            responses = [request.result() for request in requests]
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        winner = self.accepted(next(r for r in responses if r.status_code == 200), 200)
        self.denied(next(r for r in responses if r.status_code == 409), 409, "REVISION_CONFLICT")
        self.assertEqual((winner["revision"], winner["status"]), (1, "reviewed"))

        replacement = self.build(self.profile_and_map(publication.FIRST,
                                 headers=("Ticket", "Item", "Date", "Units", "Price", "Buyer", "Currency")))
        self.release(replacement, 1)
        self.assertNotEqual(version, self.pointer()[0])
        self.assertEqual(self.accepted(editor.get(path), 200), winner)
        later = self.accepted(self.post(editor, self.scenarios, self.payload(replacement)), 201)
        first_page = self.accepted(editor.get(self.scenarios, params={"limit": 1}), 200)
        second_page = self.accepted(editor.get(self.scenarios, params={"limit": 1, "cursor": first_page["next_cursor"]}), 200)
        self.assertCountEqual(first_page["items"] + second_page["items"], [winner, later])
        self.assertIsNone(second_page["next_cursor"])
        with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            self.assertTrue(decisions_ready(conn))
        with self.scoped_connection(self.owner_url) as conn:
            bind_tenant(conn, UUID(self.tenant_id))
            self.assertEqual(conn.execute("""
                SELECT action FROM audit_events WHERE tenant_id = %s AND resource_id = %s ORDER BY created_at
            """, (self.tenant_id, created["id"])).fetchall(), [{"action": "scenario.create"}, {"action": "scenario.update"}])
            receipt = conn.execute("""
                SELECT domain_sha256 FROM portfolio_schema_migrations WHERE revision = '004-c06-decisions'
            """).fetchone()
            self.assertEqual(receipt["domain_sha256"], checksum(DECISIONS))
        print(f"C06 primary CSV SHA-256 {hashlib.sha256(publication.SECOND).hexdigest()}")

    def experiment(self, version, mode):
        # Synthetic metadata only. No model output or evaluation exposure is produced.
        with self.scoped_connection(self.owner_url) as conn:
            bind_tenant(conn, UUID(self.tenant_id))
            job = conn.execute("""
                INSERT INTO job_runs (tenant_id, requested_by, kind, status)
                VALUES (%s, %s, 'test.fixture', 'succeeded') RETURNING id
            """, (self.tenant_id, self.owner_user["id"])).fetchone()["id"]
            return str(conn.execute("""
                INSERT INTO commerce_experiments (tenant_id,dataset_id,version_id,job_id,kind,evaluation_scope,
                                                  config,result,artifact_key,code_revision,created_by,state)
                VALUES (%s,%s,%s,%s,'forecast','exploratory',jsonb_build_object('mode', %s::text),'{}',%s,'fixture',%s,'ready')
                RETURNING id
            """, (self.tenant_id, self.dataset_id, version, job, mode,
                  f"commerce/{self.tenant_id}/experiments/{uuid4()}", self.owner_user["id"])).fetchone()["id"])

    def test_optional_experiment_link_and_adjustment_contract(self):
        version = self.build(self.profile_and_map())
        self.release(version, 0)
        forecast = self.experiment(version, "forecast")
        backtest = self.experiment(version, "backtest")
        values = self.payload(version, experiment_id=forecast, adjustment_pct=1.234)
        key = uuid4().hex
        created = self.accepted(self.post(self.owner, self.scenarios, values, key=key), 201)
        self.assertEqual((created["experiment_id"], created["adjustment_pct"]), (forecast, "1.234"))
        self.assertEqual(self.accepted(self.post(self.owner, self.scenarios, values, key=key), 201), created)
        self.denied(self.post(self.owner, self.scenarios, {**values, "adjustment_pct": 1.2345}), 422, "VALIDATION_ERROR")
        self.denied(self.post(self.owner, self.scenarios, {**values, "adjustment_pct": "1.234"}), 422, "VALIDATION_ERROR")
        self.denied(self.post(self.owner, self.scenarios, {**values, "experiment_id": backtest}), 422, "FORECAST_REQUIRED")
        self.denied(self.post(self.owner, self.scenarios, {**values, "experiment_id": str(uuid4())}), 404, "NOT_FOUND")
        evidence = self.accepted(self.post(self.owner, self.scenarios,
                                 {**values, "experiment_id": backtest, "adjustment_pct": None}), 201)
        self.denied(self.revise(self.owner, self.scenario_path(evidence), 0, adjustment_pct=1), 422, "FORECAST_REQUIRED")
        revised = self.accepted(self.revise(self.owner, self.scenario_path(created), 0, adjustment_pct=-100), 200)
        self.assertEqual(revised["adjustment_pct"], "-100.000")
        with self.assertRaises(errors.InsufficientPrivilege), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("SELECT result FROM commerce_experiments WHERE tenant_id = %s AND id = %s", (self.tenant_id, forecast))

    def test_task_authorization_assignment_and_outcome(self):
        version = self.build(self.profile_and_map())
        self.release(version, 0)
        scenario = self.accepted(self.post(self.owner, self.scenarios, self.payload(version)), 201)
        scenario_path = self.scenario_path(scenario)
        tasks = scenario_path + "/tasks"
        editor, editor_user, _ = self.account()
        viewer, viewer_user, _ = self.account()
        outsider, stranger, _ = self.account()
        outsider_tenant = self.tenant(outsider)
        self.add_member(self.owner, self.tenant_id, editor_user, "editor")
        self.add_member(self.owner, self.tenant_id, viewer_user, "viewer")
        payload = {"title": "Review source report", "assignee_id": viewer_user["id"], "due_date": "2026-02-20"}

        self.denied(self.post(viewer, tasks, payload), 403, "ROLE_FORBIDDEN")
        self.denied(self.post(viewer, self.scenarios, self.payload(version)), 403, "ROLE_FORBIDDEN")
        self.denied(self.revise(viewer, scenario_path, 0, title="Viewer edit"), 403, "ROLE_FORBIDDEN")
        self.denied(editor.post(tasks, headers={"Idempotency-Key": uuid4().hex}, json=payload), 403, "CSRF_INVALID")
        self.denied(self.post(editor, tasks, {**payload, "assignee_id": stranger["id"]}), 422, "ASSIGNEE_NOT_ACTIVE")
        self.denied(outsider.get(tasks), 404, "NOT_FOUND")
        self.denied(outsider.get(f"{TENANTS}/{outsider_tenant}/scenarios/{scenario['id']}"), 404, "NOT_FOUND")
        self.denied(self.post(outsider, f"{TENANTS}/{outsider_tenant}/scenarios/{scenario['id']}/tasks", payload),
                    404, "NOT_FOUND")

        key = uuid4().hex
        task = self.accepted(self.post(editor, tasks, payload, key=key), 201)
        self.assertEqual(self.accepted(self.post(editor, tasks, payload, key=key), 201), task)
        path = f"{self.prefix}/tasks/{task['id']}"
        self.denied(self.revise(outsider, f"{TENANTS}/{outsider_tenant}/tasks/{task['id']}", 0, title="Foreign edit"),
                    404, "NOT_FOUND")
        self.denied(self.revise(viewer, path, 0, status="done", outcome="Completed review"), 403, "ROLE_FORBIDDEN")
        self.denied(self.revise(editor, path, 0, status="done"), 422, "OUTCOME_REQUIRED")
        self.denied(self.revise(editor, path, 0, status="done", outcome="a b c"), 422, "OUTCOME_REQUIRED")
        self.assertEqual(self.accepted(viewer.get(tasks), 200)["items"], [task])

        updated = self.accepted(self.revise(editor, path, 0, assignee_id=editor_user["id"], status="in_progress"), 200)
        self.assertEqual((updated["assignee_id"], updated["status"], updated["revision"]), (editor_user["id"], "in_progress", 1))
        membership = f"{self.prefix}/memberships/{viewer_user['id']}"
        self.accepted(self.owner.patch(membership, headers=self.headers(self.owner, uuid4().hex),
                                      json={"role": "viewer", "active": False}), 200)
        self.denied(self.post(editor, tasks, payload), 422, "ASSIGNEE_NOT_ACTIVE")
        self.denied(self.revise(editor, path, 1, assignee_id=viewer_user["id"]), 422, "ASSIGNEE_NOT_ACTIVE")
        self.denied(viewer.get(tasks), 404, "NOT_FOUND")
        done = self.accepted(self.revise(editor, path, 1, status="done", outcome="  Reviewed the source report.  "), 200)
        self.assertEqual((done["status"], done["outcome"], done["due_date"], done["revision"]),
                         ("done", "Reviewed the source report.", "2026-02-20", 2))
        self.denied(self.revise(editor, path, 1, title="Stale edit"), 409, "REVISION_CONFLICT")
        self.denied(self.revise(editor, path, 2, outcome=None), 422, "OUTCOME_REQUIRED")
        self.assertEqual(self.accepted(self.owner.get(tasks), 200)["items"], [done])
        with self.assertRaises(errors.CheckViolation), scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
            conn.execute("UPDATE commerce_tasks SET outcome = 'a b c' WHERE tenant_id = %s AND id = %s",
                         (self.tenant_id, task["id"]))

    def test_assignment_waits_for_membership_change(self):
        version = self.build(self.profile_and_map())
        self.release(version, 0)
        scenario = self.accepted(self.post(self.owner, self.scenarios, self.payload(version)), 201)
        tasks = self.scenario_path(scenario) + "/tasks"
        _, user, _ = self.account()
        self.add_member(self.owner, self.tenant_id, user, "viewer")
        payload = {"title": "Inspect the synthetic snapshot", "assignee_id": user["id"], "due_date": None}
        existing = self.accepted(self.post(self.owner, tasks, payload), 201)
        task_path = f"{self.prefix}/tasks/{existing['id']}"
        headers = self.headers(self.owner, uuid4().hex)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with scoped(self.runtime_connection, UUID(self.tenant_id)) as conn:
                pid = conn.info.backend_pid
                conn.execute("UPDATE memberships SET active = false WHERE tenant_id = %s AND user_id = %s",
                             (self.tenant_id, user["id"]))
                pending = pool.submit(self.owner.post, tasks, headers=headers, json=payload)
                with self.runtime_connection() as observe:
                    # Each poll needs a fresh activity snapshot, including new API connections.
                    observe.autocommit = True
                    deadline = monotonic() + 8
                    while monotonic() < deadline:
                        if observe.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                                           "WHERE %s = ANY(pg_blocking_pids(pid))) AS waiting", (pid,)).fetchone()["waiting"]:
                            break
                        sleep(0.05)
                    else:
                        self.fail("The assignment did not wait for PostgreSQL's membership row lock.")
            self.denied(pending.result(timeout=10), 422, "ASSIGNEE_NOT_ACTIVE")
        self.denied(self.revise(self.owner, task_path, 0, assignee_id=user["id"]), 422, "ASSIGNEE_NOT_ACTIVE")
        kept = self.accepted(self.revise(self.owner, task_path, 0, title="Retain historical assignee"), 200)
        self.assertEqual((kept["assignee_id"], kept["revision"]), (user["id"], 1))
        self.assertEqual(self.accepted(self.owner.get(tasks), 200)["items"], [kept])
