# Local checks

Run `python -m unittest discover -s backend/tests -v` from the repository root for the offline CSV, XLSX, mapping, and quality checks. Python 3.12 is sufficient. The tests generate their fixtures in memory.

## Native API setup

Use the existing PostgreSQL 17 service at `127.0.0.1:5433` and the configured `commerceiq_dev` database. In the ignored `.env.local`, configure `DATABASE_URL` with the runtime login, `MIGRATION_DATABASE_URL` with the separate migration owner, and `PSQL` with the executable path if it is outside PATH. The API binds to `127.0.0.1:8102` by default. If you override `API_PORT` for a local check, set `APP_ORIGIN` to the exact browser origin when it differs from the API origin.

Use the project Python 3.12 virtual environment with `backend/requirements.lock`. If an environment needs to be prepared, create it with `python -m venv .venv` and install the pins using `.\.venv\Scripts\python.exe -m pip install -r backend/requirements.lock`.

```powershell
python -m scripts.project test
python -m scripts.project serve
```

The test command uses the configured roles and native `psql`. It creates a uniquely named empty schema in `commerceiq_dev`, applies the shared DDL, domain DDL and versioned C01 grants in one transaction, exercises synthetic identities through the API under the runtime login, and drops only that schema. The readiness regressions change privileges, RLS settings and policies only in that disposable schema. The command reads the baseline receipt and runtime grants in the development schema.

Use `/health/live`, `/health/ready` and `/openapi.json` to check the running API. Readiness returns HTTP 503 if the runtime role lacks required grants for registration, sessions, CSRF, tenants, memberships, idempotency, audit or dataset metadata. It also returns HTTP 503 if the role can write the publication pointer or create objects in the schema, or if tenant isolation policies or RLS are missing or weakened. Press Ctrl+C to stop the API.

### C01 empty-database check

Set `COMMERCEIQ_C01_TEST_DATABASE` to the name of a separately provisioned empty database on the same PostgreSQL 17 service. Its name must start with `commerceiq_c01_` and have a suffix of up to 45 lowercase letters, digits or underscores. Both existing roles need `CONNECT`. The migration role also needs `CREATE` on the test database to create the verification schema. Provisioning requires a database administrator because the two configured logins lack `CREATEDB`.

```powershell
$env:COMMERCEIQ_C01_TEST_DATABASE = 'commerceiq_c01_verify'
python -m scripts.project test
Remove-Item Env:COMMERCEIQ_C01_TEST_DATABASE
```

The replay checks the target database identity and emptiness before it applies the same ordered DDL and verifies the receipt, table catalog and runtime grants. A missing, invalid, inaccessible or populated target fails the test command. The suite removes the schema it created and leaves the database available for another run. For the empty-database gate, look for the successful `Separate empty PostgreSQL 17 database replay applied` message.

To run the project-specific authorization checks independently, use the project virtual environment and select the two native integration cases. They exercise synthetic fixtures in a disposable schema on `commerceiq_dev`.

```powershell
.\.venv\Scripts\python.exe -m unittest `
  backend.integration.test_c01.NativeFoundation.test_two_tenants_roles_foreign_ids_rls_and_fk `
  backend.integration.test_c01.NativeFoundation.test_browser_csrf_session_rotation_expiry_and_revocation -v
```

`python -m scripts.project migrate` is the separate migration command. On an empty project schema it installs the baseline and writes its checksummed receipt. With a matching baseline receipt it reapplies the C01 grants. The current development database already has the baseline and grants. The test command leaves its application data intact.

Run `python -m scripts.project doctor` for executable discovery. It checks PATH and exits nonzero on missing clients. Use the API readiness endpoint for the database-backed check.

`seed`, `worker`, `smoke`, and `verify` remain pending. `learning/independent/` is reserved for the owner.

## C09 frontend component checks

Use Node 24 and an installed Chrome browser. From `frontend`, run the commands below. To use installed Edge, set `C09_BROWSER_CHANNEL=msedge` in the current shell before running the tests.

```powershell
npm.cmd ci
npm.cmd test
npm.cmd run build
npm.cmd run dev
```

Open [the loopback component checks](http://127.0.0.1:5102/fixtures/) after starting Vite. Use the scenario selector to exercise the isolated components. For example, choose the revision conflict, edit the name, submit, refresh the current revision and explicitly submit again. The chart’s **Show data table** button opens the sortable daily values in GBP.

`npm test` starts its own ephemeral loopback Vite server and uses Chromium automation with axe checks. Set `C09_CAPTURE=1` before running it to save local synthetic screenshots under `frontend/test-results/c09/`. Those files are ignored by Git. The build emits component JS and CSS in `frontend/dist/`. The fixture page needs neither FastAPI nor PostgreSQL and does not persist changes. Run the native authorization checks above separately.
