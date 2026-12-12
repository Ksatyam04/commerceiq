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

Use `/health/live`, `/health/ready` and `/openapi.json` to check the running API. Readiness returns HTTP 503 for missing required runtime grants, missing publication or decision guards, schema creation privileges, or missing or weakened tenant isolation. The migrated role can update the publication pointer under its database guards. Only an owner can use the publication API. Press Ctrl+C to stop the API.

### C01 empty-database check

The test suite defaults to the separately provisioned empty `commerceiq_c01_verify` database. Set `COMMERCEIQ_C01_TEST_DATABASE` to select another empty verification database on the same PostgreSQL 17 service. Its name must start with `commerceiq_c01_` and have a suffix of up to 45 lowercase letters, digits or underscores. Both existing roles need `CONNECT`. The migration role also needs `CREATE` on the test database to create the verification schema. Provisioning requires a database administrator because the two configured logins lack `CREATEDB`.

```powershell
python -m scripts.project test
```

The replay checks the target database identity and emptiness before it applies the same ordered DDL and verifies the receipt, table catalog and runtime grants. A missing, invalid, inaccessible or populated target fails the test command. The suite removes the schema it created and leaves the database available for another run. For the empty-database gate, look for the successful `Separate empty PostgreSQL 17 database replay applied` message.

To run the project-specific authorization checks independently, use the project virtual environment and select the two native integration cases. They exercise synthetic fixtures in a disposable schema on `commerceiq_dev`.

```powershell
.\.venv\Scripts\python.exe -m unittest `
  backend.integration.test_c01.NativeFoundation.test_two_tenants_roles_foreign_ids_rls_and_fk `
  backend.integration.test_c01.NativeFoundation.test_browser_csrf_session_rotation_expiry_and_revocation -v
```

`python -m scripts.project migrate` is the separate migration command. On an empty project schema it installs the baseline and writes its checksummed receipt. With a matching baseline receipt it reapplies the C01 grants. It then verifies or applies the checksummed C03, C04, C06 and C07 migrations in order. The test command leaves the development application data intact.

Run `python -m scripts.project doctor` for executable discovery. It checks PATH and exits nonzero on missing clients. Use the API readiness endpoint for the database-backed check.

`seed` and the end-to-end release `verify` command remain pending. `learning/independent/` is reserved for the owner.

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

## C03 native upload and recovery

Run `npm.cmd ci --prefix frontend` from the repository root and then `python -m scripts.project smoke`. The smoke command builds the frontend, starts the API and worker in a disposable PostgreSQL schema, and tests source hashing, two mapping revisions, the bounded preview, artifact reconciliation, worker recovery and tenant isolation with synthetic data. It uses installed Chrome by default. Set `C09_BROWSER_CHANNEL=msedge` to use Edge.

For local exploration, run `python -m scripts.project migrate`, then start `python -m scripts.project serve` and `python -m scripts.project worker` in separate terminals. Open the configured loopback API origin after building the frontend.

## C04 quality review and publication

Migration `003_c04_publication.sql` extends the existing schema. Start the API and worker after applying the migration. In the dataset import screen, open a completed version to inspect exact reconciliation, coverage and findings. Editors and owners can acknowledge individual warnings with a reason. Owners can publish when all reviewable warnings are acknowledged and no blocking findings remain. Open an earlier version from publication history to roll back by entering a new reason. If another tab changes the revision, use **Refresh publication state**, review the updated comparison, and submit again.

If finalizing the Parquet directory fails, resolve the storage error and retry the failed job to build a new candidate. A worker interrupted after file finalization can resume the same candidate when its lease expires and will verify the directory before reusing it. If a review or ready version reports unavailable, restore its exact manifest and Parquet bytes from a verified backup, or publish an earlier verified version or a fresh replacement. A published version ID always identifies the same bytes.

Run `python -m scripts.project test` for the native PostgreSQL suite including quality review authorization, races, rollback and injected recovery failures. Run `python -m scripts.project smoke` for the Chromium workflow with a real API and separate worker process. Both use disposable schemas. Set `C04_CAPTURE=1` for local desktop and mobile screenshots of the synthetic version review.

## C05 versioned sales and cohorts

Open **Explore current publication** from dataset imports. The overview pins that version. Use **Published version** to open earlier snapshots and **Apply filters** to share an inclusive source-local date range, exact product ID and exact country across all views. The daily chart has an exact data table. The cohort table shows the original cohort size, matching active customers and observed days. Use **Inspect rows** on a sales KPI or a reconciliation bucket to trace exact amounts back to upload, sheet and physical row.

From the repository root, run `python -m scripts.project test` for the native API checks. The C05 authorization and artifact check can also run independently under the runtime login.

```powershell
.\.venv\Scripts\python.exe -m unittest backend.integration.test_c05.NativeAnalytics.test_ready_only_authorization_and_immutable_replacement -v
$env:C05_CAPTURE = '1'
python -m scripts.project smoke
```

## C08 forecast workbench and scenario comparison

From a dataset overview, open **Forecasts** and choose a published snapshot. A direct visit pins the current publication in the URL as soon as it loads. Use exact product IDs from the product breakdown, one per line. An optional country filters the series. A **Development backtest** uses the entered first cutoff and two more cutoffs seven days apart. **Forward projection** uses the latest 56 declared calendar days and projects the following seven dates. A short calendar or an unknown day in the window produces an ineligible report with reasons. The run page resumes from its URL after reload and polls every five seconds when the event stream is unavailable. **Open job details** opens authorized cancellation and retry actions when applicable.

A connection or server error while loading the report leaves the last known job status visible. The workbench retries the report after five seconds. Use **Try again** to retry immediately.

Review baseline MAE, WAPE, signed bias, support and the versioned prediction table. A forward run's error scores come from the historical development windows. The future dates have no actual labels. Forward runs expose the last observed week and may make those dates ineligible for a later independent final evaluation. Use the C07 API and explicit owner review for the one-time locked historical evaluation. The forecast page can display its completed results.

On a ready forward run, save the planning assumption and adjustment percentage. The scenario opens with an immutable forecast link and an exact, revision-specific comparison. If another tab changes the scenario while the comparison is loading, **Try again** loads the current revision. Create a decision task in that scenario and select an active member. The task and comparison reopen after refresh. Owners and editors can write. Viewers can read the saved comparison, report and task.

Run the native checks and browser smoke against the configured PostgreSQL roles. The optional capture flag writes only local synthetic screenshots under the ignored browser results directory.

```powershell
python -m scripts.project test
$env:C08_CAPTURE = '1'
python -m scripts.project smoke
```

## C07 baseline forecasting

Use a ready dataset version with a declared source-local observation calendar. The C07 routes use the session cookie plus CSRF and idempotency headers for writes. The [API contract](../../API.yaml) defines the request and response fields.

1. As an owner or editor, post a development run to `/versions/{version_id}/experiments` within the tenant prefix. Supply the ready version's exact calendar, requested products, optional country, both methods and three cutoffs seven days apart. A valid first cutoff is day 28. The development horizons are the next 21 days and the final horizon is the following seven days.
2. Poll `/jobs/{job_id}` and read `/experiments/{resource_id}`. An ineligible run gives reasons and any unknown dates. A ready development run provides the selected method and the selection manifest SHA-256. Use `/experiments/{id}/predictions` to read the saved points and inspect errors before freeze.
3. As an owner, review the development result and submit the stored selection digest, the seven final dates and review notes to `/versions/{version_id}/holdouts`. Review the external-exposure declaration before asking for `evaluation_scope=final` with the same config and holdout ID. Use `exploratory` with that holdout ID to report known or uncertain exposure or to score dates already recorded as exposed.
4. The owner can reopen a ready report. If a final job failed or was cancelled, retry that job through `/jobs/{job_id}/retry` while its code revision and attempt budget remain available. The original reservation and attempts remain recorded. The runtime checks the prediction digest before serving every page.

Analytics and source-row requests record outcome exposure before returning results. Their recorded range combines matching source-row dates with the declared coverage within the request's date filters. Exploring an earlier snapshot leaves later, nonoverlapping dates available for final evaluation. Earlier results, previewed files and external access require an honest declaration. The workspace-wide date fence is conservative while business-source aliases remain unverified. Previously recorded ranges keep their original bounds and may still return an overlap conflict.

Run the native tests with fresh generated files and the configured PostgreSQL roles. Set the optional capture variable to retain the independently verified synthetic development and final prediction files under the ignored `data/derived/c07-checks/` directory.

```powershell
$env:COMMERCEIQ_C07_CAPTURE = '1'
.\.venv\Scripts\python.exe -m unittest backend.integration.test_c07 -v
python -m scripts.project test
```

The browser command uses the installed browser, real API and separate worker with disposable PostgreSQL schemas and synthetic files. With capture enabled, it writes local screenshots to `frontend/test-results/c05/`. The [SQL catalog](../../reports/sql/query-catalog.md) names the input, queries and expected results.

## C06 decision scenarios and tasks

From a dataset overview, choose a published version and open **Decision scenarios**. Save a title and assumptions for that snapshot. Add observations and any limitations or open questions. Open a saved scenario to revise the notes or status. If someone saved a newer revision, load it explicitly with **Discard edits and load latest** before editing again. The links from the saved scenario through the library back to the overview carry the pinned version for every role.

In the scenario, create a decision task and select an active workspace member. The shared member list identifies other members by role and ID. A task can also be unassigned. If the selected assignee is deactivated before you save, the picker refreshes and retains your draft. Choose an active member or **Unassigned** to save. To complete the task, edit it, choose **Done** and record an outcome with at least five nonblank characters. The scenario and task are still available after refresh. Viewers can read them and owners and editors can edit them.

Run the focused native check independently under the configured restricted runtime role. Run the browser smoke check to exercise the journey after real ingestion and publication. The optional capture flag writes synthetic desktop and mobile screenshots to the ignored `frontend/test-results/c06/` directory.

```powershell
.\.venv\Scripts\python.exe -m unittest backend.integration.test_c06.NativeDecisions -v
$env:C06_CAPTURE = '1'
python -m scripts.project smoke
```
